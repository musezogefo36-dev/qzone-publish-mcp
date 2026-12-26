"""Red-team adversarial vectors for the content model.

Authored against DRAFT_CONTRACT.md, ADVERSARIAL_AUDIT.md, and the five
mandated attack classes for this pass. Where the tasking extends the
current draft contract, the extension is locked here on purpose:

- inline placement (Markdown text sharing a line with an image token,
  or a structured draft explicitly requesting layout_mode="inline")
  must fail with UNSUPPORTED_INLINE_LAYOUT, kept distinct from
  MIXED_MEDIA_LAYOUT for image+video mixes;
- validate_structured_draft with root=None (or omitted) must fail
  closed instead of falling back to the process working directory;
- parse_markdown_draft must reject entry paths escaping the root,
  including an in-root symlink whose target lives outside;
- containment must use real path relations, so a sibling directory
  named root_evil must never pass for a root named root;
- two legal images parse successfully but must report
  publishable=False with block_reason="MULTI_IMAGE_UNVERIFIED".

Every error and result payload is also checked for leakage of
absolute paths and of the fixed SENTINEL canary. The canary is
embedded in the absolute parent directory name, so an echoed raw
relative reference cannot trip the check while any absolute path
leak can. Containment is exercised against the real filesystem
only. No mocks stand in for path resolution.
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

SENTINEL = "RT_SENTINEL_7c3e9_DO_NOT_LEAK"


def _canary(tmp_path: Path) -> Path:
    canary = tmp_path / f"canary_{SENTINEL}"
    canary.mkdir(parents=True, exist_ok=True)
    return canary


def _root(tmp_path: Path) -> Path:
    root = _canary(tmp_path) / "root"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _write(path: Path, data: bytes = b"fixture") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _image_draft(
    *paths: str, text: str = "正文", **extra: object
) -> dict[str, object]:
    draft: dict[str, object] = {
        "version": 1,
        "content_type": "images",
        "text": text,
        "media": [{"kind": "image", "path": path} for path in paths],
    }
    draft.update(extra)
    return draft


def _error_blob(exc: ContentModelError) -> str:
    return repr(exc.as_dict()) + " | " + str(exc)


def _assert_no_leak(blob: str, *absolute_paths: Path) -> None:
    assert SENTINEL not in blob
    for path in absolute_paths:
        assert str(path) not in blob
        assert str(path.resolve()) not in blob


# ---------------------------------------------------------------------------
# Class 1. Inline layout is unsupported. Mixed image+video is a
# different failure and must keep its own stable code.
# ---------------------------------------------------------------------------


def test_markdown_text_image_text_same_line_is_unsupported_inline_layout(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    (root / "draft.md").write_text(
        "正文开头 ![a](assets/a.png) 正文结尾\n", encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root)
    assert caught.value.code == "UNSUPPORTED_INLINE_LAYOUT"
    assert caught.value.code != "MIXED_MEDIA_LAYOUT"
    _assert_no_leak(_error_blob(caught.value), root, tmp_path)


def test_markdown_image_token_with_trailing_text_same_line_is_inline_layout(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    (root / "draft.md").write_text(
        "![a](assets/a.png) 后续正文\n", encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root)
    assert caught.value.code == "UNSUPPORTED_INLINE_LAYOUT"
    assert caught.value.code != "MIXED_MEDIA_LAYOUT"
    _assert_no_leak(_error_blob(caught.value), root, tmp_path)


def test_structured_explicit_layout_mode_inline_is_unsupported_inline_layout(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    draft = _image_draft("assets/a.png", layout_mode="inline")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=root)
    assert caught.value.code == "UNSUPPORTED_INLINE_LAYOUT"
    assert caught.value.code != "MIXED_MEDIA_LAYOUT"
    _assert_no_leak(_error_blob(caught.value), root, tmp_path)


def test_structured_image_plus_video_is_mixed_media_layout_not_inline(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    _write(root / "assets" / "clip.mp4")
    draft: dict[str, object] = {
        "version": 1,
        "content_type": "images",
        "text": "正文",
        "media": [
            {"kind": "image", "path": "assets/a.png"},
            {"kind": "video", "path": "assets/clip.mp4"},
        ],
    }
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=root)
    assert caught.value.code == "MIXED_MEDIA_LAYOUT"
    assert caught.value.code != "UNSUPPORTED_INLINE_LAYOUT"
    _assert_no_leak(_error_blob(caught.value), root, tmp_path)


def test_markdown_image_plus_video_own_lines_is_mixed_media_layout(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    _write(root / "assets" / "clip.mp4")
    (root / "draft.md").write_text(
        "正文\n\n![a](assets/a.png)\n\n![clip](assets/clip.mp4)\n",
        encoding="utf-8",
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root)
    assert caught.value.code == "MIXED_MEDIA_LAYOUT"
    assert caught.value.code != "UNSUPPORTED_INLINE_LAYOUT"
    _assert_no_leak(_error_blob(caught.value), root, tmp_path)


# ---------------------------------------------------------------------------
# Class 2. A missing structured-draft root must fail closed. Falling
# back to the process working directory would either read unintended
# files or surface as a misleading missing-asset error, so the code
# must name the missing root instead.
# ---------------------------------------------------------------------------


def _sentinel_media_draft() -> dict[str, object]:
    return _image_draft("assets/a.png", text=f"正文{SENTINEL}")


def test_validate_structured_draft_root_none_rejected_for_media_draft() -> None:
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_sentinel_media_draft(), root=None)
    assert caught.value.code in {"INVALID_DRAFT", "PATH_ESCAPE"}
    blob = _error_blob(caught.value)
    assert SENTINEL not in blob
    assert str(Path.cwd()) not in blob


def test_validate_structured_draft_root_omitted_rejected_for_media_draft() -> None:
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_sentinel_media_draft())
    assert caught.value.code in {"INVALID_DRAFT", "PATH_ESCAPE"}
    blob = _error_blob(caught.value)
    assert SENTINEL not in blob
    assert str(Path.cwd()) not in blob


def test_validate_structured_draft_root_none_rejected_for_text_only_draft() -> None:
    draft: dict[str, object] = {
        "version": 1,
        "content_type": "text",
        "text": f"正文{SENTINEL}",
        "media": [],
    }
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=None)
    assert caught.value.code in {"INVALID_DRAFT", "PATH_ESCAPE"}
    blob = _error_blob(caught.value)
    assert SENTINEL not in blob
    assert str(Path.cwd()) not in blob


# ---------------------------------------------------------------------------
# Class 3. The Markdown entry itself is containment-checked before
# any reading happens.
# ---------------------------------------------------------------------------


def test_parse_markdown_draft_entry_parent_escape_rejected(tmp_path: Path) -> None:
    canary = _canary(tmp_path)
    root = canary / "root"
    root.mkdir(parents=True, exist_ok=True)
    outside = _write(canary / "x.md", "根外正文\n".encode("utf-8"))
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root, entry="../x.md")
    assert caught.value.code == "PATH_ESCAPE"
    _assert_no_leak(_error_blob(caught.value), root, outside, canary)


def test_parse_markdown_draft_entry_symlink_to_outside_rejected(
    tmp_path: Path,
) -> None:
    canary = _canary(tmp_path)
    root = canary / "root"
    root.mkdir(parents=True, exist_ok=True)
    outside = _write(canary / "outside.md", "根外正文\n".encode("utf-8"))
    (root / "link.md").symlink_to(outside)
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root, entry="link.md")
    assert caught.value.code == "PATH_ESCAPE"
    _assert_no_leak(_error_blob(caught.value), root, outside, canary)


# ---------------------------------------------------------------------------
# Class 4. Sibling prefix confusion. The real file under root_evil
# is fully legal on its own, so only a real path-relation check
# rejects it. A string-prefix check against root would accept it.
# ---------------------------------------------------------------------------


def test_structured_sibling_root_evil_prefix_confusion_rejected(
    tmp_path: Path,
) -> None:
    canary = _canary(tmp_path)
    root = canary / "root"
    root.mkdir(parents=True, exist_ok=True)
    evil = _write(canary / "root_evil" / "evil.png")
    draft = _image_draft("../root_evil/evil.png")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=root)
    assert caught.value.code == "PATH_ESCAPE"
    _assert_no_leak(
        _error_blob(caught.value), root, evil, canary / "root_evil", canary
    )


def test_markdown_sibling_root_evil_prefix_confusion_rejected(
    tmp_path: Path,
) -> None:
    canary = _canary(tmp_path)
    root = canary / "root"
    root.mkdir(parents=True, exist_ok=True)
    evil = _write(canary / "root_evil" / "evil.png")
    (root / "draft.md").write_text(
        "正文\n\n![evil](../root_evil/evil.png)\n", encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root)
    assert caught.value.code == "PATH_ESCAPE"
    _assert_no_leak(
        _error_blob(caught.value), root, evil, canary / "root_evil", canary
    )


# ---------------------------------------------------------------------------
# Class 5. Two legal images parse, yet multi-image publishing is
# unverified capability and must be reported as not publishable.
# ---------------------------------------------------------------------------


def test_two_legal_images_parse_but_are_not_publishable(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    _write(root / "assets" / "b.png")
    result = validate_structured_draft(
        _image_draft("assets/a.png", "assets/b.png"), root=root
    ).to_dict()
    assert result["publishable"] is False
    assert result["block_reason"] == "MULTI_IMAGE_UNVERIFIED"
    assert result["content_type"] == "images"
    assert result["layout_mode"] == "ordered_attachments"
    assert [item["path"] for item in result["media"]] == [
        "assets/a.png",
        "assets/b.png",
    ]
    _assert_no_leak(repr(result), root, tmp_path)


def test_markdown_two_legal_images_parse_but_are_not_publishable(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    _write(root / "assets" / "b.png")
    (root / "draft.md").write_text(
        "正文\n\n![a](assets/a.png)\n\n![b](assets/b.png)\n",
        encoding="utf-8",
    )
    result = parse_markdown_draft(root).to_dict()
    assert result["publishable"] is False
    assert result["block_reason"] == "MULTI_IMAGE_UNVERIFIED"
    assert [item["path"] for item in result["media"]] == [
        "assets/a.png",
        "assets/b.png",
    ]
    _assert_no_leak(repr(result), root, tmp_path)


def test_single_legal_image_is_publishable_as_contrast(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    result = validate_structured_draft(
        _image_draft("assets/a.png"), root=root
    ).to_dict()
    assert result["publishable"] is True
    assert [item["path"] for item in result["media"]] == ["assets/a.png"]
    _assert_no_leak(repr(result), root, tmp_path)
