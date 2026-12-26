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


def _image_draft(*paths: str) -> dict[str, object]:
    return {
        "version": 1,
        "content_type": "images",
        "text": "正文",
        "media": [{"kind": "image", "path": path} for path in paths],
    }


def test_path_traversal_is_rejected_before_touching_outside_file(tmp_path: Path) -> None:
    outside = _write(tmp_path / "outside.png")
    root = tmp_path / "draft"
    root.mkdir()
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_image_draft("../outside.png"), root=root)
    assert caught.value.code == "PATH_ESCAPE"
    assert str(outside) not in repr(caught.value.as_dict())


def test_symlink_escape_is_rejected_even_when_lexical_path_is_inside(tmp_path: Path) -> None:
    outside = _write(tmp_path / "outside.png")
    root = tmp_path / "draft"
    (root / "assets").mkdir(parents=True)
    (root / "assets" / "escape.png").symlink_to(outside)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_image_draft("assets/escape.png"), root=root)
    assert caught.value.code == "PATH_ESCAPE"


def test_missing_asset_is_distinct_from_invalid_path(tmp_path: Path) -> None:
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_image_draft("assets/missing.png"), root=tmp_path)
    assert caught.value.code == "MISSING_ASSET"


def test_same_physical_asset_cannot_be_referenced_twice(tmp_path: Path) -> None:
    _write(tmp_path / "assets" / "one.png")
    draft = _image_draft("assets/one.png", "assets/./one.png")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert caught.value.code == "DUPLICATE_ASSET"


def test_empty_body_is_rejected_even_when_media_exists(tmp_path: Path) -> None:
    _write(tmp_path / "assets" / "one.png")
    draft = _image_draft("assets/one.png")
    draft["text"] = "  \n\t "
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert caught.value.code == "EMPTY_TEXT"


def test_media_order_is_the_caller_order_and_swaps_with_input(tmp_path: Path) -> None:
    _write(tmp_path / "assets" / "a.png")
    _write(tmp_path / "assets" / "b.png")
    first = validate_structured_draft(
        _image_draft("assets/a.png", "assets/b.png"), root=tmp_path
    ).to_dict()
    second = validate_structured_draft(
        _image_draft("assets/b.png", "assets/a.png"), root=tmp_path
    ).to_dict()
    assert [item["path"] for item in first["media"]] == [
        "assets/a.png",
        "assets/b.png",
    ]
    assert [item["path"] for item in second["media"]] == [
        "assets/b.png",
        "assets/a.png",
    ]
    assert first["layout_mode"] == "ordered_attachments"


def test_mixed_image_video_markdown_is_an_unsupported_layout(tmp_path: Path) -> None:
    _write(tmp_path / "assets" / "a.png")
    _write(tmp_path / "assets" / "clip.mp4")
    (tmp_path / "draft.md").write_text(
        "正文\n\n![a](assets/a.png)\n\n![clip](assets/clip.mp4)\n",
        encoding="utf-8",
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(tmp_path)
    assert caught.value.code == "MIXED_MEDIA_LAYOUT"
