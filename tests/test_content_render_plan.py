from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from qzone_mcp.service import QZoneService


class RecordingRuntime:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def publish_text(self, text: str) -> dict[str, Any]:
        self.calls.append(("text", (text,)))
        return {"ok": True, "verified": {"tid": "tid-text", "content": text}}

    def publish_image(self, text: str, path: Path) -> dict[str, Any]:
        self.calls.append(("image", (text, path)))
        return {"ok": True, "verified": {"tid": "tid-image", "content": text}}


def _fixture(tmp_path: Path) -> Path:
    root = tmp_path / "content"
    assets = root / "assets"
    assets.mkdir(parents=True)
    (assets / "one.png").write_bytes(b"one")
    (assets / "two.png").write_bytes(b"two")
    (assets / "clip.mp4").write_bytes(b"video")
    (root / "article.md").write_text(
        "导语段落\n\n"
        "![第一张图片说明](assets/one.png)\n\n"
        "图间正文\n\n"
        "![视频说明](assets/clip.mp4)\n\n"
        "收尾段落\n",
        encoding="utf-8",
    )
    return root


def _blocks() -> list[dict[str, Any]]:
    return [
        {"type": "paragraph", "text": "导语段落"},
        {"type": "image", "path": "assets/one.png", "caption": "第一张图片说明"},
        {"type": "paragraph", "text": "图间正文"},
        {"type": "video", "path": "assets/clip.mp4", "caption": "视频说明"},
        {"type": "paragraph", "text": "收尾段落"},
    ]


def test_blocks_and_markdown_compile_to_the_same_render_plan(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    runtime = RecordingRuntime()
    service = QZoneService(runtime, content_root=root)

    blocks = service.publish_content(
        document={"source_format": "blocks", "blocks": _blocks()},
        options={"dry_run": True},
    )
    markdown = service.publish_content(
        document={"source_format": "markdown", "entry": "article.md"},
        options={"dry_run": True},
    )

    assert blocks["ok"] is True
    assert markdown["ok"] is True
    assert blocks["status"] == markdown["status"] == "dry_run"
    assert blocks["render_plan"] == markdown["render_plan"]
    assert blocks["render_plan"]["blocks"][1]["caption"] == "第一张图片说明"
    assert blocks["render_plan"]["blocks"][3]["caption"] == "视频说明"
    assert blocks["render_plan"]["media_order"] == [
        {"ordinal": 0, "block_index": 1, "kind": "image", "path": "assets/one.png"},
        {"ordinal": 1, "block_index": 3, "kind": "video", "path": "assets/clip.mp4"},
    ]
    assert blocks["runtime_calls"] == markdown["runtime_calls"] == 0
    assert runtime.calls == []


def test_dry_run_returns_blockers_but_never_calls_runtime(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    runtime = RecordingRuntime()
    service = QZoneService(runtime, content_root=root)

    out = service.publish_content(
        document={"source_format": "blocks", "blocks": _blocks()},
        options={"dry_run": True},
    )

    assert out["ok"] is True
    assert out["write_attempted"] is False
    assert out["runtime_calls"] == 0
    assert out["publishable"] is False
    reasons = {item["reason_code"] for item in out["blockers"]}
    assert {
        "IMAGE_CAPTION_UNVERIFIED",
        "VIDEO_PUBLISH_FROZEN",
        "VIDEO_CAPTION_UNVERIFIED",
        "MIXED_MEDIA_UNVERIFIED",
        "ORDERED_BLOCK_LAYOUT_UNVERIFIED",
    } <= reasons
    assert runtime.calls == []


def test_non_dry_run_capability_mismatch_is_atomic(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    runtime = RecordingRuntime()
    service = QZoneService(runtime, content_root=root)

    out = service.publish_content(document={"source_format": "blocks", "blocks": _blocks()})

    assert out["ok"] is False
    assert out["status"] == "blocked_before_write"
    assert out["error"]["code"] == "CAPABILITY_MISMATCH"
    assert out["error"]["details"]["runtime_calls"] == 0
    assert out["write_attempted"] is False
    assert out["runtime_calls"] == 0
    assert runtime.calls == []


def test_source_order_survives_swapped_media_inputs(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    service = QZoneService(RecordingRuntime(), content_root=root)
    blocks = [
        {"type": "image", "path": "assets/two.png", "caption": "第二张先出现"},
        {"type": "image", "path": "assets/one.png", "caption": "第一张后出现"},
    ]

    out = service.publish_content(
        document={"source_format": "blocks", "blocks": blocks},
        options={"dry_run": True},
    )

    assert [item["path"] for item in out["render_plan"]["media_order"]] == [
        "assets/two.png",
        "assets/one.png",
    ]
    assert "MULTI_IMAGE_UNVERIFIED" in {
        item["reason_code"] for item in out["blockers"]
    }


def test_single_paragraph_document_reaches_runtime_once(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    runtime = RecordingRuntime()
    service = QZoneService(runtime, content_root=root)

    out = service.publish_content(
        document={
            "source_format": "blocks",
            "blocks": [{"type": "paragraph", "text": "唯一正文"}],
        }
    )

    assert out["ok"] is True
    assert out["status"] == "published_and_verified"
    assert out["write_attempted"] is True
    assert out["runtime_calls"] == 1
    assert out["verification"]["properties"]["text_exact"] is True
    assert runtime.calls == [("text", ("唯一正文",))]


@pytest.mark.parametrize(
    "markdown,reason",
    [
        ("# 标题\n", "UNSUPPORTED_MARKDOWN_SEMANTICS"),
        ("**强调**\n", "RICH_TEXT_UNVERIFIED"),
        ("<img src=\"assets/one.png\">\n", "UNSUPPORTED_MARKDOWN_SEMANTICS"),
        ("[链接](https://example.invalid)\n", "EMBED_UNVERIFIED"),
    ],
)
def test_markdown_rich_or_embedded_semantics_are_rejected(
    tmp_path: Path, markdown: str, reason: str
) -> None:
    root = _fixture(tmp_path)
    (root / "bad.md").write_text(markdown, encoding="utf-8")
    runtime = RecordingRuntime()
    out = QZoneService(runtime, content_root=root).publish_content(
        document={"source_format": "markdown", "entry": "bad.md"},
        options={"dry_run": True},
    )

    assert out["ok"] is False
    assert out["error"]["code"] == "INPUT_INVALID"
    assert out["error"]["details"]["reason"] == reason
    assert out["error"]["details"]["runtime_calls"] == 0
    assert runtime.calls == []


def test_markdown_unclosed_fence_and_escaped_image(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    service = QZoneService(RecordingRuntime(), content_root=root)
    (root / "fence.md").write_text(
        "正文\n\n" + chr(96) * 3 + "\n未闭合\n",
        encoding="utf-8",
    )
    (root / "escaped.md").write_text(
        "正文\n\n\\![不是图片](assets/one.png)\n",
        encoding="utf-8",
    )

    bad = service.publish_content(
        document={"source_format": "markdown", "entry": "fence.md"},
        options={"dry_run": True},
    )
    assert bad["ok"] is False
    assert bad["error"]["details"]["reason"] == "UNCLOSED_FENCE"

    good = service.publish_content(
        document={"source_format": "markdown", "entry": "escaped.md"},
        options={"dry_run": True},
    )
    assert good["ok"] is True
    assert good["render_plan"]["blocks"] == [
        {"index": 0, "type": "paragraph", "text": "正文"},
        {"index": 1, "type": "paragraph", "text": "\\![不是图片](assets/one.png)"},
    ]


@pytest.mark.parametrize("caption", [None, "", "   ", 3])
def test_media_caption_must_be_explicit_non_empty_text(
    tmp_path: Path, caption: Any
) -> None:
    root = _fixture(tmp_path)
    block: dict[str, Any] = {"type": "image", "path": "assets/one.png"}
    if caption is not None:
        block["caption"] = caption
    out = QZoneService(RecordingRuntime(), content_root=root).publish_content(
        document={"source_format": "blocks", "blocks": [block]},
        options={"dry_run": True},
    )

    assert out["ok"] is False
    assert out["error"]["code"] == "INPUT_INVALID"
    assert out["error"]["details"]["block_index"] == 0
    assert out["error"]["details"]["field"].endswith(".caption")


def test_caller_cannot_supply_render_plan_or_publishable(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    runtime = RecordingRuntime()
    service = QZoneService(runtime, content_root=root)

    for forged in ("render_plan", "publishable", "block_reason"):
        document = {
            "source_format": "blocks",
            "blocks": [{"type": "paragraph", "text": "正文"}],
            forged: {},
        }
        out = service.publish_content(document=document, options={"dry_run": True})
        assert out["ok"] is False
        assert out["error"]["details"]["reason"] == "UNKNOWN_FIELDS"
        assert forged in out["error"]["details"]["fields"]
    assert runtime.calls == []


def test_rendered_plan_serializes_without_absolute_root(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    out = QZoneService(RecordingRuntime(), content_root=root).publish_content(
        document={"source_format": "markdown", "entry": "article.md"},
        options={"dry_run": True},
    )
    rendered = json.dumps(out, ensure_ascii=False)
    assert str(root) not in rendered
    assert out["render_plan"]["blocks"][1]["path"] == "assets/one.png"


def test_legacy_draft_unknown_field_is_rejected_before_runtime(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    runtime = RecordingRuntime()
    service = QZoneService(runtime, content_root=root)
    out = service.publish_content(
        draft={
            "version": 1,
            "content_type": "text",
            "text": "legacy",
            "totally_unknown": True,
        }
    )
    assert out["ok"] is False
    assert out["error"]["code"] == "INPUT_INVALID"
    assert out["error"]["details"]["runtime_calls"] == 0
    assert out["error"]["details"]["fields"] == ["totally_unknown"]
    assert runtime.calls == []


@pytest.mark.parametrize(
    "payload",
    [
        {"draft": {"version": 1, "content_type": "text", "text": "legacy"}},
        {
            "document": {
                "source_format": "blocks",
                "blocks": [{"type": "paragraph", "text": "正文"}],
            }
        },
        {"markdown_entry": "article.md"},
    ],
)
def test_top_level_dry_run_is_rejected_before_runtime(
    tmp_path: Path, payload: dict[str, Any]
) -> None:
    root = _fixture(tmp_path)
    runtime = RecordingRuntime()
    service = QZoneService(runtime, content_root=root)

    out = service.publish_content(dry_run=True, **payload)

    assert out["ok"] is False
    assert out["error"]["code"] == "INPUT_INVALID"
    assert out["error"]["details"]["reason"] == "UNKNOWN_FIELDS"
    assert out["error"]["details"]["field"] == "arguments"
    assert out["error"]["details"]["fields"] == ["dry_run"]
    assert out["write_attempted"] is False
    assert out["runtime_calls"] == 0
    assert runtime.calls == []


def test_legacy_draft_dry_run_uses_options_only(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    runtime = RecordingRuntime()
    service = QZoneService(runtime, content_root=root)
    draft = {"version": 1, "content_type": "text", "text": "legacy"}

    out = service.publish_content(draft=draft, options={"dry_run": True})
    assert out["ok"] is True
    assert out["status"] == "dry_run"
    assert out["write_attempted"] is False
    assert out["runtime_calls"] == 0
    assert runtime.calls == []

    published = service.publish_content(draft=draft)
    assert published["status"] == "published_and_verified"
    assert runtime.calls == [("text", ("legacy",))]


@pytest.mark.parametrize(
    "options,reason",
    [
        ({"dry_run": "yes"}, "INVALID_DRY_RUN"),
        ({"dry_run": True, "bogus": True}, "UNKNOWN_OPTIONS"),
    ],
)
def test_document_options_are_strictly_validated(
    tmp_path: Path, options: dict[str, Any], reason: str
) -> None:
    root = _fixture(tmp_path)
    runtime = RecordingRuntime()
    out = QZoneService(runtime, content_root=root).publish_content(
        document={
            "source_format": "blocks",
            "blocks": [{"type": "paragraph", "text": "正文"}],
        },
        options=options,
    )
    assert out["ok"] is False
    assert out["error"]["details"]["reason"] == reason
    assert out["runtime_calls"] == 0
    assert runtime.calls == []


def test_nested_unknown_fields_are_rejected_before_runtime(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    runtime = RecordingRuntime()
    service = QZoneService(runtime, content_root=root)
    base = {
        "source_format": "blocks",
        "blocks": [{"type": "paragraph", "text": "正文"}],
    }
    cases = [
        {"draft": {"version": 1, "document": base, "bogus": True}},
        {"draft": {
            "version": 1,
            "content_type": "text",
            "text": "正文",
            "media": [{"kind": "image", "path": "assets/one.png", "bogus": True}],
        }},
        {"document": {
            "source_format": "blocks",
            "blocks": [{"type": "paragraph", "text": "正文", "bogus": True}],
        }},
    ]
    for kwargs in cases:
        out = service.publish_content(options={"dry_run": True}, **kwargs)
        assert out["ok"] is False
        assert out["error"]["code"] == "INPUT_INVALID"
        assert out["runtime_calls"] == 0
    assert runtime.calls == []
