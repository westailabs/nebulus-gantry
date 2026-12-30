"""Request schemas for the runner task API."""
from pydantic import BaseModel, Field


class CreateTaskRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=10000)


class ApprovePreviewRequest(BaseModel):
    content_hash: str = Field(min_length=64, max_length=64)
    confirm: bool = False
