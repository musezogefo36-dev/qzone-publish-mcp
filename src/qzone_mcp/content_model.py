"""Offline content draft parser and validator for the QZone MCP MVP.

The module follows ARCHITECTURE.md v1. It performs no network access and does
not inspect media bytes. Path containment, extension and declaration checks
produce one ordered attachment model for the service layer.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

__all__ = [
    "ContentModel",
    "ContentModelError",
    "MediaRef",
    "parse_markdown_draft",
    "validate_structured_draft",
]

_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_MEDIA_RE = re.compile(
    r"!\[[^\]\n]*\]\(\s*(<[^>\n]+>|[^)\s]+)"
    r"(?:\s+[\"'][^\"'\n]*[\"'])?\s*\)"
)
_REF_STYLE_RE = re.compile(r"!\[[^\]\n]*\]\[[^\]\n]*\]")
_HTML_MEDIA_RE = re.compile(r"<\s*(?:img|video)\b", re.IGNORECASE)
_FENCE_RE = re.compile(r"^\s{0,3}(?:\x60{3,}|~{3,})")

_MEDIA_EXTENSIONS = {
    ".png": ("image", "image/png"),
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".mp4": ("video", "video/mp4"),
}
_DRAFT_FIELDS = {
    "version",
    "content_type",
    "text",
    "media",
    "layout_mode",
    "publishable",
    "block_reason",
}
_MEDIA_FIELDS = {"kind", "path", "media_type"}


class ContentModelError(ValueError):
    """Stable validation error whose payload never echoes untrusted paths."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        field: str = "",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field
        self.details = dict(details or {})

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "field": self.field,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class MediaRef:
    kind: str
    path: str


@dataclass(frozen=True)
class ContentModel:
    version: int
    content_type: str
    text: str
    media: tuple[MediaRef, ...]
    layout_mode: str
    publishable: bool
    block_reason: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "content_type": self.content_type,
            "text": self.text,
            "layout_mode": self.layout_mode,
            "publishable": self.publishable,
            "block_reason": self.block_reason,
            "media": [
                {"kind": item.kind, "path": item.path}
                for item in self.media
            ],
        }


def _err(
    code: str,
    message: str,
    *,
    field: str = "",
    details: Mapping[str, Any] | None = None,
) -> ContentModelError:
    return ContentModelError(code, message, field=field, details=details)


def _safe_root(root: str | os.PathLike[str] | None) -> Path:
    if root is None:
        raise _err(
            "INVALID_DRAFT",
            "A filesystem root is required",
            field="root",
            details={"reason": "root_required"},
        )
    if not isinstance(root, (str, os.PathLike)):
        raise _err(
            "INVALID_DRAFT",
            "root must be a filesystem path",
            field="root",
            details={"reason": "invalid_root_type"},
        )
    try:
        resolved = Path(root).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise _err(
            "INVALID_DRAFT",
            "The filesystem root cannot be resolved",
            field="root",
            details={"reason": "unresolvable_root"},
        ) from None
    if not resolved.is_dir():
        raise _err(
            "INVALID_DRAFT",
            "The filesystem root must be a directory",
            field="root",
            details={"reason": "root_not_directory"},
        )
    return resolved


def _normalize_relative(
    raw: Any,
    *,
    field: str,
    decode_percent: bool = False,
) -> str:
    if not isinstance(raw, str):
        raise _err(
            "INVALID_DRAFT",
            "A media path must be a string",
            field=field,
            details={"reason": "path_not_string"},
        )
    if not raw.strip() or "\x00" in raw:
        raise _err(
            "INVALID_DRAFT",
            "A media path is empty or contains NUL",
            field=field,
            details={"reason": "invalid_path_syntax"},
        )

    value = unquote(raw) if decode_percent else raw
    stripped = value.strip()
    if (
        stripped.startswith(("/", "\\", "~", "$"))
        or _DRIVE_RE.match(stripped)
        or _SCHEME_RE.match(stripped)
    ):
        raise _err(
            "PATH_ESCAPE",
            "Only root-contained local relative paths are allowed",
            field=field,
            details={"reason": "absolute_uri_or_environment_path"},
        )
    if "\\" in stripped:
        raise _err(
            "PATH_ESCAPE",
            "Backslash path separators are not accepted",
            field=field,
            details={"reason": "backslash_path"},
        )

    segments = stripped.split("/")
    if any(segment == ".." for segment in segments):
        raise _err(
            "PATH_ESCAPE",
            "Parent traversal is not allowed",
            field=field,
            details={"reason": "parent_segment"},
        )
    clean = [segment for segment in segments if segment not in ("", ".")]
    if not clean:
        raise _err(
            "INVALID_DRAFT",
            "The media path does not identify a file",
            field=field,
            details={"reason": "empty_normalized_path"},
        )
    return "/".join(clean)


def _resolve_contained(
    base_dir: Path,
    allowed_root: Path,
    raw: Any,
    *,
    field: str,
    decode_percent: bool = False,
) -> tuple[str, Path]:
    display = _normalize_relative(
        raw, field=field, decode_percent=decode_percent
    )
    try:
        candidate = base_dir.joinpath(*display.split("/")).resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        raise _err(
            "PATH_ESCAPE",
            "The path cannot be resolved safely",
            field=field,
            details={"reason": "unresolvable_path"},
        ) from None

    if not candidate.is_relative_to(allowed_root):
        raise _err(
            "PATH_ESCAPE",
            "The resolved path escapes the allowed root",
            field=field,
            details={"reason": "resolved_outside_root"},
        )
    if not candidate.exists():
        raise _err(
            "MISSING_ASSET",
            "A referenced local file does not exist",
            field=field,
            details={"reason": "not_found"},
        )
    if not candidate.is_file():
        raise _err(
            "INVALID_DRAFT",
            "A referenced local path is not a regular file",
            field=field,
            details={"reason": "not_regular_file"},
        )
    try:
        normalized_output = candidate.relative_to(allowed_root).as_posix()
    except ValueError:
        raise _err(
            "PATH_ESCAPE",
            "The resolved path escapes the allowed root",
            field=field,
            details={"reason": "resolved_outside_root"},
        ) from None
    return normalized_output, candidate


def _media_type_for(path: Path, *, field: str) -> tuple[str, str]:
    suffix = path.suffix.lower()
    info = _MEDIA_EXTENSIONS.get(suffix)
    if info is None:
        raise _err(
            "UNSUPPORTED_MEDIA_TYPE",
            "The media extension is not supported",
            field=field,
            details={"reason": "unsupported_extension"},
        )
    return info


def _validate_media_entry(
    base_dir: Path,
    allowed_root: Path,
    entry: Any,
    *,
    index: int,
    seen_paths: set[Path],
    seen_inodes: set[tuple[int, int]],
    decode_percent: bool = False,
) -> MediaRef:
    field = f"media[{index}]"
    if not isinstance(entry, Mapping):
        raise _err(
            "INVALID_DRAFT",
            "Each media item must be an object",
            field=field,
            details={"reason": "media_item_not_object"},
        )
    unknown = sorted(set(entry) - _MEDIA_FIELDS)
    if unknown:
        raise _err(
            "INVALID_DRAFT",
            "Unknown media fields are not accepted",
            field=field,
            details={"reason": "unknown_media_fields", "fields": unknown},
        )

    raw_path = entry.get("path")
    display, absolute = _resolve_contained(
        base_dir,
        allowed_root,
        raw_path,
        field=f"{field}.path",
        decode_percent=decode_percent,
    )
    inferred_kind, inferred_mime = _media_type_for(
        absolute, field=f"{field}.path"
    )

    if "kind" in entry:
        declared_kind = entry.get("kind")
        if (
            not isinstance(declared_kind, str)
            or declared_kind not in {"image", "video"}
        ):
            raise _err(
                "UNSUPPORTED_MEDIA_TYPE",
                "Media kind must be image or video",
                field=f"{field}.kind",
                details={"reason": "unsupported_media_kind"},
            )
        if declared_kind != inferred_kind:
            raise _err(
                "UNSUPPORTED_MEDIA_TYPE",
                "Declared media kind conflicts with the file extension",
                field=f"{field}.kind",
                details={"reason": "kind_extension_mismatch"},
            )

    if "media_type" in entry:
        declared_mime = entry.get("media_type")
        if not isinstance(declared_mime, str) or not declared_mime.strip():
            raise _err(
                "INVALID_DRAFT",
                "media_type must be a non-empty string",
                field=f"{field}.media_type",
                details={"reason": "invalid_media_type_syntax"},
            )
        normalized_mime = declared_mime.strip().lower()
        if "/" not in normalized_mime:
            raise _err(
                "INVALID_DRAFT",
                "media_type must be a full MIME type",
                field=f"{field}.media_type",
                details={"reason": "invalid_media_type_syntax"},
            )
        if normalized_mime != inferred_mime:
            raise _err(
                "UNSUPPORTED_MEDIA_TYPE",
                "Declared media_type conflicts with the file extension",
                field=f"{field}.media_type",
                details={"reason": "media_type_extension_mismatch"},
            )

    try:
        stat = absolute.stat()
    except OSError:
        raise _err(
            "MISSING_ASSET",
            "A referenced file cannot be read",
            field=f"{field}.path",
            details={"reason": "stat_failed"},
        ) from None
    inode = (stat.st_dev, stat.st_ino)
    if absolute in seen_paths or inode in seen_inodes:
        raise _err(
            "DUPLICATE_ASSET",
            "The same physical file is referenced more than once",
            field=f"{field}.path",
            details={"reason": "duplicate_physical_file", "media_index": index},
        )
    seen_paths.add(absolute)
    seen_inodes.add(inode)
    return MediaRef(kind=inferred_kind, path=display)


def _make_model(
    *,
    content_type: str,
    text: str,
    media: list[MediaRef],
) -> ContentModel:
    if content_type == "text":
        publishable = True
        block_reason = None
    elif content_type == "images":
        if len(media) == 1:
            publishable = True
            block_reason = None
        else:
            publishable = False
            block_reason = "MULTI_IMAGE_UNVERIFIED"
    else:
        publishable = False
        block_reason = "VIDEO_PUBLISH_FROZEN"
    return ContentModel(
        version=1,
        content_type=content_type,
        text=text,
        media=tuple(media),
        layout_mode="ordered_attachments",
        publishable=publishable,
        block_reason=block_reason,
    )


def validate_structured_draft(
    draft: Mapping[str, Any],
    root: str | os.PathLike[str] | None = None,
) -> ContentModel:
    """Validate a structured ContentDraft v1 object against an explicit root."""

    safe_root = _safe_root(root)
    if not isinstance(draft, Mapping):
        raise _err(
            "INVALID_DRAFT",
            "The draft must be an object",
            field="draft",
            details={"reason": "draft_not_object"},
        )
    unknown = sorted(set(draft) - _DRAFT_FIELDS)
    if unknown:
        raise _err(
            "INVALID_DRAFT",
            "Unknown draft fields are not accepted",
            field="draft",
            details={"reason": "unknown_draft_fields", "fields": unknown},
        )

    version = draft.get("version")
    if type(version) is not int or version != 1:
        raise _err(
            "INVALID_DRAFT",
            "version must be the integer 1",
            field="version",
            details={"reason": "unsupported_version"},
        )

    content_type = draft.get("content_type")
    if not isinstance(content_type, str):
        raise _err(
            "INVALID_DRAFT",
            "content_type must be a string",
            field="content_type",
            details={"reason": "content_type_not_string"},
        )
    if content_type not in {"text", "images", "video"}:
        raise _err(
            "UNSUPPORTED_CONTENT_TYPE",
            "content_type must be text, images, or video",
            field="content_type",
            details={"reason": "unsupported_content_type"},
        )

    text = draft.get("text")
    if not isinstance(text, str):
        raise _err(
            "INVALID_DRAFT",
            "text must be a string",
            field="text",
            details={"reason": "text_not_string"},
        )
    if not text.strip():
        raise _err(
            "EMPTY_TEXT",
            "The draft body must contain non-whitespace text",
            field="text",
            details={"reason": "blank_text"},
        )

    layout_mode = draft.get("layout_mode", "ordered_attachments")
    if layout_mode != "ordered_attachments":
        raise _err(
            "UNSUPPORTED_INLINE_LAYOUT",
            "Only ordered attachment layout is supported",
            field="layout_mode",
            details={"reason": "unsupported_layout_mode"},
        )

    if "media" in draft:
        raw_media = draft["media"]
    elif content_type == "text":
        raw_media = []
    else:
        raise _err(
            "INVALID_DRAFT",
            "media is required for image and video drafts",
            field="media",
            details={"reason": "media_required"},
        )
    if not isinstance(raw_media, list):
        raise _err(
            "INVALID_DRAFT",
            "media must be an ordered list",
            field="media",
            details={"reason": "media_not_list"},
        )
    if content_type == "text" and raw_media:
        raise _err(
            "INVALID_DRAFT",
            "Text drafts cannot carry media",
            field="media",
            details={"reason": "text_with_media"},
        )
    if content_type == "video" and not raw_media:
        raise _err(
            "INVALID_DRAFT",
            "Video drafts require exactly one video",
            field="media",
            details={"reason": "video_cardinality", "count": 0},
        )
    if content_type == "images" and not raw_media:
        raise _err(
            "INVALID_DRAFT",
            "Image drafts require at least one image",
            field="media",
            details={"reason": "images_without_media"},
        )

    seen_paths: set[Path] = set()
    seen_inodes: set[tuple[int, int]] = set()
    media: list[MediaRef] = []
    for index, entry in enumerate(raw_media):
        media.append(
            _validate_media_entry(
                safe_root,
                safe_root,
                entry,
                index=index,
                seen_paths=seen_paths,
                seen_inodes=seen_inodes,
            )
        )

    kinds = {item.kind for item in media}
    if content_type == "images" and "video" in kinds:
        raise _err(
            "MIXED_MEDIA_LAYOUT",
            "Image drafts cannot contain a video",
            field="media",
            details={"reason": "media_kind_mismatch"},
        )
    if content_type == "video" and kinds != {"video"}:
        raise _err(
            "MIXED_MEDIA_LAYOUT",
            "Video drafts must contain only one video",
            field="media",
            details={"reason": "media_kind_mismatch"},
        )
    if content_type == "video" and len(media) != 1:
        raise _err(
            "INVALID_DRAFT",
            "Video drafts require exactly one video",
            field="media",
            details={"reason": "video_cardinality", "count": len(media)},
        )
    return _make_model(content_type=content_type, text=text, media=media)


def _mask_inline_code(line: str) -> str:
    chars = list(line)
    cursor = 0
    length = len(line)
    while cursor < length:
        if line[cursor] != "\x60":
            cursor += 1
            continue

        opening_end = cursor
        while opening_end < length and line[opening_end] == "\x60":
            opening_end += 1
        delimiter_length = opening_end - cursor

        search = opening_end
        closing_end = -1
        while search < length:
            if line[search] != "\x60":
                search += 1
                continue
            run_end = search
            while run_end < length and line[run_end] == "\x60":
                run_end += 1
            if run_end - search == delimiter_length:
                closing_end = run_end
                break
            search = run_end

        if closing_end < 0:
            cursor = opening_end
            continue
        for index in range(cursor, closing_end):
            chars[index] = " "
        cursor = closing_end
    return "".join(chars)


def _target_from_token(token: str) -> str:
    value = token.strip()
    if value.startswith("<") and value.endswith(">"):
        return value[1:-1].strip()
    return value


def parse_markdown_draft(
    root: str | os.PathLike[str],
    entry: str = "draft.md",
) -> ContentModel:
    """Parse a root-contained Markdown file and its ordered media lines."""

    safe_root = _safe_root(root)
    entry_display, entry_path = _resolve_contained(
        safe_root, safe_root, entry, field="entry"
    )
    try:
        markdown = entry_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise _err(
            "INVALID_DRAFT",
            "The Markdown entry must be valid UTF-8",
            field="entry",
            details={"reason": "invalid_utf8", "entry": entry_display},
        ) from None
    except OSError:
        raise _err(
            "MISSING_ASSET",
            "The Markdown entry cannot be read",
            field="entry",
            details={"reason": "read_failed", "entry": entry_display},
        ) from None

    references: list[tuple[str, int]] = []
    prose_lines: list[str] = []
    in_fence = False
    for line_number, line in enumerate(markdown.splitlines(keepends=True), start=1):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            prose_lines.append(line)
            continue
        if in_fence:
            prose_lines.append(line)
            continue

        scan = _mask_inline_code(line)
        if _REF_STYLE_RE.search(scan):
            raise _err(
                "INVALID_DRAFT",
                "Reference-style media is not supported",
                field="text",
                details={
                    "reason": "reference_media_unsupported",
                    "line": line_number,
                },
            )
        if _HTML_MEDIA_RE.search(scan):
            raise _err(
                "UNSUPPORTED_INLINE_LAYOUT",
                "HTML media is not supported by the attachment adapter",
                field="text",
                details={"reason": "html_media_unsupported", "line": line_number},
            )

        matches = list(_MEDIA_RE.finditer(scan))
        if not matches:
            if "![" in scan and "![" not in line.replace(scan, ""):
                raise _err(
                    "INVALID_DRAFT",
                    "Malformed Markdown media syntax",
                    field="text",
                    details={"reason": "malformed_media_token", "line": line_number},
                )
            prose_lines.append(line)
            continue
        if len(matches) != 1:
            raise _err(
                "UNSUPPORTED_INLINE_LAYOUT",
                "A line may contain only one standalone media reference",
                field="text",
                details={"reason": "multiple_inline_media", "line": line_number},
            )

        remaining = scan[: matches[0].start()] + scan[matches[0].end() :]
        if remaining.strip():
            raise _err(
                "UNSUPPORTED_INLINE_LAYOUT",
                "Markdown media references must occupy their own line",
                field="text",
                details={"reason": "inline_media_position", "line": line_number},
            )
        target = _target_from_token(matches[0].group(1))
        references.append((target, line_number))

    text = "".join(prose_lines)
    if not text.strip():
        raise _err(
            "EMPTY_TEXT",
            "The Markdown draft must contain non-whitespace body text",
            field="text",
            details={"reason": "blank_text"},
        )

    media_base = entry_path.parent
    seen_paths: set[Path] = set()
    seen_inodes: set[tuple[int, int]] = set()
    media: list[MediaRef] = []
    for index, (target, line_number) in enumerate(references):
        media.append(
            _validate_media_entry(
                media_base,
                safe_root,
                {"path": target},
                index=index,
                seen_paths=seen_paths,
                seen_inodes=seen_inodes,
                decode_percent=True,
            )
        )

    if not media:
        return _make_model(content_type="text", text=text, media=[])
    kinds = {item.kind for item in media}
    if len(kinds) > 1:
        raise _err(
            "MIXED_MEDIA_LAYOUT",
            "Image and video media cannot be mixed in one Markdown draft",
            field="media",
            details={"reason": "image_video_mixed"},
        )
    if "video" in kinds:
        if len(media) != 1:
            raise _err(
                "INVALID_DRAFT",
                "Video drafts require exactly one video",
                field="media",
                details={"reason": "video_cardinality", "count": len(media)},
            )
        return _make_model(content_type="video", text=text, media=media)
    return _make_model(content_type="images", text=text, media=media)
