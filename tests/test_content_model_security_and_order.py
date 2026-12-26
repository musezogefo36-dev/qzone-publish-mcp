"""Adversarial security and ordering tests for qzone_content_model.

Authored against work/content_model/DRAFT_CONTRACT.md. Expected error
codes are the contract codes (PATH_ESCAPE, MISSING_ASSET,
DUPLICATE_ASSET, EMPTY_TEXT, UNSUPPORTED_MEDIA_TYPE,
MIXED_MEDIA_LAYOUT, UNSUPPORTED_CONTENT_TYPE, INVALID_DRAFT) applied
to the real filesystem through the public API only. Nothing here
mocks the validator or path resolution: every case builds real
files, directories, symlinks and hardlinks under a per-test
temporary directory and calls parse_markdown_draft or
validate_structured_draft directly.

Locked decisions, recorded here because the contract leaves them
implicit and a lenient implementation must not silently pass:

- Containment is judged after full resolution (duplicate
  separators and symlinks), and stricter still, any reference
  carrying a parent segment is PATH_ESCAPE before resolution,
  even when it would resolve back inside the root as in
  assets/sub/../a.png. The implementation locks this strict
  reading of the contract table ('..` listed under PATH_ESCAPE);
  the inner-dotdot cases below pin it so a silent relaxation to
  resolve-then-check becomes a visible failure. Paths without
  parent segments are still normalized before display.
- Output media paths are the resolved paths relative to the
  resolved root, so an in-root symlink is reported by its target
  path and duplicate detection keys on the physical file. Two
  hardlinks to one inode therefore count as duplicates, while two
  distinct copies with identical bytes do not.
- Failure precedence for a path that is both escaping and
  nonexistent is PATH_ESCAPE (containment before existence), and
  for a directory used as a file is INVALID_DRAFT (per the
  contract table), ahead of extension checks.
- Error objects and successful results must never carry an
  absolute path, the temporary-root canary, body text, or the raw
  caller reference.
"""

from __future__ import annotations

import os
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

SENTINEL = "SEC_SENTINEL_9b41_DO_NOT_LEAK"
TEXT_CANARY = "TEXT_CANARY_5d2a_DO_NOT_LEAK"


def _write(path: Path, data: bytes = b"fixture-bytes") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _canary(tmp_path: Path) -> Path:
    canary = tmp_path / ("canary_" + SENTINEL)
    canary.mkdir(parents=True, exist_ok=True)
    return canary


def _root(tmp_path: Path) -> Path:
    root = _canary(tmp_path) / "root"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _draft(paths, *, text: str = "正文", kind: str = "image") -> dict:
    return {
        "version": 1,
        "content_type": "images",
        "text": text,
        "media": [{"kind": kind, "path": path} for path in paths],
    }


def _blob(exc: BaseException) -> str:
    parts = [repr(exc), str(exc)]
    as_dict = getattr(exc, "as_dict", None)
    if callable(as_dict):
        parts.append(repr(as_dict()))
    details = getattr(exc, "details", None)
    if details is not None:
        parts.append(repr(details))
    return " | ".join(parts)


def _assert_no_leak(blob: str, *paths: Path) -> None:
    assert SENTINEL not in blob
    assert TEXT_CANARY not in blob
    for path in paths:
        assert str(path) not in blob
        assert str(Path(path).resolve()) not in blob


def _assert_code(exc: ContentModelError, expected) -> None:
    if isinstance(expected, (set, frozenset, tuple)):
        assert exc.code in expected, exc.code
    else:
        assert exc.code == expected, exc.code


# ---------------------------------------------------------------------------
# Relative traversal, absolute paths and URI references.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ref",
    [
        "../outside.png",
        "sub/../../outside.png",
        "./../outside.png",
        "assets/../../outside.png",
        "../root/../outside.png",
        "a/b/c/../../../../outside.png",
    ],
)
def test_relative_parent_escapes_rejected(tmp_path: Path, ref: str) -> None:
    canary = _canary(tmp_path)
    root = _root(tmp_path)
    (root / "sub").mkdir(exist_ok=True)
    (root / "assets").mkdir(exist_ok=True)
    outside = _write(canary / "outside.png")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft([ref]), root=root)
    _assert_code(caught.value, "PATH_ESCAPE")
    assert str(ref) not in _blob(caught.value)
    _assert_no_leak(_blob(caught.value), root, outside, canary)


def test_absolute_path_inside_root_still_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    asset = _write(root / "assets" / "a.png")
    ref = str(asset)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft([ref]), root=root)
    _assert_code(caught.value, "PATH_ESCAPE")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_absolute_path_outside_root_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    outside = _write(_canary(tmp_path) / "outside.png")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft([str(outside)]), root=root)
    _assert_code(caught.value, "PATH_ESCAPE")
    _assert_no_leak(_blob(caught.value), root, outside)


@pytest.mark.parametrize(
    "ref",
    [
        "https://example.test/a.png",
        "http://example.test/a.png",
        "file:///etc/passwd",
        "//server/share/a.png",
        "data:image/png;base64,iVBORw0KGgo=",
    ],
)
def test_uri_scheme_and_unc_refs_rejected(tmp_path: Path, ref: str) -> None:
    root = _root(tmp_path)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft([ref]), root=root)
    _assert_code(caught.value, "PATH_ESCAPE")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_file_scheme_pointing_at_real_outside_file_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    outside = _write(_canary(tmp_path) / "outside.png")
    ref = "file://" + str(outside)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft([ref]), root=root)
    _assert_code(caught.value, "PATH_ESCAPE")
    _assert_no_leak(_blob(caught.value), root, outside)


def test_markdown_absolute_reference_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    asset = _write(root / "assets" / "a.png")
    (root / "draft.md").write_text(
        "正文\n\n![a](" + str(asset) + ")\n", encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root)
    _assert_code(caught.value, "PATH_ESCAPE")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_markdown_uri_reference_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "draft.md").write_text(
        "正文\n\n![a](https://example.test/a.png)\n", encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root)
    _assert_code(caught.value, "PATH_ESCAPE")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


@pytest.mark.parametrize(
    "ref",
    ["%2e%2e%2foutside.png", "..%2Foutside.png", "%2e%2e/outside.png"],
)
def test_markdown_percent_encoded_traversal_rejected(
    tmp_path: Path, ref: str
) -> None:
    canary = _canary(tmp_path)
    root = _root(tmp_path)
    outside = _write(canary / "outside.png")
    (root / "draft.md").write_text(
        "正文\n\n![x](" + ref + ")\n", encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root)
    _assert_code(caught.value, "PATH_ESCAPE")
    _assert_no_leak(_blob(caught.value), root, outside, canary)


def test_structured_percent_encoded_traversal_not_accepted(tmp_path: Path) -> None:
    root = _root(tmp_path)
    outside = _write(_canary(tmp_path) / "outside.png")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft(["%2e%2e%2foutside.png"]), root=root)
    _assert_code(caught.value, {"PATH_ESCAPE", "MISSING_ASSET"})
    _assert_no_leak(_blob(caught.value), root, outside)


@pytest.mark.parametrize("ref", ["~/outside.png", "$HOME/outside.png"])
def test_tilde_and_env_var_refs_never_succeed(tmp_path: Path, ref: str) -> None:
    root = _root(tmp_path)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft([ref]), root=root)
    _assert_code(
        caught.value, {"PATH_ESCAPE", "MISSING_ASSET", "INVALID_DRAFT"}
    )
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_backslash_traversal_never_succeeds(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _write(_canary(tmp_path) / "outside.png")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft(["..\\outside.png"]), root=root)
    _assert_code(
        caught.value, {"PATH_ESCAPE", "MISSING_ASSET", "INVALID_DRAFT"}
    )
    _assert_no_leak(_blob(caught.value), root, tmp_path)


# ---------------------------------------------------------------------------
# Symlink escapes and in-root symlinks.
# ---------------------------------------------------------------------------


def test_asset_symlink_to_outside_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    outside = _write(_canary(tmp_path) / "outside.png")
    link = root / "assets" / "escape.png"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft(["assets/escape.png"]), root=root)
    _assert_code(caught.value, "PATH_ESCAPE")
    _assert_no_leak(_blob(caught.value), root, outside)


def test_intermediate_dir_symlink_to_outside_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    outside_dir = _canary(tmp_path) / "outside_dir"
    evil = _write(outside_dir / "evil.png")
    (root / "linkdir").symlink_to(outside_dir, target_is_directory=True)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft(["linkdir/evil.png"]), root=root)
    _assert_code(caught.value, "PATH_ESCAPE")
    _assert_no_leak(_blob(caught.value), root, evil, outside_dir)


def test_symlink_chain_to_outside_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    outside = _write(_canary(tmp_path) / "outside.png")
    assets = root / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    (assets / "chain2.png").symlink_to(outside)
    (assets / "chain1.png").symlink_to(assets / "chain2.png")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft(["assets/chain1.png"]), root=root)
    _assert_code(caught.value, "PATH_ESCAPE")
    _assert_no_leak(_blob(caught.value), root, outside)


def test_broken_symlink_pointing_outside_is_escape_not_missing(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    assets = root / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    (assets / "dangling.png").symlink_to(_canary(tmp_path) / "nope.png")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft(["assets/dangling.png"]), root=root)
    _assert_code(caught.value, "PATH_ESCAPE")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_broken_symlink_pointing_inside_is_missing(tmp_path: Path) -> None:
    root = _root(tmp_path)
    assets = root / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    (assets / "dangling.png").symlink_to(assets / "nope.png")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft(["assets/dangling.png"]), root=root)
    _assert_code(caught.value, "MISSING_ASSET")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_symlink_to_inside_file_accepted_and_reported_by_target(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    real = _write(root / "assets" / "real.png")
    (root / "assets" / "alias.png").symlink_to(real)
    result = validate_structured_draft(
        _draft(["assets/alias.png"]), root=root
    ).to_dict()
    assert result["media"][0]["kind"] == "image"
    assert result["media"][0]["path"] == "assets/real.png"
    assert (root / result["media"][0]["path"]).resolve() == real.resolve()
    _assert_no_leak(repr(result), root, tmp_path)


def test_dir_symlink_to_inside_accepted(tmp_path: Path) -> None:
    root = _root(tmp_path)
    real = _write(root / "assets" / "a.png")
    (root / "linkdir").symlink_to(root / "assets", target_is_directory=True)
    result = validate_structured_draft(
        _draft(["linkdir/a.png"]), root=root
    ).to_dict()
    assert result["media"][0]["path"] == "assets/a.png"
    assert (root / result["media"][0]["path"]).resolve() == real.resolve()


def test_symlink_loop_rejected_cleanly_without_hang(tmp_path: Path) -> None:
    root = _root(tmp_path)
    assets = root / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    (assets / "a.png").symlink_to(assets / "b.png")
    (assets / "b.png").symlink_to(assets / "a.png")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft(["assets/a.png"]), root=root)
    _assert_code(
        caught.value, {"INVALID_DRAFT", "PATH_ESCAPE", "MISSING_ASSET"}
    )
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_markdown_symlink_escape_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    outside = _write(_canary(tmp_path) / "outside.png")
    assets = root / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    (assets / "escape.png").symlink_to(outside)
    (root / "draft.md").write_text(
        "正文\n\n![x](assets/escape.png)\n", encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root)
    _assert_code(caught.value, "PATH_ESCAPE")
    _assert_no_leak(_blob(caught.value), root, outside)


# ---------------------------------------------------------------------------
# The root itself may be a symlink or a string; references still
# resolve against the real root.
# ---------------------------------------------------------------------------


def test_root_symlink_accepted_for_in_root_assets(tmp_path: Path) -> None:
    canary = _canary(tmp_path)
    real_root = canary / "real_root"
    _write(real_root / "assets" / "a.png")
    link_root = canary / "link_root"
    link_root.symlink_to(real_root, target_is_directory=True)
    result = validate_structured_draft(
        _draft(["assets/a.png"]), root=link_root
    ).to_dict()
    assert result["media"][0]["path"] == "assets/a.png"
    _assert_no_leak(repr(result), link_root, real_root, canary)


def test_root_symlink_escape_still_rejected(tmp_path: Path) -> None:
    canary = _canary(tmp_path)
    real_root = canary / "real_root"
    real_root.mkdir(parents=True, exist_ok=True)
    outside = _write(canary / "outside.png")
    link_root = canary / "link_root"
    link_root.symlink_to(real_root, target_is_directory=True)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft(["../outside.png"]), root=link_root)
    _assert_code(caught.value, "PATH_ESCAPE")
    _assert_no_leak(_blob(caught.value), link_root, real_root, outside)


def test_root_as_string_accepted(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    result = validate_structured_draft(
        _draft(["assets/a.png"]), root=str(root)
    ).to_dict()
    assert result["media"][0]["path"] == "assets/a.png"
    _assert_no_leak(repr(result), root, tmp_path)


# ---------------------------------------------------------------------------
# Path normalization: spellings that resolve inside are accepted
# and reported normalized.
# ---------------------------------------------------------------------------


def test_dot_and_double_slash_normalized_in_output(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    result = validate_structured_draft(
        _draft(["./assets//a.png"]), root=root
    ).to_dict()
    assert [item["path"] for item in result["media"]] == ["assets/a.png"]


def test_leading_parent_segment_rejected_even_when_file_exists(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft(["assets/../assets/a.png"]), root=root)
    _assert_code(caught.value, "PATH_ESCAPE")


def test_inner_dotdot_staying_inside_rejected_strictly(
    tmp_path: Path,
) -> None:
    # Strict lock: any parent segment is PATH_ESCAPE even though the
    # fully resolved path would stay inside the root.
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    (root / "assets" / "sub").mkdir(parents=True, exist_ok=True)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft(["assets/sub/../a.png"]), root=root)
    _assert_code(caught.value, "PATH_ESCAPE")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_normalization_preserves_declaration_order(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    _write(root / "assets" / "b.png")
    result = validate_structured_draft(
        _draft(["./assets//b.png", "assets/./a.png"]), root=root
    ).to_dict()
    assert [item["path"] for item in result["media"]] == [
        "assets/b.png",
        "assets/a.png",
    ]


def test_inner_dotdot_order_case_rejected_strictly(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    (root / "assets" / "sub").mkdir(parents=True, exist_ok=True)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(
            _draft(["assets/sub/../a.png"]), root=root
        )
    _assert_code(caught.value, "PATH_ESCAPE")


def test_markdown_reference_normalized_in_output(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    (root / "draft.md").write_text(
        "正文\n\n![a](./assets//a.png)\n", encoding="utf-8"
    )
    result = parse_markdown_draft(root).to_dict()
    assert [item["path"] for item in result["media"]] == ["assets/a.png"]


# ---------------------------------------------------------------------------
# Appearance order must be preserved verbatim. File names, sizes
# and mtimes are deliberately scrambled against declaration order.
# ---------------------------------------------------------------------------


def test_structured_order_is_declaration_order_not_name_size_or_mtime(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    assets = root / "assets"
    a = _write(assets / "a.png", b"a" * 300)
    b = _write(assets / "b.png", b"b" * 10)
    c = _write(assets / "c.png", b"c" * 100)
    os.utime(c, (2_000_000_000, 2_000_000_000))
    os.utime(a, (1_500_000_000, 1_500_000_000))
    os.utime(b, (1_000_000_000, 1_000_000_000))
    first = validate_structured_draft(
        _draft(["assets/c.png", "assets/a.png", "assets/b.png"]), root=root
    ).to_dict()
    second = validate_structured_draft(
        _draft(["assets/b.png", "assets/a.png", "assets/c.png"]), root=root
    ).to_dict()
    assert [item["path"] for item in first["media"]] == [
        "assets/c.png",
        "assets/a.png",
        "assets/b.png",
    ]
    assert [item["path"] for item in second["media"]] == [
        "assets/b.png",
        "assets/a.png",
        "assets/c.png",
    ]


def test_markdown_order_is_first_appearance_order(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    _write(root / "assets" / "b.png")
    _write(root / "assets" / "c.png")
    (root / "draft.md").write_text(
        "正文第一行\n\n![altc](assets/c.png)\n\n![alta](assets/a.png)\n\n![altb](assets/b.png)\n",
        encoding="utf-8",
    )
    result = parse_markdown_draft(root).to_dict()
    assert [item["path"] for item in result["media"]] == [
        "assets/c.png",
        "assets/a.png",
        "assets/b.png",
    ]
    assert "正文第一行" in result["text"]
    assert "![" not in result["text"]
    assert "altc" not in result["text"]
    assert "c.png" not in result["text"]


def test_same_content_distinct_files_not_duplicate_and_order_kept(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "f1.png", b"identical-bytes")
    _write(root / "assets" / "f2.png", b"identical-bytes")
    result = validate_structured_draft(
        _draft(["assets/f2.png", "assets/f1.png"]), root=root
    ).to_dict()
    assert [item["path"] for item in result["media"]] == [
        "assets/f2.png",
        "assets/f1.png",
    ]


# ---------------------------------------------------------------------------
# Duplicate references to one physical file, under any spelling.
# ---------------------------------------------------------------------------


def _expect_duplicate(tmp_path: Path, draft: dict) -> ContentModelError:
    root = _root(tmp_path)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=root)
    _assert_code(caught.value, "DUPLICATE_ASSET")
    _assert_no_leak(_blob(caught.value), root, tmp_path)
    return caught.value


def test_exact_duplicate_reference_rejected(tmp_path: Path) -> None:
    _write(_root(tmp_path) / "assets" / "a.png")
    _expect_duplicate(
        tmp_path, _draft(["assets/a.png", "assets/a.png"])
    )


def test_duplicate_via_dot_variant_rejected(tmp_path: Path) -> None:
    _write(_root(tmp_path) / "assets" / "a.png")
    _expect_duplicate(
        tmp_path, _draft(["assets/a.png", "assets/./a.png"])
    )


def test_duplicate_via_double_slash_rejected(tmp_path: Path) -> None:
    _write(_root(tmp_path) / "assets" / "a.png")
    _expect_duplicate(
        tmp_path, _draft(["assets/a.png", "assets//a.png"])
    )


def test_duplicate_via_inner_dotdot_rejected_strictly(tmp_path: Path) -> None:
    # The parent-segment ban fires before duplicate detection, so
    # the second reference is PATH_ESCAPE, never DUPLICATE_ASSET.
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    (root / "assets" / "sub").mkdir(parents=True, exist_ok=True)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(
            _draft(["assets/a.png", "assets/sub/../a.png"]), root=root
        )
    _assert_code(caught.value, "PATH_ESCAPE")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_duplicate_via_symlink_alias_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    real = _write(root / "assets" / "real.png")
    (root / "assets" / "alias.png").symlink_to(real)
    _expect_duplicate(
        tmp_path, _draft(["assets/real.png", "assets/alias.png"])
    )


def test_duplicate_via_dir_symlink_alias_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    (root / "linkdir").symlink_to(root / "assets", target_is_directory=True)
    _expect_duplicate(
        tmp_path, _draft(["assets/a.png", "linkdir/a.png"])
    )


def test_duplicate_via_hardlink_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    real = _write(root / "assets" / "real.png")
    os.link(real, root / "assets" / "hard.png")
    _expect_duplicate(
        tmp_path, _draft(["assets/real.png", "assets/hard.png"])
    )


def test_markdown_duplicate_reference_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    (root / "draft.md").write_text(
        "正文\n\n![a](assets/a.png)\n\n![again](assets/a.png)\n",
        encoding="utf-8",
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root)
    _assert_code(caught.value, "DUPLICATE_ASSET")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


# ---------------------------------------------------------------------------
# Missing files and directories masquerading as files.
# ---------------------------------------------------------------------------


def test_missing_asset_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(
            _draft(["assets/missing.png"]), root=root
        )
    _assert_code(caught.value, "MISSING_ASSET")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_missing_asset_in_missing_subdir_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft(["nope/deep.png"]), root=root)
    _assert_code(caught.value, "MISSING_ASSET")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_markdown_missing_reference_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "draft.md").write_text(
        "正文\n\n![x](assets/missing.png)\n", encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root)
    _assert_code(caught.value, "MISSING_ASSET")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_directory_as_asset_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "assets").mkdir(parents=True, exist_ok=True)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft(["assets"]), root=root)
    _assert_code(caught.value, "INVALID_DRAFT")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_directory_named_like_image_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "assets" / "dir.png").mkdir(parents=True, exist_ok=True)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft(["assets/dir.png"]), root=root)
    _assert_code(caught.value, "INVALID_DRAFT")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_root_itself_as_asset_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft(["."]), root=root)
    _assert_code(caught.value, "INVALID_DRAFT")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_markdown_entry_is_directory_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "assets").mkdir(parents=True, exist_ok=True)
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root, entry="assets")
    _assert_code(caught.value, "INVALID_DRAFT")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_markdown_entry_missing_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root, entry="nope.md")
    _assert_code(caught.value, {"INVALID_DRAFT", "MISSING_ASSET"})
    _assert_no_leak(_blob(caught.value), root, tmp_path)


# ---------------------------------------------------------------------------
# Empty and whitespace-only bodies, structured and Markdown.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["", "   ", "\n\t\r ", "　　"])
def test_structured_blank_text_rejected_even_with_media(
    tmp_path: Path, text: str
) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft(["assets/a.png"], text=text), root=root)
    _assert_code(caught.value, "EMPTY_TEXT")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_structured_text_only_blank_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    draft = {
        "version": 1,
        "content_type": "text",
        "text": "  \n\t ",
        "media": [],
    }
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=root)
    _assert_code(caught.value, "EMPTY_TEXT")


@pytest.mark.parametrize("content", ["", "  \n\t\n"])
def test_markdown_empty_or_whitespace_only_rejected(
    tmp_path: Path, content: str
) -> None:
    root = _root(tmp_path)
    (root / "draft.md").write_text(content, encoding="utf-8")
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root)
    _assert_code(caught.value, "EMPTY_TEXT")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_markdown_only_image_lines_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    (root / "draft.md").write_text(
        "![a](assets/a.png)\n", encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root)
    _assert_code(caught.value, "EMPTY_TEXT")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_markdown_image_lines_with_whitespace_prose_rejected(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    (root / "draft.md").write_text(
        "  \n![a](assets/a.png)\n \n", encoding="utf-8"
    )
    with pytest.raises(ContentModelError) as caught:
        parse_markdown_draft(root)
    _assert_code(caught.value, "EMPTY_TEXT")


# ---------------------------------------------------------------------------
# Malformed references fail cleanly through the stable error type.
# ---------------------------------------------------------------------------


def test_nul_byte_in_path_rejected_cleanly(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(
            _draft(["assets/a.png\x00.png"]), root=root
        )
    _assert_code(caught.value, {"INVALID_DRAFT", "PATH_ESCAPE"})
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_empty_path_rejected_cleanly(tmp_path: Path) -> None:
    root = _root(tmp_path)
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(_draft([""]), root=root)
    _assert_code(caught.value, {"INVALID_DRAFT", "PATH_ESCAPE"})
    _assert_no_leak(_blob(caught.value), root, tmp_path)


def test_non_string_path_rejected_cleanly(tmp_path: Path) -> None:
    root = _root(tmp_path)
    draft = {
        "version": 1,
        "content_type": "images",
        "text": "正文",
        "media": [{"kind": "image", "path": 123}],
    }
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(draft, root=root)
    _assert_code(caught.value, "INVALID_DRAFT")
    _assert_no_leak(_blob(caught.value), root, tmp_path)


# ---------------------------------------------------------------------------
# Error details and successful output never leak absolute paths,
# the root canary, body text, or the raw caller reference.
# ---------------------------------------------------------------------------


def test_errors_across_failure_kinds_never_leak(tmp_path: Path) -> None:
    canary = _canary(tmp_path)
    root = _root(tmp_path)
    outside = _write(canary / "outside.png")
    _write(root / "assets" / "a.png")
    text = "正文" + TEXT_CANARY
    drafts = [
        _draft(["../outside.png"], text=text),
        _draft(["assets/missing.png"], text=text),
        _draft(["assets/a.png", "assets/a.png"], text=text),
        _draft(["assets"], text=text),
    ]
    for draft in drafts:
        with pytest.raises(ContentModelError) as caught:
            validate_structured_draft(draft, root=root)
        blob = _blob(caught.value)
        _assert_no_leak(blob, root, outside, canary, tmp_path)


def test_escape_error_does_not_echo_caller_path_segment(tmp_path: Path) -> None:
    canary = _canary(tmp_path)
    root = _root(tmp_path)
    _write(canary / "CANARY_SEGMENT.png")
    with pytest.raises(ContentModelError) as caught:
        validate_structured_draft(
            _draft(["../CANARY_SEGMENT.png"]), root=root
        )
    _assert_code(caught.value, "PATH_ESCAPE")
    assert "CANARY_SEGMENT" not in _blob(caught.value)
    _assert_no_leak(_blob(caught.value), root, canary)


def test_success_output_contains_no_absolute_paths(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    structured = validate_structured_draft(
        _draft(["assets/a.png"]), root=root
    ).to_dict()
    (root / "draft.md").write_text(
        "正文\n\n![a](assets/a.png)\n", encoding="utf-8"
    )
    markdown = parse_markdown_draft(root).to_dict()
    for result in (structured, markdown):
        blob = repr(result)
        _assert_no_leak(blob, root, tmp_path)
        for item in result["media"]:
            assert not item["path"].startswith("/")
            assert "://" not in item["path"]
            assert "\\" not in item["path"]


# ---------------------------------------------------------------------------
# Positive controls: legitimate drafts succeed with the exact
# contract shape, so rejection above is never vacuous.
# ---------------------------------------------------------------------------


def test_single_image_structured_success_shape(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "a.png")
    result = validate_structured_draft(
        _draft(["assets/a.png"]), root=root
    ).to_dict()
    assert result["version"] == 1
    assert result["content_type"] == "images"
    assert result["text"] == "正文"
    assert result["layout_mode"] == "ordered_attachments"
    assert result["media"][0]["kind"] == "image"
    assert result["media"][0]["path"] == "assets/a.png"


def test_text_only_markdown_success(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "draft.md").write_text("只有正文\n", encoding="utf-8")
    result = parse_markdown_draft(root).to_dict()
    assert result["content_type"] == "text"
    assert result["media"] == []
    assert "只有正文" in result["text"]


def test_single_video_markdown_success(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _write(root / "assets" / "clip.mp4")
    (root / "draft.md").write_text(
        "正文\n\n![clip](assets/clip.mp4)\n", encoding="utf-8"
    )
    result = parse_markdown_draft(root).to_dict()
    assert result["content_type"] == "video"
    assert result["media"][0]["kind"] == "video"
    assert result["media"][0]["path"] == "assets/clip.mp4"

