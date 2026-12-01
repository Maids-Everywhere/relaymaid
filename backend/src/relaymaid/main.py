from fastapi import FastAPI

from relaymaid.api.routes.auth import router as auth_router
from relaymaid.api.routes.health import router as health_router
from relaymaid.api.routes.webhook_endpoints import router as webhook_endpoints_router
from relaymaid.api.routes.webhook_ingestion import router as webhook_ingestion_router
from relaymaid.lifespan import lifespan


def create_app() -> FastAPI:
    app = FastAPI(
        title="RelayMaid API",
        description="Reliable webhook delivery for multi-tenant applications.",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(webhook_endpoints_router)
    app.include_router(webhook_ingestion_router)
    return app


app = create_app()
