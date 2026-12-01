from fastapi import APIRouter, HTTPException, Request, status

from relaymaid.config import get_settings

settings = get_settings()

router = APIRouter(
    prefix="/ingest",
    tags=["webhook-ingestion"],
)


async def read_webhook_body(request: Request) -> bytes:
    content_type = (
        request.headers.get(
            "content-type", "").partition(";")[0].strip().lower()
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
        if len(body) + len(chunk) > settings.webhook_max_payload_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Request body exceeds the maximum allowed size of "
                f"{settings.webhook_max_payload_bytes} bytes.",
            )

        body.extend(chunk)

    return bytes(body)
