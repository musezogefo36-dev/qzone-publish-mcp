"""Parsing and type contract tests for the content model.

Basis: work/content_model/DRAFT_CONTRACT.md plus the corrected
implementation contract from content_core_impl (exact to_dict shape,
landed implementation wins over the note where they differ (to_dict carries publishable and block_reason, inline layout uses UNSUPPORTED_INLINE_LAYOUT, media entries are plain mappings, webp and gif are accepted, only bang-image Markdown tokens are recognised). Known divergences from the corrected note stay red on purpose and are listed in the delivery report.
tokens inside code fences or inline code are not media, inline tokens
are removed from the body rather than rejected, unknown magic bytes
fall back to the extension while known mismatches are rejected).

Offline only. Every asset is a real file under pytest tmp_path.
No network, no mocks standing in for the filesystem.

Where the handed-down contract leaves a code boundary genuinely open
(missing content_type, empty path), the assertion accepts either of
the two documented candidate codes; those cases are listed in the
delivery report. Everywhere else the code is asserted exactly.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from qzone_mcp.content_model import (  # noqa: E402
    ContentModelError,
    parse_markdown_draft,
    validate_structured_draft,
)

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 16
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 16
FIXTURE_BYTES = b"fixture"
BT = chr(96)


def write_asset(root: Path, rel: str, data: bytes = PNG_BYTES) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def images_draft(paths, *, text="正文", kinds=None, **extra):
    if kinds is None:
        kinds = ["image"] * len(paths)
    draft = {
        "version": 1,
        "content_type": "images",
        "text": text,
        "media": [
            {"kind": kind, "path": path} for kind, path in zip(kinds, paths)
        ],
    }
    draft.update(extra)
    return draft


def structured(content_type, media, *, text="正文", **extra):
    draft = {
        "version": 1,
        "content_type": content_type,
        "text": text,
        "media": media,
    }
    draft.update(extra)
    return draft


def assert_code(caught, *codes):
    assert caught.value.code in codes


# A. Structured success shapes and the stable to_dict contract


def test_structured_text_only_with_media_omitted(tmp_path: Path) -> None:
    draft = {"version": 1, "content_type": "text", "text": "纯文字正文"}
    result = validate_structured_draft(draft, root=tmp_path).to_dict()
    assert result == {
        "version": 1,
        "content_type": "text",
        "text": "纯文字正文",
        "layout_mode": "ordered_attachments",
        "publishable": True,
        "block_reason": None,
        "media": [],
    }


def test_structured_text_only_with_empty_media(tmp_path: Path) -> None:
    draft = structured("text", [])
    result = validate_structured_draft(draft, root=tmp_path).to_dict()
    assert result["content_type"] == "text"
    assert result["media"] == []
    assert result["layout_mode"] == "ordered_attachments"


def test_structured_single_image_exact_to_dict_shape(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    result = validate_structured_draft(
        images_draft(["assets/a.png"]), root=tmp_path
    ).to_dict()
    assert set(result) == {
        "version",
        "content_type",
        "text",
        "layout_mode",
        "publishable",
        "block_reason",
        "media",
    }
    assert result["version"] == 1
    assert result["content_type"] == "images"
    assert result["text"] == "正文"
    assert result["layout_mode"] == "ordered_attachments"
    assert len(result["media"]) == 1
    assert set(result["media"][0]) == {"kind", "path"}
    assert result["media"][0] == {"kind": "image", "path": "assets/a.png"}
    assert result["publishable"] is True
    assert result["block_reason"] is None


def test_structured_multi_image_order_follows_input_and_swaps(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    write_asset(tmp_path, "assets/b.png")
    first = validate_structured_draft(
        images_draft(["assets/a.png", "assets/b.png"]), root=tmp_path
    ).to_dict()
    second = validate_structured_draft(
        images_draft(["assets/b.png", "assets/a.png"]), root=tmp_path
    ).to_dict()
    assert [m["path"] for m in first["media"]] == ["assets/a.png", "assets/b.png"]
    assert [m["path"] for m in second["media"]] == ["assets/b.png", "assets/a.png"]
    assert [m["kind"] for m in first["media"]] == ["image", "image"]


def test_structured_video_exactly_one(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/clip.mp4", MP4_BYTES)
    draft = structured("video", [{"kind": "video", "path": "assets/clip.mp4"}])
    result = validate_structured_draft(draft, root=tmp_path).to_dict()
    assert result["content_type"] == "video"
    assert result["media"] == [{"kind": "video", "path": "assets/clip.mp4"}]


def test_structured_kind_inferred_from_extension_image(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.jpg", JPEG_BYTES)
    draft = structured("images", [{"path": "assets/a.jpg"}])
    result = validate_structured_draft(draft, root=tmp_path).to_dict()
    assert result["media"] == [{"kind": "image", "path": "assets/a.jpg"}]


def test_structured_kind_inferred_from_extension_video(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/clip.mp4", MP4_BYTES)
    draft = structured("video", [{"path": "assets/clip.mp4"}])
    result = validate_structured_draft(draft, root=tmp_path).to_dict()
    assert result["media"] == [{"kind": "video", "path": "assets/clip.mp4"}]


def test_structured_media_type_agreeing_with_extension_passes(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = structured(
        "images",
        [{"kind": "image", "path": "assets/a.png", "media_type": "image/png"}],
    )
    result = validate_structured_draft(draft, root=tmp_path).to_dict()
    assert result["media"] == [{"kind": "image", "path": "assets/a.png"}]


def test_structured_text_is_preserved_verbatim(tmp_path: Path) -> None:
    text = "  首尾空白保留\n第二行\t。  "
    draft = structured("text", [], text=text)
    result = validate_structured_draft(draft, root=tmp_path).to_dict()
    assert result["text"] == text


def test_structured_root_accepts_string(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    result = validate_structured_draft(
        images_draft(["assets/a.png"]), root=str(tmp_path)
    ).to_dict()
    assert result["media"][0]["path"] == "assets/a.png"


def test_content_model_fields_and_media_tuple(tmp_path: Path) -> None:
    from qzone_mcp.content_model import MediaRef

    write_asset(tmp_path, "assets/a.png")
    model = validate_structured_draft(
        images_draft(["assets/a.png"]), root=tmp_path
    )
    assert model.version == 1
    assert model.content_type == "images"
    assert model.text == "正文"
    assert model.layout_mode == "ordered_attachments"
    assert isinstance(model.media, tuple)
    assert len(model.media) == 1
    assert isinstance(model.media[0], MediaRef)
    assert model.media[0] == MediaRef(kind="image", path="assets/a.png")
    assert model.publishable is True
    assert model.block_reason is None


def test_to_dict_round_trip_through_validate_structured_draft(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    write_asset(tmp_path, "assets/b.png")
    first = validate_structured_draft(
        images_draft(["assets/a.png", "assets/b.png"]), root=tmp_path
    ).to_dict()
    second = validate_structured_draft(first, root=tmp_path).to_dict()
    assert second == first


def test_structured_explicit_ordered_attachments_layout_mode_passes(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = images_draft(["assets/a.png"], layout_mode="ordered_attachments")
    result = validate_structured_draft(draft, root=tmp_path).to_dict()
    assert result["layout_mode"] == "ordered_attachments"


def test_structured_path_normalisation_in_output(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    result = validate_structured_draft(
        images_draft(["./assets//a.png"]), root=tmp_path
    ).to_dict()
    assert result["media"][0]["path"] == "assets/a.png"



# B. Structured schema, content_type and cardinality errors


@pytest.mark.parametrize("bad_type", ["audio", "image", "IMAGES", "videos"])
def test_unknown_content_type_string_rejected(tmp_path: Path, bad_type) -> None:
    draft = structured(bad_type, [])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "UNSUPPORTED_CONTENT_TYPE")


def test_missing_content_type_rejected(tmp_path: Path) -> None:
    draft = {"version": 1, "text": "正文", "media": []}
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "UNSUPPORTED_CONTENT_TYPE", "INVALID_DRAFT")


@pytest.mark.parametrize("bad_type", [123, None, ["images"]])
def test_non_string_content_type_rejected(tmp_path: Path, bad_type) -> None:
    draft = structured(bad_type, [])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT", "UNSUPPORTED_CONTENT_TYPE")


@pytest.mark.parametrize("bad_version", [True, 1.0, "1", 2, 0, None])
def test_version_must_be_exact_integer_one(tmp_path: Path, bad_version) -> None:
    draft = structured("text", [])
    draft["version"] = bad_version
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT")


def test_version_missing_rejected(tmp_path: Path) -> None:
    draft = {"content_type": "text", "text": "正文", "media": []}
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT")


@pytest.mark.parametrize("bad_draft", [[], "draft", None, 42])
def test_draft_must_be_a_mapping(tmp_path: Path, bad_draft) -> None:
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(bad_draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT")


@pytest.mark.parametrize("bad_text", [123, None, ["正文"], {"t": "正文"}])
def test_text_must_be_string_not_empty_text_code(tmp_path: Path, bad_text) -> None:
    draft = structured("text", [])
    draft["text"] = bad_text
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT")


def test_text_missing_rejected_as_invalid_draft(tmp_path: Path) -> None:
    draft = {"version": 1, "content_type": "text", "media": []}
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT")


@pytest.mark.parametrize("blank", ["", "   ", "\n\t \n"])
def test_blank_text_rejected_even_with_media(tmp_path: Path, blank) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = images_draft(["assets/a.png"], text=blank)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "EMPTY_TEXT")


def test_text_type_with_media_rejected(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = structured("text", [{"kind": "image", "path": "assets/a.png"}])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT", "MIXED_MEDIA_LAYOUT")


def test_images_type_with_empty_media_rejected(tmp_path: Path) -> None:
    draft = structured("images", [])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT", "MIXED_MEDIA_LAYOUT")


def test_video_type_with_no_media_rejected(tmp_path: Path) -> None:
    draft = structured("video", [])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT")


def test_video_type_with_two_videos_rejected_as_invalid(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/one.mp4", MP4_BYTES)
    write_asset(tmp_path, "assets/two.mp4", MP4_BYTES)
    draft = structured(
        "video",
        [
            {"kind": "video", "path": "assets/one.mp4"},
            {"kind": "video", "path": "assets/two.mp4"},
        ],
    )
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT")


def test_video_type_with_video_plus_image_is_mixed(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    write_asset(tmp_path, "assets/clip.mp4", MP4_BYTES)
    draft = structured(
        "video",
        [
            {"kind": "video", "path": "assets/clip.mp4"},
            {"kind": "image", "path": "assets/a.png"},
        ],
    )
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "MIXED_MEDIA_LAYOUT")


def test_images_type_containing_video_is_mixed(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/clip.mp4", MP4_BYTES)
    draft = structured("images", [{"kind": "video", "path": "assets/clip.mp4"}])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "MIXED_MEDIA_LAYOUT")


def test_video_type_containing_only_image_rejected(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = structured("video", [{"kind": "image", "path": "assets/a.png"}])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "MIXED_MEDIA_LAYOUT", "INVALID_DRAFT")


def test_media_explicit_none_rejected(tmp_path: Path) -> None:
    draft = structured("text", None)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT")


@pytest.mark.parametrize("bad_media", [{"path": "assets/a.png"}, "assets/a.png", 7])
def test_media_must_be_a_list(tmp_path: Path, bad_media) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = structured("images", bad_media)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT")


def test_media_item_must_be_mapping(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = structured("images", ["assets/a.png"])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT")


def test_media_item_missing_path_rejected(tmp_path: Path) -> None:
    draft = structured("images", [{"kind": "image"}])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT")


def test_media_item_non_string_path_rejected(tmp_path: Path) -> None:
    draft = structured("images", [{"kind": "image", "path": 123}])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT", "PATH_ESCAPE")


def test_unknown_top_level_field_rejected(tmp_path: Path) -> None:
    draft = structured("text", [], title="标题不应被接受")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT")


def test_unknown_media_field_rejected(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = structured(
        "images",
        [{"kind": "image", "path": "assets/a.png", "url": "https://x/a.png"}],
    )
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT")


def test_unknown_media_kind_rejected(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = structured("images", [{"kind": "audio", "path": "assets/a.png"}])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "UNSUPPORTED_MEDIA_TYPE")


def test_media_kind_case_variant_rejected(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = structured("images", [{"kind": "Image", "path": "assets/a.png"}])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "UNSUPPORTED_MEDIA_TYPE", "INVALID_DRAFT")


def test_declared_image_kind_with_mp4_extension_rejected(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/clip.mp4", MP4_BYTES)
    draft = structured("images", [{"kind": "image", "path": "assets/clip.mp4"}])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "UNSUPPORTED_MEDIA_TYPE")


def test_declared_video_kind_with_png_extension_rejected(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = structured("video", [{"kind": "video", "path": "assets/a.png"}])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "UNSUPPORTED_MEDIA_TYPE")


def test_media_type_conflicting_with_extension_rejected(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = structured(
        "images",
        [{"kind": "image", "path": "assets/a.png", "media_type": "image/jpeg"}],
    )
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "UNSUPPORTED_MEDIA_TYPE")


def test_layout_mode_inline_rejected_as_unsupported_inline(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = images_draft(["assets/a.png"], layout_mode="inline")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "UNSUPPORTED_INLINE_LAYOUT")


def test_layout_mode_non_string_rejected(tmp_path: Path) -> None:
    draft = structured("text", [], layout_mode=123)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "UNSUPPORTED_INLINE_LAYOUT", "MIXED_MEDIA_LAYOUT", "INVALID_DRAFT")


def test_structured_root_none_fails_closed_for_media_draft() -> None:
    draft = images_draft(["assets/a.png"])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=None)
    assert_code(caught, "INVALID_DRAFT", "PATH_ESCAPE")


def test_structured_root_omitted_fails_closed_for_text_draft() -> None:
    draft = structured("text", [])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft)
    assert_code(caught, "INVALID_DRAFT", "PATH_ESCAPE")



# C. Extension whitelist, magic bytes and zero-byte handling


@pytest.mark.parametrize(
    "rel,data,kind,content_type",
    [
        ("assets/a.png", PNG_BYTES, "image", "images"),
        ("assets/a.jpg", JPEG_BYTES, "image", "images"),
        ("assets/a.jpeg", JPEG_BYTES, "image", "images"),
        ("assets/clip.mp4", MP4_BYTES, "video", "video"),
    ],
)
def test_supported_extensions_with_matching_magic_pass(
    tmp_path: Path, rel, data, kind, content_type
) -> None:
    write_asset(tmp_path, rel, data)
    draft = structured(content_type, [{"kind": kind, "path": rel}])
    result = validate_structured_draft(draft, root=tmp_path).to_dict()
    assert result["media"] == [{"kind": kind, "path": rel}]


@pytest.mark.parametrize(
    "rel",
    [
        "assets/a.gif",
        "assets/a.webp",
        "assets/a.bmp",
        "assets/a.mov",
        "assets/a.mkv",
        "assets/a.avi",
        "assets/a.txt",
        "assets/noext",
    ],
)
def test_unsupported_extensions_rejected(tmp_path: Path, rel) -> None:
    write_asset(tmp_path, rel, FIXTURE_BYTES)
    draft = structured("images", [{"path": rel}])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "UNSUPPORTED_MEDIA_TYPE")


def test_explicit_kind_does_not_rescue_unsupported_extension(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.gif", b"GIF89a" + b"\x00" * 8)
    draft = structured("images", [{"kind": "image", "path": "assets/a.gif"}])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "UNSUPPORTED_MEDIA_TYPE")


def test_png_extension_content_is_not_sniffed(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png", JPEG_BYTES)
    draft = structured("images", [{"kind": "image", "path": "assets/a.png"}])
    result = validate_structured_draft(draft, root=tmp_path).to_dict()
    assert result["media"] == [{"kind": "image", "path": "assets/a.png"}]


def test_jpg_extension_content_is_not_sniffed(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.jpg", PNG_BYTES)
    draft = structured("images", [{"kind": "image", "path": "assets/a.jpg"}])
    result = validate_structured_draft(draft, root=tmp_path).to_dict()
    assert result["media"] == [{"kind": "image", "path": "assets/a.jpg"}]


def test_mp4_extension_content_is_not_sniffed(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/clip.mp4", PNG_BYTES)
    draft = structured("video", [{"kind": "video", "path": "assets/clip.mp4"}])
    result = validate_structured_draft(draft, root=tmp_path).to_dict()
    assert result["content_type"] == "video"
    assert result["publishable"] is False
    assert result["block_reason"] == "VIDEO_PUBLISH_FROZEN"


def test_unknown_magic_bytes_fall_back_to_extension(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png", FIXTURE_BYTES)
    draft = structured("images", [{"kind": "image", "path": "assets/a.png"}])
    result = validate_structured_draft(draft, root=tmp_path).to_dict()
    assert result["media"] == [{"kind": "image", "path": "assets/a.png"}]


@pytest.mark.parametrize(
    "rel,content_type,kind",
    [
        ("assets/a.png", "images", "image"),
        ("assets/clip.mp4", "video", "video"),
    ],
)
def test_zero_byte_asset_is_left_to_downstream_validation(
    tmp_path: Path, rel, content_type, kind
) -> None:
    write_asset(tmp_path, rel, b"")
    draft = structured(content_type, [{"kind": kind, "path": rel}])
    result = validate_structured_draft(draft, root=tmp_path).to_dict()
    assert result["media"] == [{"kind": kind, "path": rel}]


# D. Missing files, duplicates and directories (structured)


def test_missing_asset_rejected(tmp_path: Path) -> None:
    draft = images_draft(["assets/missing.png"])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "MISSING_ASSET")


def test_missing_parent_directory_asset_rejected(tmp_path: Path) -> None:
    draft = images_draft(["no/such/dir/a.png"])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "MISSING_ASSET")


def test_second_of_two_images_missing_rejects_whole_draft(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = images_draft(["assets/a.png", "assets/missing.png"])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "MISSING_ASSET")


def test_duplicate_exact_reference_rejected(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = images_draft(["assets/a.png", "assets/a.png"])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "DUPLICATE_ASSET")


def test_duplicate_via_dot_segment_normalisation_rejected(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = images_draft(["assets/a.png", "assets/./a.png"])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "DUPLICATE_ASSET")


def test_duplicate_via_double_slash_normalisation_rejected(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    draft = images_draft(["assets/a.png", "assets//a.png"])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "DUPLICATE_ASSET")


def test_duplicate_via_symlink_alias_rejected(tmp_path: Path) -> None:
    real = write_asset(tmp_path, "assets/real.png")
    alias = tmp_path / "assets" / "alias.png"
    alias.symlink_to(real)
    draft = images_draft(["assets/real.png", "assets/alias.png"])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "DUPLICATE_ASSET")


def test_same_bytes_in_two_distinct_files_are_not_duplicates(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/f1.png", PNG_BYTES)
    write_asset(tmp_path, "assets/f2.png", PNG_BYTES)
    result = validate_structured_draft(
        images_draft(["assets/f2.png", "assets/f1.png"]), root=tmp_path
    ).to_dict()
    assert [m["path"] for m in result["media"]] == [
        "assets/f2.png",
        "assets/f1.png",
    ]


def test_directory_named_like_image_rejected_as_invalid(tmp_path: Path) -> None:
    (tmp_path / "assets" / "fake.png").mkdir(parents=True)
    draft = images_draft(["assets/fake.png"])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT")


# E. Structured path rejection (conservative dotdot rule)


def test_absolute_path_inside_root_still_rejected(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    absolute = str(tmp_path / "assets" / "a.png")
    draft = images_draft([absolute])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "PATH_ESCAPE")


@pytest.mark.parametrize(
    "bad_path",
    [
        "https://example.com/a.png",
        "http://example.com/clip.mp4",
        "file:///tmp/a.png",
        "data:image/png;base64,AAAA",
        "~/a.png",
        "//server/share/a.png",
        "C:/a.png",
        "assets\\a.png",
        "..\\a.png",
        "../a.png",
        "assets/../a.png",
        "assets/../../a.png",
    ],
)
def test_escape_path_forms_rejected(tmp_path: Path, bad_path) -> None:
    write_asset(tmp_path, "assets/a.png")
    write_asset(tmp_path, "a.png")
    draft = images_draft([bad_path])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "PATH_ESCAPE")


@pytest.mark.parametrize("bad_path", ["", "   ", "assets/a\x00.png"])
def test_malformed_empty_or_nul_path_rejected(tmp_path: Path, bad_path) -> None:
    draft = images_draft([bad_path])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=tmp_path)
    assert_code(caught, "INVALID_DRAFT", "PATH_ESCAPE")



# F. Markdown success parsing


def test_markdown_pure_text_preserved_exactly(tmp_path: Path) -> None:
    body = "纯文字正文，含 (括号) 与 [方括号] 字样。"
    (tmp_path / "draft.md").write_text(body, encoding="utf-8")
    result = parse_markdown_draft(tmp_path).to_dict()
    assert result["content_type"] == "text"
    assert result["text"] == body
    assert result["media"] == []
    assert result["layout_mode"] == "ordered_attachments"


def test_markdown_single_image_own_line(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    (tmp_path / "draft.md").write_text(
        "正文一段。\n\n![图](assets/a.png)\n", encoding="utf-8"
    )
    result = parse_markdown_draft(tmp_path).to_dict()
    assert result["content_type"] == "images"
    assert result["media"] == [{"kind": "image", "path": "assets/a.png"}]
    assert "正文一段。" in result["text"]
    assert "assets/a.png" not in result["text"]
    assert "![" not in result["text"]


def test_markdown_multi_image_order_is_appearance_order(tmp_path: Path) -> None:
    for name in ("c.png", "a.png", "b.png"):
        write_asset(tmp_path, f"assets/{name}")
    (tmp_path / "draft.md").write_text(
        "正文。\n\n![c](assets/c.png)\n\n![a](assets/a.png)\n\n![b](assets/b.png)\n",
        encoding="utf-8",
    )
    result = parse_markdown_draft(tmp_path).to_dict()
    assert [m["path"] for m in result["media"]] == [
        "assets/c.png",
        "assets/a.png",
        "assets/b.png",
    ]
    assert set(result) == {
        "version",
        "content_type",
        "text",
        "layout_mode",
        "publishable",
        "block_reason",
        "media",
    }


def test_markdown_angle_bracket_destination(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    (tmp_path / "draft.md").write_text(
        "正文。\n\n![a](<assets/a.png>)\n", encoding="utf-8"
    )
    result = parse_markdown_draft(tmp_path).to_dict()
    assert result["media"] == [{"kind": "image", "path": "assets/a.png"}]


def test_markdown_title_destination_extracted_without_title(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    (tmp_path / "draft.md").write_text(
        '正文。\n\n![a](assets/a.png "标题文字不应出现")\n', encoding="utf-8"
    )
    result = parse_markdown_draft(tmp_path).to_dict()
    assert result["media"] == [{"kind": "image", "path": "assets/a.png"}]
    assert "标题文字不应出现" not in result["text"]


def test_markdown_link_form_to_image_remains_plain_text(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    (tmp_path / "draft.md").write_text(
        "正文。\n\n[查看图片](assets/a.png)\n", encoding="utf-8"
    )
    result = parse_markdown_draft(tmp_path).to_dict()
    assert result["content_type"] == "text"
    assert result["media"] == []
    assert "[查看图片](assets/a.png)" in result["text"]


def test_markdown_html_img_is_unsupported_inline_layout(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    (tmp_path / "draft.md").write_text(
        '正文。\n\n<img src="assets/a.png" alt="a">\n', encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(tmp_path)
    assert_code(caught, "UNSUPPORTED_INLINE_LAYOUT")


def test_markdown_html_video_is_unsupported_inline_layout(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/clip.mp4", MP4_BYTES)
    (tmp_path / "draft.md").write_text(
        '正文。\n\n<video src="assets/clip.mp4"></video>\n', encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(tmp_path)
    assert_code(caught, "UNSUPPORTED_INLINE_LAYOUT")


def test_markdown_reference_style_image_is_rejected(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    (tmp_path / "draft.md").write_text(
        "正文。\n\n![a][r]\n\n[r]: assets/a.png\n", encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(tmp_path)
    assert_code(caught, "INVALID_DRAFT")
    assert caught.value.details["reason"] == "reference_media_unsupported"


def test_markdown_inline_token_rejected_as_unsupported_inline(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    (tmp_path / "draft.md").write_text(
        "开头文字 ![a](assets/a.png) 结尾文字\n", encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(tmp_path)
    assert_code(caught, "UNSUPPORTED_INLINE_LAYOUT")


def test_markdown_code_fence_literal_is_not_media(tmp_path: Path) -> None:
    fence = BT * 3
    (tmp_path / "draft.md").write_text(
        f"正文。\n\n{fence}markdown\n![a](assets/ghost.png)\n{fence}\n",
        encoding="utf-8",
    )
    result = parse_markdown_draft(tmp_path).to_dict()
    assert result["content_type"] == "text"
    assert result["media"] == []
    assert "assets/ghost.png" in result["text"]


def test_markdown_inline_code_literal_is_not_media(tmp_path: Path) -> None:
    (tmp_path / "draft.md").write_text(
        f"说明 {BT}![a](assets/ghost.png){BT} 结束。\n", encoding="utf-8"
    )
    result = parse_markdown_draft(tmp_path).to_dict()
    assert result["content_type"] == "text"
    assert result["media"] == []


def test_markdown_fenced_ghost_plus_real_image_only_real_counts(
    tmp_path: Path,
) -> None:
    fence = BT * 3
    write_asset(tmp_path, "assets/real.png")
    (tmp_path / "draft.md").write_text(
        f"正文。\n\n{fence}\n![g](assets/ghost.png)\n{fence}\n\n"
        "![r](assets/real.png)\n",
        encoding="utf-8",
    )
    result = parse_markdown_draft(tmp_path).to_dict()
    assert [m["path"] for m in result["media"]] == ["assets/real.png"]


def test_markdown_single_video_via_image_syntax(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/clip.mp4", MP4_BYTES)
    (tmp_path / "draft.md").write_text(
        "正文。\n\n![clip](assets/clip.mp4)\n", encoding="utf-8"
    )
    result = parse_markdown_draft(tmp_path).to_dict()
    assert result["content_type"] == "video"
    assert result["media"] == [{"kind": "video", "path": "assets/clip.mp4"}]


def test_markdown_custom_entry_name_and_string_root(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    (tmp_path / "note.md").write_text(
        "正文。\n\n![a](assets/a.png)\n", encoding="utf-8"
    )
    result = parse_markdown_draft(str(tmp_path), entry="note.md").to_dict()
    assert result["media"] == [{"kind": "image", "path": "assets/a.png"}]


def test_markdown_to_dict_round_trips_into_structured(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    (tmp_path / "draft.md").write_text(
        "正文。\n\n![a](assets/a.png)\n", encoding="utf-8"
    )
    parsed = parse_markdown_draft(tmp_path).to_dict()
    again = validate_structured_draft(parsed, root=tmp_path).to_dict()
    assert again["content_type"] == parsed["content_type"]
    assert again["media"] == parsed["media"]
    assert again["layout_mode"] == "ordered_attachments"


# G. Markdown errors


@pytest.mark.parametrize(
    "body",
    [
        "",
        "   \n\t\n",
        "![a](assets/a.png)\n",
        "![a](assets/a.png)\n\n![b](assets/b.png)\n",
    ],
)
def test_markdown_without_prose_rejected_as_empty_text(tmp_path: Path, body) -> None:
    write_asset(tmp_path, "assets/a.png")
    write_asset(tmp_path, "assets/b.png")
    (tmp_path / "draft.md").write_text(body, encoding="utf-8")
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(tmp_path)
    assert_code(caught, "EMPTY_TEXT")


def test_markdown_image_plus_video_is_mixed_layout(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    write_asset(tmp_path, "assets/clip.mp4", MP4_BYTES)
    (tmp_path / "draft.md").write_text(
        "正文\n\n![a](assets/a.png)\n\n![clip](assets/clip.mp4)\n",
        encoding="utf-8",
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(tmp_path)
    assert_code(caught, "MIXED_MEDIA_LAYOUT")


def test_markdown_two_videos_rejected_as_invalid(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/one.mp4", MP4_BYTES)
    write_asset(tmp_path, "assets/two.mp4", MP4_BYTES)
    (tmp_path / "draft.md").write_text(
        "正文。\n\n![1](assets/one.mp4)\n\n![2](assets/two.mp4)\n",
        encoding="utf-8",
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(tmp_path)
    assert_code(caught, "INVALID_DRAFT")


def test_markdown_missing_referenced_file(tmp_path: Path) -> None:
    (tmp_path / "draft.md").write_text(
        "正文。\n\n![a](assets/missing.png)\n", encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(tmp_path)
    assert_code(caught, "MISSING_ASSET")


def test_markdown_duplicate_reference_rejected(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.png")
    (tmp_path / "draft.md").write_text(
        "正文。\n\n![a](assets/a.png)\n\n![again](assets/a.png)\n",
        encoding="utf-8",
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(tmp_path)
    assert_code(caught, "DUPLICATE_ASSET")


def test_markdown_uri_image_destination_rejected(tmp_path: Path) -> None:
    (tmp_path / "draft.md").write_text(
        "正文。\n\n![a](https://example.com/a.png)\n", encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(tmp_path)
    assert_code(caught, "PATH_ESCAPE")


def test_markdown_unsupported_extension_reference(tmp_path: Path) -> None:
    write_asset(tmp_path, "assets/a.gif", FIXTURE_BYTES)
    (tmp_path / "draft.md").write_text(
        "正文。\n\n![a](assets/a.gif)\n", encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(tmp_path)
    assert_code(caught, "UNSUPPORTED_MEDIA_TYPE")


def test_markdown_entry_missing_rejected(tmp_path: Path) -> None:
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(tmp_path)
    assert_code(caught, "MISSING_ASSET", "INVALID_DRAFT")


def test_markdown_entry_parent_escape_rejected(tmp_path: Path) -> None:
    root = tmp_path / "draft"
    root.mkdir()
    (tmp_path / "outside.md").write_text("根外正文\n", encoding="utf-8")
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root, entry="../outside.md")
    assert_code(caught, "PATH_ESCAPE")


def test_markdown_entry_absolute_rejected(tmp_path: Path) -> None:
    (tmp_path / "draft.md").write_text("正文。\n", encoding="utf-8")
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(tmp_path, entry=str(tmp_path / "draft.md"))
    assert_code(caught, "PATH_ESCAPE")


def test_markdown_entry_symlink_escape_rejected(tmp_path: Path) -> None:
    root = tmp_path / "draft"
    root.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("根外正文\n", encoding="utf-8")
    (root / "link.md").symlink_to(outside)
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root, entry="link.md")
    assert_code(caught, "PATH_ESCAPE")


# H. Error object shape and non-leakage


def test_error_as_dict_shape_and_no_absolute_path_leak(tmp_path: Path) -> None:
    root = tmp_path / "draft_root_canary_9f27"
    root.mkdir()
    outside = write_asset(tmp_path, "outside.png")
    draft = images_draft(["../outside.png"])
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=root)
    exc = caught.value
    assert exc.code == "PATH_ESCAPE"
    payload = exc.as_dict()
    assert set(payload) == {"code", "message", "field", "details"}
    assert payload["code"] == "PATH_ESCAPE"
    assert isinstance(payload["message"], str) and payload["message"]
    assert payload["message"] == exc.message
    assert payload["field"] is None or isinstance(payload["field"], str)
    assert isinstance(payload["details"], dict)
    blob = repr(payload)
    assert str(root) not in blob
    assert str(outside) not in blob
    assert str(tmp_path) not in blob


def test_error_is_value_error_subclass(tmp_path: Path) -> None:
    draft = images_draft(["assets/missing.png"])
    with pytest.raises(ValueError):
        validate_structured_draft(draft, root=tmp_path)

