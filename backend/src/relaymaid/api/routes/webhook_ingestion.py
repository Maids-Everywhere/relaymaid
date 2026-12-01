from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import ValidationError

from relaymaid.api.dependencies.database import DatabaseSession
from relaymaid.api.dependencies.webhook_secrets import WebhookSecretManagerDependency
from relaymaid.api.schemas.webhook_ingest import (
    WebhookIngestRequest,
    WebhookIngestResponse,
)
from relaymaid.config import get_settings
from relaymaid.security.webhook_signatures import WebhookVerificationError
from relaymaid.services.exceptions import WebhookEndpointUnavailableError
from relaymaid.services.webhook_ingestion import (
    authenticate_incoming_webhook,
    persist_webhook_event,
)

router = APIRouter(
    prefix="/ingest",
    tags=["webhook-ingestion"],
)


async def read_webhook_body(request: Request, *, max_payload_bytes: int) -> bytes:
    content_type = (
        request.headers.get("content-type", "").partition(";")[0].strip().lower()
    )
    if content_type != "application/json":
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Unsupported content type. Only 'application/json' is supported.",
        )

    content_encoding = (
        request.headers.get("content-encoding", "identity").strip().lower()
    )

    if content_encoding != "identity":
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Compressed content is not supported. "
            "Please send uncompressed data.",
        )

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > max_payload_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Request body exceeds the maximum allowed size of "
                f"{max_payload_bytes} bytes.",
            )

        body.extend(chunk)

    return bytes(body)


@router.post(
    "/{public_id}",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=WebhookIngestResponse,
)
async def ingest_webhook(
    public_id: UUID,
    request: Request,
    session: DatabaseSession,
    secret_manager: WebhookSecretManagerDependency,
) -> WebhookIngestResponse:
    raw_body = await read_webhook_body(
        request, max_payload_bytes=get_settings().webhook_max_payload_bytes
    )

    timestamp = request.headers.get("X-Relaymaid-Timestamp")

    if timestamp is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing required header: X-Relaymaid-Timestamp",
        )

    signature = request.headers.get("X-Relaymaid-Signature")

    if signature is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing required header: X-Relaymaid-Signature",
        )

    try:
        endpoint = await authenticate_incoming_webhook(
            session=session,
            secret_manager=secret_manager,
            public_id=public_id,
            timestamp=timestamp,
            signature=signature,
            raw_body=raw_body,
        )
    except WebhookEndpointUnavailableError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Webhook endpoint not found or unavailable.",
        ) from e
    except WebhookVerificationError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook signature.",
        ) from e

    try:
        data = WebhookIngestRequest.model_validate_json(raw_body)
    except ValidationError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid webhook JSON or event metadata.",
        ) from e

    result = await persist_webhook_event(
        session=session,
        endpoint=endpoint,
        external_event_id=data.event_id,
        event_type=data.event_type,
        payload_raw=raw_body,
        content_type="application/json",
    )

    return WebhookIngestResponse(event_id=result.event.id)
