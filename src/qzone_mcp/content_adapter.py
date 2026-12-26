"""Production bridge from ContentModel to QZoneService.

Boundary rules
--------------
- Service layer receives a PublishPlan, never a raw path / draft dict /
  markdown string. Raw inputs are rejected before any runtime call.
- Every attachment is revalidated against one server-configured root and
  re-resolved immediately before publish (symlink-swap / TOCTOU defence).
- Multi-image and video models are hard-rejected, never truncated to the
  first attachment. Layout is only ever "ordered_attachments".
- Absolute paths and the root are never echoed in service responses.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from .content_model import (
    ContentModel,
    ContentModelError,
    parse_markdown_draft,
    validate_structured_draft,
)
from .errors import error_response, sanitize_for_output

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
_VIDEO_SUFFIXES = {".mp4"}
ORDERED_LAYOUT = "ordered_attachments"


class ContentAdapterError(ValueError):
    def __init__(self, code: str, message: str, *, details: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.code, self.message = code, message
        self.details = dict(details or {"write_attempted": False, "network_calls": 0})

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "status": "invalid_input",
            "write_attempted": False,
            "network_calls": 0,
            "runtime_calls": 0,
            "retry_safe": True,
            "error": {
                "code": self.code,
                "message": self.message,
                "details": sanitize_for_output(self.details),
            },
        }


def _reject(code: str, message: str, **details: Any) -> ContentAdapterError:
    base = {"write_attempted": False, "network_calls": 0, "runtime_calls": 0}
    base.update(sanitize_for_output(details))
    return ContentAdapterError(code, message, details=base)


@dataclass(frozen=True)
class ResolvedAttachment:
    kind: str
    display_path: str            # normalized POSIX path relative to root
    absolute_path: Path          # internal only; never serialized to MCP output


@dataclass(frozen=True)
class PublishPlan:
    text: str
    content_type: str            # "text" | "images" (exactly one) ; video never plans
    layout_mode: str             # always ORDERED_LAYOUT
    attachments: tuple[ResolvedAttachment, ...]  # caller order, never sorted


class ContentAdapter:
    """Root is server configuration, not a per-request MCP argument."""

    def __init__(self, root: str | Path):
        try:
            resolved = Path(root).resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            raise _reject("INPUT_INVALID", "content root is not a resolvable directory") from None
        if not resolved.is_dir():
            raise _reject("INPUT_INVALID", "content root is not a directory")
        self.root = resolved

    # -- validation entry points (return ContentModel, may be not-publishable) --
    def validate_draft(self, draft: Mapping[str, Any]) -> ContentModel:
        try:
            return validate_structured_draft(draft, root=self.root)
        except ContentModelError as exc:
            raise _from_model_error(exc) from None

    def validate_markdown(self, entry: str = "draft.md") -> ContentModel:
        try:
            return parse_markdown_draft(self.root, entry)
        except ContentModelError as exc:
            raise _from_model_error(exc) from None

    # -- planning entry points (publishable only) --
    def plan_from_draft(self, draft: Any) -> PublishPlan:
        if not isinstance(draft, Mapping):
            raise _reject("INPUT_INVALID", "draft must be a structured object; raw paths are not accepted")
        return self._plan(self.validate_draft(draft))

    def plan_from_markdown(self, entry: str = "draft.md") -> PublishPlan:
        if not isinstance(entry, str) or not entry.strip():
            raise _reject("INPUT_INVALID", "markdown entry must be a root-relative path string")
        return self._plan(self.validate_markdown(entry))

    def plan_from_model(self, model: Any) -> PublishPlan:
        """Never trust a caller-held ContentModel or its publishable flag.

        ContentModel is a public frozen dataclass whose media mappings are
        mutable dicts, so a forged/mutated instance must be revalidated.
        to_dict() carries version/content_type/text/layout/kind/path, which
        is exactly what validate_structured_draft re-checks (containment,
        existence, duplicates/inode, kind-vs-extension, cardinality).
        """
        if not isinstance(model, ContentModel):
            raise _reject("INPUT_INVALID", "only a ContentModel instance is accepted; revalidate it first")
        try:
            draft = model.to_dict()
        except (KeyError, TypeError, AttributeError, ValueError):
            raise _reject("INPUT_INVALID", "submitted content model is malformed") from None
        return self._plan(self.validate_draft(draft))

    def _plan(self, model: ContentModel) -> PublishPlan:
        if model.layout_mode != ORDERED_LAYOUT:
            raise _reject("UNSUPPORTED_INLINE_LAYOUT", "only ordered_attachments layout is supported",
                          field="layout_mode")
        if not model.publishable:
            code = model.block_reason or "CONTENT_NOT_PUBLISHABLE"
            # MULTI_IMAGE_UNVERIFIED (len images != 1) and VIDEO_PUBLISH_FROZEN
            # land here: hard reject, never fall back to media[0].
            raise _reject(code, "content is not publishable under the verified capability boundary",
                          block_reason=code, content_type=model.content_type,
                          media_count=len(model.media))
        if model.content_type == "video":  # defence in depth if flags are forged
            raise _reject("VIDEO_PUBLISH_FROZEN", "video publishing is frozen",
                          content_type="video", media_count=len(model.media))
        if model.content_type == "images" and len(model.media) != 1:
            raise _reject("MULTI_IMAGE_UNVERIFIED", "only a single-image post is verified; multi-image is refused",
                          content_type="images", media_count=len(model.media))
        if model.content_type == "text" and model.media:
            raise _reject("INVALID_DRAFT", "text plan must have no media", media_count=len(model.media))
        attachments = tuple(
            ResolvedAttachment(
                kind=item.kind,
                display_path=item.path,
                absolute_path=self._resolve_for_publish(item.path, item.kind),
            )
            for item in model.media)
        return PublishPlan(text=model.text, content_type=model.content_type,
                           layout_mode=ORDERED_LAYOUT, attachments=attachments)

    def _resolve_for_publish(self, display_path: str, kind: str) -> Path:
        try:
            candidate = (self.root / PurePosixPath(display_path)).resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            raise _reject("PATH_ESCAPE", "attachment cannot be resolved inside the content root",
                          field="media.path") from None
        if not candidate.is_relative_to(self.root):
            raise _reject("PATH_ESCAPE", "attachment escapes the content root", field="media.path")
        if not candidate.is_file():
            raise _reject("MISSING_ASSET", "attachment does not exist", field="media.path")
        suffix = candidate.suffix.lower()
        allowed = _IMAGE_SUFFIXES if kind == "image" else _VIDEO_SUFFIXES if kind == "video" else set()
        if suffix not in allowed:
            raise _reject("UNSUPPORTED_MEDIA_TYPE", "attachment type does not match its kind",
                          field="media.path", suffix=suffix or "<none>")
        return candidate

    # -- execution: the only path from a plan to the existing service --
    def execute(self, service: Any, plan: Any) -> dict[str, Any]:
        if not isinstance(plan, PublishPlan) or not all(
            isinstance(item, ResolvedAttachment) for item in plan.attachments
        ):
            return error_response("INPUT_INVALID",
                "service layer consumes only a validated PublishPlan, never raw paths or drafts",
                write_attempted=False, network_calls=0, runtime_calls=0)
        try:
            # Revalidate a plan supplied in-process before trusting its shape.
            validated = self._plan(
                self.validate_draft(
                    {
                        "version": 1,
                        "content_type": plan.content_type,
                        "text": plan.text,
                        "layout_mode": plan.layout_mode,
                        "media": [
                            {"kind": item.kind, "path": item.display_path}
                            for item in plan.attachments
                        ],
                    }
                )
            )
            # Re-resolve at publish time: defeats a symlink/file swap made
            # between validation and upload (TOCTOU).
            fresh = [self._resolve_for_publish(a.display_path, a.kind) for a in validated.attachments]
            for att, path in zip(validated.attachments, fresh):
                if path != att.absolute_path:
                    raise _reject("PATH_ESCAPE", "attachment changed after validation",
                                  field="media.path")
        except ContentAdapterError as exc:
            return exc.as_dict()
        if validated.content_type == "text":
            result = service.publish_text(validated.text)
        elif validated.content_type == "images" and len(fresh) == 1:
            result = service.publish_image(validated.text, fresh[0])
        else:
            return error_response("INPUT_INVALID", "unsupported publish plan shape",
                                  write_attempted=False, network_calls=0, runtime_calls=0)
        if isinstance(result, dict):
            result = {**result, "layout_mode": ORDERED_LAYOUT,
                      "content_type": validated.content_type,
                      "attachment_paths": [a.display_path for a in validated.attachments]}
        return result


def _from_model_error(exc: ContentModelError) -> ContentAdapterError:
    details = sanitize_for_output(dict(exc.details))
    details.update(
        {
            "reason": exc.code,
            "field": exc.field,
            "write_attempted": False,
            "network_calls": 0,
            "runtime_calls": 0,
        }
    )
    return ContentAdapterError("INPUT_INVALID", exc.message, details=details)
