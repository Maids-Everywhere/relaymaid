import hashlib
import hmac
import time
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from relaymaid.db.models import Event, OutboxMessage
from relaymaid.db.tenant_context import set_tenant_context

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


async def test_signed_duplicate_webhooks_commit_one_event_and_outbox(
    client: AsyncClient,
    app_db_engine: AsyncEngine,
) -> None:
    credentials = {
        "email": "ingestion-owner@example.com",
        "password": "TestPassword12345",
    }
    registration = await client.post(
        "/auth/register",
        json={**credentials, "organization_name": "Ingestion Test"},
    )
    assert registration.status_code == 201
    organization_id = UUID(registration.json()["organization_id"])

    login = await client.post("/auth/login", json=credentials)
    assert login.status_code == 200
    creation = await client.post(
        "/webhook-endpoints",
        headers={"Authorization": f"Bearer {login.json()['access_token']}"},
        json={
            "name": "Payments",
            "destination_url": "https://example.com/events",
        },
    )
    assert creation.status_code == 201
    endpoint = creation.json()

    raw_body = (
        b'{"event_id":"payment-123","event_type":"payment.completed",'
        b'"data": {"amount":1500}}'
    )
    timestamp = str(int(time.time()))
    digest = hmac.new(
        endpoint["secret"].encode("utf-8"),
        timestamp.encode("ascii") + b"." + raw_body,
        hashlib.sha256,
    ).hexdigest()
    headers = {
        "Content-Type": "application/json",
        "X-Relaymaid-Timestamp": timestamp,
        "X-Relaymaid-Signature": f"v1={digest}",
    }
    assert "authorization" not in client.headers
    first = await client.post(
        f"/ingest/{endpoint['public_id']}", content=raw_body, headers=headers
    )
    assert first.status_code == 202, first.text

    # A separate connection must see the first request's committed writes
    # before the duplicate request is sent.
    factory = async_sessionmaker(app_db_engine, expire_on_commit=False)
    async with factory.begin() as session:
        role = (
            await session.execute(
                text(
                    "SELECT current_user, rolsuper, rolbypassrls FROM pg_roles "
                    "WHERE rolname = current_user"
                )
            )
        ).one()
        assert role == ("relaymaid_app", False, False)
        await set_tenant_context(session, organization_id)
        event = (await session.scalars(select(Event))).one()
        outbox = (await session.scalars(select(OutboxMessage))).one()
        assert event.id == UUID(first.json()["event_id"])
        assert event.organization_id == organization_id
        assert event.endpoint_id == UUID(endpoint["id"])
        assert event.external_event_id == "payment-123"
        assert event.event_type == "payment.completed"
        assert event.payload_raw == raw_body
        assert outbox.event_id == event.id
        assert outbox.organization_id == organization_id
        assert outbox.published_at is None
        original_outbox_id = outbox.id

    second = await client.post(
        f"/ingest/{endpoint['public_id']}", content=raw_body, headers=headers
    )
    assert second.status_code == 202, second.text
    assert second.json() == first.json()

    async with factory.begin() as session:
        await set_tenant_context(session, organization_id)
        event = (await session.scalars(select(Event))).one()
        outbox = (await session.scalars(select(OutboxMessage))).one()
        assert event.id == UUID(first.json()["event_id"])
        assert outbox.event_id == event.id
        assert outbox.id == original_outbox_id
