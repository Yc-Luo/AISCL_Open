"""Validated commands for the shared inquiry board."""

import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

ElementId = Annotated[str, StringConstraints(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.:-]+$")]
NodeKind = Literal["claim", "evidence", "counter-argument", "rebuttal", "note", "image"]
Relation = Literal["supports", "refutes", "contains"]


class BoardModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Point(BoardModel):
    x: float = Field(ge=-1_000_000, le=1_000_000)
    y: float = Field(ge=-1_000_000, le=1_000_000)


class ElementData(BoardModel):
    content: str | None = Field(default=None, max_length=12000)
    sourceUrl: str | None = Field(default=None, max_length=2048)
    sourceTitle: str | None = Field(default=None, max_length=250)
    imageUrl: str | None = Field(default=None, max_length=2048)

    @field_validator("sourceUrl")
    @classmethod
    def safe_source_link(cls, value):
        if not value:
            return value
        if any(c.isspace() for c in value) or "\\" in value:
            raise ValueError("Invalid source URL")
        parsed = urlsplit(value)
        if (parsed.scheme in {"https", "http"} and parsed.hostname) or (
            not parsed.netloc and not parsed.scheme and value.startswith("/") and not value.startswith("//")
        ):
            return value
        raise ValueError("Invalid source URL")

    @field_validator("imageUrl")
    @classmethod
    def authenticated_image_path(cls, value):
        if not value:
            return value
        # Persist a portable, authenticated API reference rather than a signed or external URL.
        parsed = urlsplit(value)
        if not re.fullmatch(r"/api/v1/storage/resources/[a-fA-F0-9]{24}/view", parsed.path):
            raise ValueError("Images must refer to a platform resource")
        return parsed.path


class NodeData(ElementData):
    label: str | None = Field(default=None, max_length=250)
    sourceRef: ElementId | None = None


class NodeChange(BoardModel):
    action: Literal["node_create", "node_update"]
    id: ElementId
    type: NodeKind | None = None
    position: Point | None = None
    data: NodeData | None = None

    @model_validator(mode="after")
    def creation_fields(self):
        if self.action == "node_create" and (self.type is None or self.position is None or self.data is None):
            raise ValueError("New nodes require a type, position, and data")
        return self


class EdgeChange(BoardModel):
    action: Literal["edge_create", "edge_update"]
    id: ElementId
    source: ElementId | None = None
    target: ElementId | None = None
    sourceHandle: ElementId | None = None
    targetHandle: ElementId | None = None
    relation: Relation

    @model_validator(mode="after")
    def creation_fields(self):
        if self.action == "edge_create" and (not self.source or not self.target or self.source == self.target):
            raise ValueError("Edges require distinct source and target nodes")
        return self


class CardCreate(BoardModel):
    action: Literal["card_create"]
    id: ElementId
    type: Literal["text", "image", "link", "ai_response"]
    data: ElementData


class DeleteElement(BoardModel):
    action: Literal["node_delete", "edge_delete", "card_delete"]
    id: ElementId


BoardChange = Annotated[NodeChange | EdgeChange | CardCreate | DeleteElement, Field(discriminator="action")]


class BoardMutation(BoardModel):
    mutation_id: ElementId
    changes: list[BoardChange] = Field(min_length=1, max_length=100)
