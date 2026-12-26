"""Strict MCP-facing schemas for the unified publish_content tool."""

from __future__ import annotations

from typing import Annotated, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt


StrictVersion: TypeAlias = Annotated[StrictInt, Field(ge=1, le=1)]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ParagraphBlock(_StrictModel):
    type: Literal["paragraph"]
    text: Annotated[str, Field(min_length=1)]


class ImageBlock(_StrictModel):
    type: Literal["image"]
    path: Annotated[str, Field(min_length=1)]
    caption: Annotated[str, Field(min_length=1)]


class VideoBlock(_StrictModel):
    type: Literal["video"]
    path: Annotated[str, Field(min_length=1)]
    caption: Annotated[str, Field(min_length=1)]


Block: TypeAlias = Annotated[
    ParagraphBlock | ImageBlock | VideoBlock,
    Field(discriminator="type"),
]


class BlocksDocument(_StrictModel):
    source_format: Literal["blocks"]
    blocks: Annotated[list[Block], Field(min_length=1)]
    version: StrictVersion = 1


class MarkdownDocument(_StrictModel):
    source_format: Literal["markdown"]
    entry: Annotated[str, Field(min_length=1)]
    version: StrictVersion = 1


ContentDocument: TypeAlias = Annotated[
    BlocksDocument | MarkdownDocument,
    Field(discriminator="source_format"),
]


class PublishOptions(_StrictModel):
    dry_run: StrictBool = False


class DraftMedia(_StrictModel):
    kind: Literal["image", "video"] | None = None
    path: Annotated[str, Field(min_length=1)]
    media_type: str | None = None


class ContentDraft(_StrictModel):
    version: StrictVersion
    content_type: Literal["text", "images", "video"]
    text: str
    media: list[DraftMedia] = Field(default_factory=list)
    layout_mode: str = "ordered_attachments"


class WrappedDocumentDraft(_StrictModel):
    version: StrictVersion = 1
    document: ContentDocument


class SourceBlocksDraft(_StrictModel):
    version: StrictVersion = 1
    source_format: Literal["blocks"]
    blocks: Annotated[list[Block], Field(min_length=1)]


class SourceMarkdownDraft(_StrictModel):
    version: StrictVersion = 1
    source_format: Literal["markdown"]
    entry: Annotated[str, Field(min_length=1)]


class LegacyBlocksDraft(_StrictModel):
    version: StrictVersion = 1
    blocks: Annotated[list[Block], Field(min_length=1)]


LegacyPublishDraft: TypeAlias = (
    WrappedDocumentDraft
    | SourceBlocksDraft
    | SourceMarkdownDraft
    | LegacyBlocksDraft
    | ContentDraft
)
