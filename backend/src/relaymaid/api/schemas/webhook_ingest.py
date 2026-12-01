from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints

EventMetadataString = Annotated[
    str,
    StringConstraints(
        strict=True,
        min_length=1,
        max_length=255,
        pattern=r"\S",
    ),
]


class WebhookIngestRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    event_id: EventMetadataString
    event_type: EventMetadataString


class WebhookIngestResponse(BaseModel):
    event_id: UUID
