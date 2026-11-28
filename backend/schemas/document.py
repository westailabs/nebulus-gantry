from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CollectionCreate(BaseModel):
    name: str
    description: str | None = None


class CollectionUpdate(BaseModel):
    name: str | None = None
    description: str | None = None


class CollectionResponse(BaseModel):
    id: int
    name: str
    description: str | None
    is_default: bool
    document_count: int = 0
    created_at: datetime

    model_config = {"from_attributes": True}


class DocumentResponse(BaseModel):
    id: int
    filename: str
    content_type: str
    file_size: int
    chunk_count: int
    status: str
    error_message: str | None = None
    collection_id: int | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class ManifestClient(BaseModel):
    """One client in a collection's client manifest (see backend/services/client_resolver.py)."""

    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, max_length=100)
    name: str = Field(min_length=1, max_length=200)
    type: Literal["household", "individual", "entity"] = "individual"
    parent_household: str | None = Field(default=None, max_length=100)
    may_share_with: list[Annotated[str, Field(max_length=100)]] = Field(default_factory=list, max_length=20)
    aliases: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(default_factory=list, max_length=30)
    documents: list[Annotated[str, Field(min_length=1, max_length=255)]] = Field(default_factory=list, max_length=100)
    tax_years: list[int] = Field(default_factory=list, max_length=30)
    outstanding: list[Annotated[str, Field(max_length=500)]] = Field(default_factory=list, max_length=30)

    @property
    def key(self) -> str:
        return self.id or self.name


class ClientManifestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clients: list[ManifestClient] = Field(max_length=200)
    firm_documents: list[Annotated[str, Field(min_length=1, max_length=255)]] = Field(
        default_factory=list, max_length=100)
    terms: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(default_factory=list, max_length=3000)

    @model_validator(mode="after")
    def _consistent(self):
        keys = [c.key for c in self.clients]
        if len(set(keys)) != len(keys):
            raise ValueError("client ids must be unique")
        known = set(keys)
        for c in self.clients:
            for other in [*c.may_share_with, *([c.parent_household] if c.parent_household else [])]:
                if other not in known:
                    raise ValueError(f"{c.key}: {other!r} is not a client id in this list")
        return self


class DocumentSearchResult(BaseModel):
    document_id: int
    filename: str
    chunk_text: str
    similarity: float


class DocumentSearchRequest(BaseModel):
    query: str
    collection_ids: list[int] | None = None
    top_k: int = 5


class DocumentSearchResponse(BaseModel):
    results: list[DocumentSearchResult]
