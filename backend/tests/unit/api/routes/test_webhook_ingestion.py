import pytest
from fastapi import HTTPException, Request

from relaymaid.api.routes.webhook_ingestion import read_webhook_body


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


@pytest.mark.anyio
async def test_reads_streamed_json_body() -> None:
    request = make_request(
        headers={"content-type": "application/json"},
        chunks=[b'{"event":"', b'user.created', b'"}'],
    )

    body = await read_webhook_body(request)

    assert body == b'{"event":"user.created"}'


@pytest.mark.anyio
@pytest.mark.parametrize("content_type", ["text/plain", "application/xml"])
async def test_rejects_unsupported_content_type(content_type: str) -> None:
    request = make_request(headers={"content-type": content_type}, chunks=[b"{}"])

    with pytest.raises(HTTPException) as exc_info:
        await read_webhook_body(request)

    assert exc_info.value.status_code == 415


@pytest.mark.anyio
async def test_rejects_compressed_content() -> None:
    request = make_request(
        headers={
            "content-type": "application/json",
            "content-encoding": "gzip",
        },
        chunks=[b"{}"],
    )

    with pytest.raises(HTTPException) as exc_info:
        await read_webhook_body(request)

    assert exc_info.value.status_code == 415


@pytest.mark.anyio
async def test_rejects_body_over_size_limit() -> None:
    request = make_request(
        headers={"content-type": "application/json"},
        chunks=[b"abcd", b"ef"],
    )

    with pytest.raises(HTTPException) as exc_info:
        await read_webhook_body(request, max_bytes=5)

    assert exc_info.value.status_code == 413
