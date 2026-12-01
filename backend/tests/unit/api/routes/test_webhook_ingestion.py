from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException, Request
from httpx import ASGITransport, AsyncClient

from relaymaid.api.dependencies.database import get_db_session
from relaymaid.api.dependencies.webhook_secrets import get_webhook_secret_manager
from relaymaid.api.routes import webhook_ingestion
from relaymaid.api.routes.webhook_ingestion import read_webhook_body
from relaymaid.security.webhook_signatures import InvalidWebhookSignatureError
from relaymaid.services.webhook_ingestion import VerifiedWebhookEndpoint


def make_request(*, headers: dict[str, str], chunks: list[bytes]) -> Request:
    messages = [
        {"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}
        for index, chunk in enumerate(chunks)
    ]
    messages.append({"type": "http.disconnect"})

    async def receive() -> dict[str, object]:
        return messages.pop(0)

    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/ingest/test",
            "headers": [
                (name.lower().encode("latin-1"), value.encode("latin-1"))
                for name, value in headers.items()
            ],
        },
        receive,
    )


def make_app() -> FastAPI:
    app = FastAPI()
    app.include_router(webhook_ingestion.router)

    session = MagicMock()
    app.dependency_overrides[get_db_session] = lambda: session
    app.dependency_overrides[get_webhook_secret_manager] = lambda: object()
    return app


@pytest.mark.anyio
async def test_reads_streamed_json_body() -> None:
    request = make_request(
        headers={"content-type": "application/json"},
        chunks=[b'{"event":"', b"user.created", b'"}'],
    )

    body = await read_webhook_body(request, max_payload_bytes=1024 * 1024)

    assert body == b'{"event":"user.created"}'


@pytest.mark.anyio
async def test_reads_rejects_unsupported_or_compressed_body() -> None:
    unsupported = make_request(headers={"content-type": "text/plain"}, chunks=[b"{}"])
    compressed = make_request(
        headers={
            "content-type": "application/json",
            "content-encoding": "gzip",
        },
        chunks=[b"{}"],
    )

    with pytest.raises(HTTPException) as unsupported_error:
        await read_webhook_body(unsupported, max_payload_bytes=1024)
    with pytest.raises(HTTPException) as compressed_error:
        await read_webhook_body(compressed, max_payload_bytes=1024)

    assert unsupported_error.value.status_code == 415
    assert compressed_error.value.status_code == 415


@pytest.mark.anyio
async def test_ingest_returns_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    public_id = uuid4()
    event_id = uuid4()
    endpoint = SimpleNamespace(id=uuid4(), organization_id=uuid4())

    monkeypatch.setattr(
        webhook_ingestion,
        "get_settings",
        lambda: SimpleNamespace(webhook_max_payload_bytes=1024 * 1024),
    )
    authenticate = AsyncMock(return_value=endpoint)
    persist = AsyncMock(
        return_value=SimpleNamespace(event=SimpleNamespace(id=event_id))
    )
    monkeypatch.setattr(
        webhook_ingestion, "authenticate_incoming_webhook", authenticate
    )
    monkeypatch.setattr(webhook_ingestion, "persist_webhook_event", persist)

    transport = ASGITransport(app=make_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            f"/ingest/{public_id}",
            content=b'{"event_id":"event-123","event_type":"order.created"}',
            headers={
                "content-type": "application/json",
                "X-Relaymaid-Timestamp": "1800000000",
                "X-Relaymaid-Signature": "v1=test",
            },
        )

    assert response.status_code == 202
    assert response.json() == {"event_id": str(event_id)}
    persist.assert_awaited_once()


@pytest.mark.anyio
async def test_ingest_requires_timestamp_and_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        webhook_ingestion,
        "get_settings",
        lambda: SimpleNamespace(webhook_max_payload_bytes=1024 * 1024),
    )

    transport = ASGITransport(app=make_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        missing_timestamp = await client.post(
            f"/ingest/{uuid4()}",
            content=b'{"event_id":"event-123","event_type":"order.created"}',
            headers={"content-type": "application/json"},
        )
        missing_signature = await client.post(
            f"/ingest/{uuid4()}",
            content=b'{"event_id":"event-123","event_type":"order.created"}',
            headers={
                "content-type": "application/json",
                "X-Relaymaid-Timestamp": "1800000000",
            },
        )

    assert missing_timestamp.status_code == 400
    assert missing_signature.status_code == 400


@pytest.mark.anyio
async def test_ingest_rejects_invalid_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        webhook_ingestion,
        "get_settings",
        lambda: SimpleNamespace(webhook_max_payload_bytes=1024 * 1024),
    )

    async def reject_signature(**kwargs: object) -> VerifiedWebhookEndpoint:
        raise InvalidWebhookSignatureError

    monkeypatch.setattr(
        webhook_ingestion, "authenticate_incoming_webhook", reject_signature
    )

    transport = ASGITransport(app=make_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            f"/ingest/{uuid4()}",
            content=b'{"event_id":"event-123","event_type":"order.created"}',
            headers={
                "content-type": "application/json",
                "X-Relaymaid-Timestamp": "1800000000",
                "X-Relaymaid-Signature": "v1=invalid",
            },
        )

    assert response.status_code == 401


@pytest.mark.anyio
async def test_ingest_rejects_invalid_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        webhook_ingestion,
        "get_settings",
        lambda: SimpleNamespace(webhook_max_payload_bytes=1024 * 1024),
    )
    endpoint = SimpleNamespace(id=uuid4(), organization_id=uuid4())
    monkeypatch.setattr(
        webhook_ingestion,
        "authenticate_incoming_webhook",
        AsyncMock(return_value=endpoint),
    )

    transport = ASGITransport(app=make_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            f"/ingest/{uuid4()}",
            content=b'{"event_id":""}',
            headers={
                "content-type": "application/json",
                "X-Relaymaid-Timestamp": "1800000000",
                "X-Relaymaid-Signature": "v1=test",
            },
        )

    assert response.status_code == 400
