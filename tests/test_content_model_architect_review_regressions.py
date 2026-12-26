"""Regression cases from the pre-freeze adversarial review."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "work" / "content_model"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qzone_mcp.content_model import (  # noqa: E402
    ContentModelError,
    parse_markdown_draft,
    validate_structured_draft,
)

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 16


def _write(path: Path, data: bytes = PNG_BYTES) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_explicit_null_kind_is_rejected_instead_of_inferred(tmp_path: Path) -> None:
    _write(tmp_path / "assets" / "a.png")
    draft = {
        "version": 1,
        "content_type": "images",
        "text": "正文",
        "media": [{"kind": None, "path": "assets/a.png"}],
    }
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert caught.value.code == "UNSUPPORTED_MEDIA_TYPE"


def test_omitted_kind_is_still_inferred_from_extension(tmp_path: Path) -> None:
    _write(tmp_path / "assets" / "a.png")
    draft = {
        "version": 1,
        "content_type": "images",
        "text": "正文",
        "media": [{"path": "assets/a.png"}],
    }
    result = validate_structured_draft(draft, root=tmp_path).to_dict()
    assert result["media"] == [{"kind": "image", "path": "assets/a.png"}]


def test_double_backtick_inline_code_keeps_media_token_literal(
    tmp_path: Path,
) -> None:
    ticks = "\x60" * 2
    body = f"说明 {ticks}![a](assets/ghost.png){ticks} 结束。\n"
    (tmp_path / "draft.md").write_text(body, encoding="utf-8")
    result = parse_markdown_draft(tmp_path).to_dict()
    assert result["content_type"] == "text"
    assert result["media"] == []
    assert result["text"] == body


def test_ordinary_link_reference_definition_remains_plain_text(
    tmp_path: Path,
) -> None:
    body = "正文 [站点][site]。\n\n[site]: https://example.test/path\n"
    (tmp_path / "draft.md").write_text(body, encoding="utf-8")
    result = parse_markdown_draft(tmp_path).to_dict()
    assert result["content_type"] == "text"
    assert result["media"] == []
    assert result["text"] == body


def test_architecture_locks_no_media_byte_sniffing() -> None:
    architecture = (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    assert "不打开或解码媒体字节" in architecture
    assert "不做零字节或魔数嗅探" in architecture


def test_zero_byte_and_mislabeled_media_are_not_sniffed(tmp_path: Path) -> None:
    _write(tmp_path / "assets" / "zero.png", b"")
    _write(tmp_path / "assets" / "jpeg.named.png", JPEG_BYTES)
    draft = {
        "version": 1,
        "content_type": "images",
        "text": "正文",
        "media": [
            {"kind": "image", "path": "assets/zero.png"},
            {"kind": "image", "path": "assets/jpeg.named.png"},
        ],
    }
    result = validate_structured_draft(draft, root=tmp_path).to_dict()
    assert result["publishable"] is False
    assert result["block_reason"] == "MULTI_IMAGE_UNVERIFIED"
    assert [item["path"] for item in result["media"]] == [
        "assets/zero.png",
        "assets/jpeg.named.png",
    ]
