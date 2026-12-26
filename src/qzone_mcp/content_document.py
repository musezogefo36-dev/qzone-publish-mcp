"""Compile ordered blocks or restricted Markdown into RenderPlan v1."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from .errors import sanitize_for_output

RENDER_PLAN_VERSION = 1
_image_suffixes = {".png", ".jpg", ".jpeg"}
_video_suffixes = {".mp4"}
_media_line = re.compile(
    r"^!\[(?P<caption>[^\]\n]*)\]\(\s*"
    r"(?P<target><[^>\n]+>|[^)\s]+)"
    r"(?:\s+[\"'][^\"'\n]*[\"'])?\s*\)$"
)
_image_marker = re.compile(r"(?<!\\)!\[[^\]\n]*\]\([^)\n]*\)")
_escaped_image = re.compile(r"\\!\[[^\]\n]*\]\([^)\n]*\)")
_reference_image = re.compile(r"!\[[^\]\n]*\]\[[^\]\n]*\]")
_link = re.compile(r"(?<!!)\[[^\]\n]+\]\([^)\n]+\)")
_emphasis = re.compile(
    r"(?<!\\)(?:\*\*[^*\n]+\*\*|\*[^*\n]+\*|__[^_\n]+__|_[^_\n]+_)"
)
_heading = re.compile(r"^\s{0,3}#{1,6}\s")
_list_item = re.compile(r"^\s{0,3}(?:[-+*]|\d+[.)])\s+")
_blockquote = re.compile(r"^\s{0,3}>\s?")
_html_tag = re.compile(r"</?[A-Za-z][^>\n]*>")
_drive = re.compile(r"^[A-Za-z]:")
_scheme = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_fence_mark = re.compile(r"^\s{0,3}(?:%s|~~~)" % (chr(96) * 3))


class DocumentInputError(ValueError):
    """Stable input error for the unified article entry."""

    def __init__(
        self,
        message: str,
        *,
        field: str,
        reason: str,
        details: Mapping[str, Any] | None = None,
        block_index: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = "INPUT_INVALID"
        self.message = message
        payload: dict[str, Any] = {
            "write_attempted": False,
            "network_calls": 0,
            "runtime_calls": 0,
            "reason": reason,
            "field": field,
        }
        if block_index is not None:
            payload["block_index"] = block_index
        if details:
            payload.update(sanitize_for_output(dict(details)))
        self.details = payload

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "status": "invalid_input",
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
            },
            "write_attempted": False,
            "network_calls": 0,
            "runtime_calls": 0,
            "retry_safe": True,
        }


@dataclass(frozen=True)
class CompiledDocument:
    render_plan: dict[str, Any]
    block_capabilities: list[dict[str, Any]]
    composition_capabilities: list[dict[str, Any]]
    blockers: list[dict[str, Any]]
    blocked_dimensions: list[str]
    next_actions: list[dict[str, Any]]
    publishable: bool


def _error(
    message: str,
    *,
    field: str,
    reason: str,
    block_index: int | None = None,
    details: Mapping[str, Any] | None = None,
) -> DocumentInputError:
    return DocumentInputError(
        message,
        field=field,
        reason=reason,
        block_index=block_index,
        details=details,
    )


def _resolved_root(content_root: str | os.PathLike[str]) -> Path:
    try:
        root = Path(content_root).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise _error("content_root is not resolvable", field="root", reason="INVALID_ROOT") from None
    if not root.is_dir():
        raise _error("content_root is not a directory", field="root", reason="INVALID_ROOT")
    return root


def _relative_segments(value: Any, *, field: str, decode: bool = False) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise _error("path must be a non-empty relative string", field=field, reason="INVALID_PATH")
    raw = unquote(value) if decode else value
    stripped = raw.strip()
    if (
        stripped.startswith(("/", "\\", "~", "$"))
        or _drive.match(stripped)
        or _scheme.match(stripped)
    ):
        raise _error("only root-relative paths are allowed", field=field, reason="PATH_ESCAPE")
    if "\\" in stripped:
        raise _error("backslash paths are not allowed", field=field, reason="PATH_ESCAPE")
    pieces = stripped.split("/")
    if any(piece == ".." for piece in pieces):
        raise _error("parent traversal is not allowed", field=field, reason="PATH_ESCAPE")
    clean = [piece for piece in pieces if piece not in ("", ".")]
    if not clean:
        raise _error("path does not identify a file", field=field, reason="INVALID_PATH")
    return "/".join(clean)


def _contained_path(
    root: Path,
    base_dir: Path,
    raw: Any,
    *,
    field: str,
    decode: bool = False,
) -> tuple[str, Path]:
    relative = _relative_segments(raw, field=field, decode=decode)
    try:
        candidate = base_dir.joinpath(*relative.split("/")).resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        raise _error("path cannot be resolved", field=field, reason="INVALID_PATH") from None
    if not candidate.is_relative_to(root):
        raise _error("path escapes content_root", field=field, reason="PATH_ESCAPE")
    if not candidate.is_file():
        raise _error("referenced file does not exist", field=field, reason="MISSING_ASSET")
    return candidate.relative_to(root).as_posix(), candidate


def _media_from_path(
    root: Path,
    base_dir: Path,
    raw: Any,
    *,
    field: str,
    block_index: int,
    decode: bool = False,
) -> tuple[str, str, Path]:
    try:
        display, path = _contained_path(root, base_dir, raw, field=field, decode=decode)
    except DocumentInputError as exc:
        exc.details["block_index"] = block_index
        exc.details["field"] = field
        raise
    suffix = path.suffix.lower()
    if suffix in _image_suffixes:
        return "image", display, path
    if suffix in _video_suffixes:
        return "video", display, path
    raise _error(
        "media extension is not supported",
        field=field,
        reason="UNSUPPORTED_MEDIA_TYPE",
        block_index=block_index,
    )


def _normalize_blocks(document: Mapping[str, Any], root: Path) -> list[dict[str, Any]]:
    raw_blocks = document.get("blocks")
    if not isinstance(raw_blocks, list) or not raw_blocks:
        raise _error("blocks must be a non-empty array", field="document.blocks", reason="EMPTY_DOCUMENT")
    normalized: list[dict[str, Any]] = []
    seen_paths: set[Path] = set()
    seen_inodes: set[tuple[int, int]] = set()
    for index, raw in enumerate(raw_blocks):
        field = f"document.blocks[{index}]"
        if not isinstance(raw, Mapping):
            raise _error("block must be an object", field=field, reason="INVALID_BLOCK", block_index=index)
        kind = raw.get("type")
        if kind == "paragraph":
            unknown = sorted(set(raw) - {"type", "text"})
            if unknown:
                raise _error(
                    "unknown paragraph fields",
                    field=field,
                    reason="UNKNOWN_FIELDS",
                    block_index=index,
                    details={"fields": unknown},
                )
            text = raw.get("text")
            if not isinstance(text, str) or not text.strip():
                raise _error(
                    "paragraph text must be non-empty",
                    field=f"{field}.text",
                    reason="EMPTY_PARAGRAPH",
                    block_index=index,
                )
            normalized.append({"type": "paragraph", "text": text})
            continue
        if kind not in {"image", "video"}:
            raise _error(
                "block type must be paragraph, image, or video",
                field=f"{field}.type",
                reason="UNSUPPORTED_BLOCK_TYPE",
                block_index=index,
            )
        unknown = sorted(set(raw) - {"type", "path", "caption"})
        if unknown:
            raise _error(
                "unknown media block fields",
                field=field,
                reason="UNKNOWN_FIELDS",
                block_index=index,
                details={"fields": unknown},
            )
        caption = raw.get("caption")
        if "caption" not in raw:
            raise _error(
                "media caption is required",
                field=f"{field}.caption",
                reason="CAPTION_REQUIRED",
                block_index=index,
            )
        if not isinstance(caption, str) or not caption.strip():
            raise _error(
                "media caption must be non-empty text",
                field=f"{field}.caption",
                reason="INVALID_CAPTION",
                block_index=index,
            )
        inferred, display, path = _media_from_path(
            root,
            root,
            raw.get("path"),
            field=f"{field}.path",
            block_index=index,
        )
        if inferred != kind:
            raise _error(
                "block type conflicts with media extension",
                field=f"{field}.type",
                reason="UNSUPPORTED_MEDIA_TYPE",
                block_index=index,
            )
        try:
            stat = path.stat()
        except OSError:
            raise _error(
                "media file cannot be read",
                field=f"{field}.path",
                reason="MISSING_ASSET",
                block_index=index,
            ) from None
        inode = (stat.st_dev, stat.st_ino)
        if path in seen_paths or inode in seen_inodes:
            raise _error(
                "the same physical file is referenced more than once",
                field=f"{field}.path",
                reason="DUPLICATE_ASSET",
                block_index=index,
                details={"media_index": index},
            )
        seen_paths.add(path)
        seen_inodes.add(inode)
        normalized.append(
            {"type": kind, "path": display, "caption": caption}
        )
    return normalized


def _mask_escaped_images(line: str) -> str:
    return _escaped_image.sub(lambda match: " " * len(match.group(0)), line)


def _reject_markdown_semantics(line: str, line_number: int) -> None:
    details = {"line": line_number}
    if _heading.match(line) or _list_item.match(line) or _blockquote.match(line):
        raise _error(
            "heading, list, and blockquote Markdown are not supported",
            field="document.entry",
            reason="UNSUPPORTED_MARKDOWN_SEMANTICS",
            details=details,
        )
    if _html_tag.search(line):
        raise _error(
            "raw HTML in Markdown is not supported",
            field="document.entry",
            reason="UNSUPPORTED_MARKDOWN_SEMANTICS",
            details=details,
        )
    if _reference_image.search(line) or _link.search(line):
        raise _error(
            "reference images and Markdown links are not supported",
            field="document.entry",
            reason="EMBED_UNVERIFIED",
            details=details,
        )
    if _emphasis.search(line) or chr(96) in line:
        raise _error(
            "emphasis and inline code Markdown are not supported",
            field="document.entry",
            reason="RICH_TEXT_UNVERIFIED",
            details=details,
        )


def _normalize_markdown(document: Mapping[str, Any], root: Path) -> list[dict[str, Any]]:
    entry_display, entry_path = _contained_path(
        root,
        root,
        document.get("entry"),
        field="document.entry",
    )
    if entry_path.suffix.lower() != ".md":
        raise _error(
            "Markdown entry must use .md",
            field="document.entry",
            reason="UNSUPPORTED_MEDIA_TYPE",
        )
    try:
        text = entry_path.read_text(encoding="utf-8-sig")
    except (UnicodeDecodeError, OSError):
        raise _error(
            "Markdown entry must be readable UTF-8",
            field="document.entry",
            reason="INVALID_MARKDOWN",
        ) from None
    lines = text.splitlines()
    saw_fence = False
    in_fence = False
    for line in lines:
        if _fence_mark.match(line):
            saw_fence = True
            in_fence = not in_fence
    if in_fence:
        raise _error(
            "Markdown code fence is not closed",
            field="document.entry",
            reason="UNCLOSED_FENCE",
        )
    if saw_fence:
        raise _error(
            "fenced code blocks are not supported",
            field="document.entry",
            reason="UNSUPPORTED_MARKDOWN_SEMANTICS",
        )

    normalized: list[dict[str, Any]] = []
    paragraph_lines: list[str] = []
    seen_paths: set[Path] = set()
    seen_inodes: set[tuple[int, int]] = set()

    def flush_paragraph() -> None:
        if paragraph_lines:
            normalized.append({"type": "paragraph", "text": "\n".join(paragraph_lines)})
            paragraph_lines.clear()

    for line_number, line in enumerate(lines, start=1):
        stripped = line.strip()
        masked = _mask_escaped_images(line)
        media_match = _media_line.fullmatch(masked)
        if media_match is not None:
            flush_paragraph()
            index = len(normalized)
            caption = media_match.group("caption").strip()
            if not caption:
                raise _error(
                    "Markdown image caption is required",
                    field=f"document.blocks[{index}].caption",
                    reason="CAPTION_REQUIRED",
                    block_index=index,
                    details={"line": line_number},
                )
            target = media_match.group("target").strip()
            if target.startswith("<") and target.endswith(">"):
                target = target[1:-1].strip()
            kind, display, path = _media_from_path(
                root,
                entry_path.parent,
                target,
                field=f"document.blocks[{index}].path",
                block_index=index,
                decode=True,
            )
            try:
                stat = path.stat()
            except OSError:
                raise _error(
                    "media file cannot be read",
                    field=f"document.blocks[{index}].path",
                    reason="MISSING_ASSET",
                    block_index=index,
                ) from None
            inode = (stat.st_dev, stat.st_ino)
            if path in seen_paths or inode in seen_inodes:
                raise _error(
                    "the same physical file is referenced more than once",
                    field=f"document.blocks[{index}].path",
                    reason="DUPLICATE_ASSET",
                    block_index=index,
                    details={"line": line_number},
                )
            seen_paths.add(path)
            seen_inodes.add(inode)
            normalized.append({"type": kind, "path": display, "caption": caption})
            continue
        if _image_marker.search(masked):
            raise _error(
                "Markdown media must occupy its own line",
                field="document.entry",
                reason="UNSUPPORTED_INLINE_LAYOUT",
                details={"line": line_number},
            )
        if "![" in masked:
            raise _error(
                "malformed Markdown media syntax",
                field="document.entry",
                reason="MALFORMED_MEDIA",
                details={"line": line_number},
            )
        if not stripped:
            flush_paragraph()
            continue
        _reject_markdown_semantics(masked, line_number)
        paragraph_lines.append(stripped)
    flush_paragraph()
    if not normalized:
        raise _error("document contains no blocks", field="document", reason="EMPTY_DOCUMENT")
    return normalized


def _render_plan(blocks: list[dict[str, Any]]) -> dict[str, Any]:
    rendered: list[dict[str, Any]] = []
    media_order: list[dict[str, Any]] = []
    for index, block in enumerate(blocks):
        if block["type"] == "paragraph":
            rendered.append({"index": index, "type": "paragraph", "text": block["text"]})
            continue
        rendered.append(
            {
                "index": index,
                "type": block["type"],
                "path": block["path"],
                "caption": block["caption"],
            }
        )
        media_order.append(
            {
                "ordinal": len(media_order),
                "block_index": index,
                "kind": block["type"],
                "path": block["path"],
            }
        )
    return {
        "render_plan_version": RENDER_PLAN_VERSION,
        "layout_intent": "ordered_blocks",
        "blocks": rendered,
        "media_order": media_order,
    }


def _capabilities(blocks: list[dict[str, Any]]) -> tuple[Any, ...]:
    block_caps: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    next_actions: list[dict[str, Any]] = []
    images = sum(block["type"] == "image" for block in blocks)
    videos = sum(block["type"] == "video" for block in blocks)
    paragraphs = sum(block["type"] == "paragraph" for block in blocks)
    media = images + videos
    for index, block in enumerate(blocks):
        kind = block["type"]
        if kind == "paragraph":
            block_caps.append(
                {"index": index, "type": kind, "status": "verified", "reason_code": None}
            )
            continue
        if kind == "image":
            reason = "IMAGE_CAPTION_UNVERIFIED"
            status = "unverified"
            extra = []
        else:
            reason = "VIDEO_PUBLISH_FROZEN"
            status = "frozen"
            extra = ["VIDEO_CAPTION_UNVERIFIED"]
        block_caps.append(
            {"index": index, "type": kind, "status": status, "reason_code": reason}
        )
        for code in [reason, *extra]:
            blockers.append({"block_index": index, "block_type": kind, "reason_code": code})
            next_actions.append(
                {"action": "replace_or_remove_block", "block_index": index, "reason_code": code}
            )

    compositions: list[dict[str, Any]] = []
    blocked_dimensions: list[str] = []

    def composition(dimension: str, status: str, reason: str | None = None) -> None:
        compositions.append(
            {"dimension": dimension, "status": status, "reason_code": reason}
        )
        if status != "verified":
            blocked_dimensions.append(dimension)
            blockers.append({"dimension": dimension, "reason_code": reason})
            next_actions.append(
                {"action": "modify_document", "dimension": dimension, "reason_code": reason}
            )

    if len(blocks) == 1:
        composition("ordered_block_layout", "verified")
    else:
        composition(
            "ordered_block_layout",
            "unverified",
            "ORDERED_BLOCK_LAYOUT_UNVERIFIED",
        )
    if paragraphs <= 1:
        composition("block_join", "verified")
    else:
        composition("block_join", "unverified", "BLOCK_JOIN_UNVERIFIED")
    if images and videos:
        composition("mixed_media", "unverified", "MIXED_MEDIA_UNVERIFIED")
    else:
        composition("mixed_media", "verified")
    if images > 1:
        composition("multi_image", "unverified", "MULTI_IMAGE_UNVERIFIED")
    if media > 1:
        composition("media_order", "unverified", "MEDIA_ORDER_UNVERIFIED")
    if media:
        composition("captions", "unverified", "CAPTION_RENDER_UNVERIFIED")
    return block_caps, compositions, blockers, blocked_dimensions, next_actions


def compile_document(
    document: Mapping[str, Any],
    content_root: str | os.PathLike[str],
) -> CompiledDocument:
    """Compile blocks or restricted Markdown with one shared RenderPlan path."""

    if not isinstance(document, Mapping):
        raise _error("document must be an object", field="document", reason="INVALID_DOCUMENT")
    root = _resolved_root(content_root)
    copied = dict(document)
    if "version" in copied:
        if type(copied["version"]) is not int or copied["version"] != 1:
            raise _error("document version must be the integer 1", field="version", reason="UNSUPPORTED_VERSION")
        copied.pop("version")
    source_format = copied.get("source_format")
    if source_format is None:
        if "blocks" in copied and "entry" not in copied:
            source_format = "blocks"
        elif "entry" in copied and "blocks" not in copied:
            source_format = "markdown"
    allowed: dict[str, set[str]] = {
        "blocks": {"source_format", "blocks"},
        "markdown": {"source_format", "entry"},
    }
    if source_format not in allowed:
        raise _error(
            "source_format must be blocks or markdown",
            field="document.source_format",
            reason="UNSUPPORTED_SOURCE_FORMAT",
        )
    unknown = sorted(set(copied) - allowed[source_format])
    if unknown:
        raise _error(
            "unknown document fields are not accepted",
            field="document",
            reason="UNKNOWN_FIELDS",
            details={"fields": unknown},
        )
    if source_format == "blocks":
        blocks = _normalize_blocks(copied, root)
    else:
        blocks = _normalize_markdown(copied, root)
    render_plan = _render_plan(blocks)
    block_caps, compositions, blockers, blocked_dimensions, actions = _capabilities(blocks)
    return CompiledDocument(
        render_plan=render_plan,
        block_capabilities=block_caps,
        composition_capabilities=compositions,
        blockers=blockers,
        blocked_dimensions=blocked_dimensions,
        next_actions=actions,
        publishable=not blockers,
    )
