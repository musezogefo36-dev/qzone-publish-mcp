"""Mirror red cases for the frozen v1 content contract.

These assertions are intentionally authored before the remaining implementation
fixes. Run with a project-local TMPDIR so every generated path stays in .cache.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qzone_mcp.content_model import (  # noqa: E402
    ContentModelError,
    parse_markdown_draft,
    validate_structured_draft,
)


def _write(path: Path, data: bytes = b"fixture") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_explicit_kind_null_is_not_treated_as_omitted(tmp_path: Path) -> None:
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


def test_double_backtick_inline_code_is_literal_not_media(
    tmp_path: Path,
) -> None:
    (tmp_path / "draft.md").write_text(
        "说明 ``![ghost](assets/ghost.png)`` 结束。\n",
        encoding="utf-8",
    )

    result = parse_markdown_draft(tmp_path).to_dict()

    assert result["content_type"] == "text"
    assert result["media"] == []
    assert "![ghost](assets/ghost.png)" in result["text"]


def test_ordinary_reference_link_definition_is_not_an_image_reference(
    tmp_path: Path,
) -> None:
    (tmp_path / "draft.md").write_text(
        "请查看[项目说明][docs]。\n\n[docs]: https://example.test/page\n",
        encoding="utf-8",
    )

    result = parse_markdown_draft(tmp_path).to_dict()

    assert result["content_type"] == "text"
    assert result["media"] == []
    assert "[docs]: https://example.test/page" in result["text"]


@pytest.mark.parametrize(
    "rel,data,content_type,kind",
    [
        ("assets/empty.png", b"", "images", "image"),
        ("assets/jpeg-in.png", b"fixture", "images", "image"),
        ("assets/png-in.mp4", b"fixture", "video", "video"),
    ],
)
def test_media_bytes_and_zero_byte_files_are_not_inspected(
    tmp_path: Path,
    rel: str,
    data: bytes,
    content_type: str,
    kind: str,
) -> None:
    _write(tmp_path / rel, data)
    draft = {
        "version": 1,
        "content_type": content_type,
        "text": "正文",
        "media": [{"kind": kind, "path": rel}],
    }

    result = validate_structured_draft(draft, root=tmp_path).to_dict()

    assert result["media"] == [{"kind": kind, "path": rel}]
