from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from qzone_mcp.content_adapter import ContentAdapter, ORDERED_LAYOUT, PublishPlan, ResolvedAttachment


ROOT = Path(__file__).resolve().parents[1]


def _draft(content_type: str, media: list[dict] | None = None, **extra) -> dict:
    return {
        "version": 1,
        "content_type": content_type,
        "text": "要发布的内容",
        "media": media or [],
        **extra,
    }


def _assert_strict_publish_schema(schema: dict) -> None:
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert "dry_run" not in schema["properties"]
    version_schema = schema["properties"]["version"]
    assert version_schema["type"] == "integer"
    assert version_schema["minimum"] == version_schema["maximum"] == 1

    defs = schema["$defs"]
    for name in (
        "BlocksDocument",
        "MarkdownDocument",
        "ParagraphBlock",
        "ImageBlock",
        "VideoBlock",
        "PublishOptions",
        "ContentDraft",
        "DraftMedia",
        "WrappedDocumentDraft",
        "SourceBlocksDraft",
        "SourceMarkdownDraft",
        "LegacyBlocksDraft",
    ):
        assert defs[name]["additionalProperties"] is False

    options = defs["PublishOptions"]["properties"]
    assert options["dry_run"]["type"] == "boolean"
    blocks = defs["BlocksDocument"]
    assert blocks["properties"]["source_format"]["const"] == "blocks"
    block_items = blocks["properties"]["blocks"]["items"]
    assert block_items["discriminator"]["propertyName"] == "type"
    assert set(block_items["discriminator"]["mapping"]) == {
        "paragraph",
        "image",
        "video",
    }
    assert defs["ImageBlock"]["required"] == ["type", "path", "caption"]
    assert defs["VideoBlock"]["required"] == ["type", "path", "caption"]
    assert defs["MarkdownDocument"]["required"] == ["source_format", "entry"]
    for document_name in ("BlocksDocument", "MarkdownDocument"):
        document_version = defs[document_name]["properties"]["version"]
        assert document_version["type"] == "integer"
        assert document_version["minimum"] == document_version["maximum"] == 1


def test_real_stdio_publish_content_positive_and_blocked_paths(tmp_path: Path) -> None:
    root = tmp_path / "content"
    assets = root / "assets"
    assets.mkdir(parents=True)
    (assets / "a.png").write_bytes(b"a")
    (assets / "b.png").write_bytes(b"b")
    (assets / "clip.mp4").write_bytes(b"v")
    (root / "inline.md").write_text("正文![x](assets/a.png)\n", encoding="utf-8")
    (root / "article.md").write_text(
        "导语段落\n\n"
        "![图片图注](assets/a.png)\n\n"
        "![视频说明](assets/clip.mp4)\n\n"
        "收尾段落\n",
        encoding="utf-8",
    )
    calls_path = tmp_path / "runtime-calls.jsonl"

    async def scenario(session: ClientSession) -> None:
        listed = await session.list_tools()
        tools = {tool.name: tool for tool in listed.tools}
        assert "publish_content" in tools
        assert tools["publish_content"].description
        assert all(
            tool.input_schema["additionalProperties"] is False
            for tool in listed.tools
        )
        _assert_strict_publish_schema(tools["publish_content"].input_schema)
        assert "publish_text" in tools and "publish_image" in tools

        unknown = await session.call_tool(
            "publish_content",
            {"draft": _draft("text"), "totally_unknown": True},
        )
        unknown_out = unknown.structured_content
        assert unknown_out["ok"] is False
        assert unknown_out["error"]["code"] == "INPUT_INVALID"
        assert unknown_out["error"]["details"]["reason"] == "UNKNOWN_FIELDS"
        assert unknown_out["error"]["details"]["fields"] == ["totally_unknown"]
        assert unknown_out["runtime_calls"] == 0

        paragraph_document = {
            "source_format": "blocks",
            "blocks": [{"type": "paragraph", "text": "正文"}],
        }
        misplaced_payloads = (
            {"draft": _draft("text"), "dry_run": True},
            {"document": paragraph_document, "dry_run": True},
            {"markdown_entry": "article.md", "dry_run": True},
        )
        for arguments in misplaced_payloads:
            rejected = await session.call_tool("publish_content", arguments)
            rejected_out = rejected.structured_content
            assert rejected_out["ok"] is False
            assert rejected_out["error"]["code"] == "INPUT_INVALID"
            assert (
                rejected_out["error"]["details"]["reason"]
                == "MISPLACED_DRY_RUN"
            )
            assert rejected_out["error"]["details"]["fields"] == ["dry_run"]
            assert rejected_out["runtime_calls"] == 0

        invalid_payloads = (
            {"draft": _draft("text", totally_unknown=True)},
            {
                "draft": _draft(
                    "images",
                    [
                        {
                            "kind": "image",
                            "path": "assets/a.png",
                            "totally_unknown": True,
                        }
                    ],
                )
            },
            {
                "document": {**paragraph_document, "totally_unknown": True},
                "options": {"dry_run": True},
            },
            {
                "document": {
                    "source_format": "blocks",
                    "blocks": [
                        {
                            "type": "paragraph",
                            "text": "正文",
                            "totally_unknown": True,
                        }
                    ],
                },
                "options": {"dry_run": True},
            },
            {
                "document": paragraph_document,
                "options": {"dry_run": True, "totally_unknown": True},
            },
            {
                "document": paragraph_document,
                "options": {"dry_run": "yes"},
            },
            {"document": paragraph_document, "version": 2},
            {"document": {**paragraph_document, "version": True}, "options": {"dry_run": True}},
            {"document": {**paragraph_document, "version": 1.0}, "options": {"dry_run": True}},
            {
                "document": {
                    "source_format": "markdown",
                    "entry": "article.md",
                    "version": True,
                },
                "options": {"dry_run": True},
            },
            {
                "document": {
                    "source_format": "markdown",
                    "entry": "article.md",
                    "version": 1.0,
                },
                "options": {"dry_run": True},
            },
            {"draft": {**_draft("text"), "version": True}},
            {"draft": {**_draft("text"), "version": 1.0}},
        )
        for arguments in invalid_payloads:
            rejected = await session.call_tool("publish_content", arguments)
            rejected_out = rejected.structured_content
            assert rejected_out["ok"] is False
            assert rejected_out["error"]["code"] == "INPUT_INVALID"
            assert rejected_out["write_attempted"] is False
            assert rejected_out["runtime_calls"] == 0

        text = await session.call_tool(
            "publish_content",
            {"draft": _draft("text")},
        )
        text_out = text.structured_content
        assert text_out["ok"] is True
        assert text_out["content_type"] == "text"
        assert text_out["layout_mode"] == "ordered_attachments"
        assert text_out["attachment_paths"] == []

        image = await session.call_tool(
            "publish_content",
            {
                "draft": _draft(
                    "images",
                    [{"kind": "image", "path": "assets/a.png"}],
                )
            },
        )
        image_out = image.structured_content
        assert image_out["ok"] is True
        assert image_out["content_type"] == "images"
        assert image_out["attachment_paths"] == ["assets/a.png"]
        assert str(root) not in json.dumps(image_out, ensure_ascii=False)

        multiple = await session.call_tool(
            "publish_content",
            {
                "draft": _draft(
                    "images",
                    [
                        {"kind": "image", "path": "assets/a.png"},
                        {"kind": "image", "path": "assets/b.png"},
                    ],
                )
            },
        )
        multiple_out = multiple.structured_content
        assert multiple_out["ok"] is False
        assert multiple_out["error"]["code"] == "MULTI_IMAGE_UNVERIFIED"
        assert multiple_out["error"]["details"]["runtime_calls"] == 0

        video = await session.call_tool(
            "publish_content",
            {
                "draft": _draft(
                    "video",
                    [{"kind": "video", "path": "assets/clip.mp4"}],
                )
            },
        )
        video_out = video.structured_content
        assert video_out["ok"] is False
        assert video_out["error"]["code"] == "VIDEO_PUBLISH_FROZEN"
        assert video_out["error"]["details"]["runtime_calls"] == 0

        inline = await session.call_tool(
            "publish_content",
            {
                "draft": _draft(
                    "images",
                    [{"kind": "image", "path": "assets/a.png"}],
                    layout_mode="inline",
                )
            },
        )
        inline_out = inline.structured_content
        assert inline_out["ok"] is False
        assert inline_out["error"]["code"] == "INPUT_INVALID"
        assert inline_out["error"]["details"]["reason"] == "UNSUPPORTED_INLINE_LAYOUT"
        assert inline_out["error"]["details"]["runtime_calls"] == 0

        markdown_inline = await session.call_tool(
            "publish_content",
            {"markdown_entry": "inline.md"},
        )
        markdown_out = markdown_inline.structured_content
        assert markdown_out["ok"] is False
        assert markdown_out["error"]["details"]["reason"] == "UNSUPPORTED_INLINE_LAYOUT"
        assert markdown_out["error"]["details"]["runtime_calls"] == 0

        blocks_document = {
            "source_format": "blocks",
            "blocks": [
                {"type": "paragraph", "text": "导语段落"},
                {"type": "image", "path": "assets/a.png", "caption": "图片图注"},
                {"type": "video", "path": "assets/clip.mp4", "caption": "视频说明"},
                {"type": "paragraph", "text": "收尾段落"},
            ],
        }
        blocks = await session.call_tool(
            "publish_content",
            {
                "document": blocks_document,
                "options": {"dry_run": True},
                "version": 1,
            },
        )
        blocks_out = blocks.structured_content
        markdown = await session.call_tool(
            "publish_content",
            {
                "document": {"source_format": "markdown", "entry": "article.md"},
                "options": {"dry_run": True},
                "version": 1,
            },
        )
        markdown_render = markdown.structured_content
        assert blocks_out["ok"] is True
        assert markdown_render["ok"] is True
        assert blocks_out["render_plan"] == markdown_render["render_plan"]
        assert blocks_out["runtime_calls"] == 0
        assert markdown_render["runtime_calls"] == 0
        assert blocks_out["render_plan"]["blocks"][1]["caption"] == "图片图注"
        assert blocks_out["render_plan"]["media_order"] == [
            {"ordinal": 0, "block_index": 1, "kind": "image", "path": "assets/a.png"},
            {"ordinal": 1, "block_index": 2, "kind": "video", "path": "assets/clip.mp4"},
        ]

        mismatch = await session.call_tool(
            "publish_content",
            {"document": blocks_document, "version": 1},
        )
        mismatch_out = mismatch.structured_content
        assert mismatch_out["ok"] is False
        assert mismatch_out["error"]["code"] == "CAPABILITY_MISMATCH"
        assert mismatch_out["error"]["details"]["runtime_calls"] == 0
        assert mismatch_out["runtime_calls"] == 0
        reasons = {item["reason_code"] for item in mismatch_out["blockers"]}
        assert {
            "IMAGE_CAPTION_UNVERIFIED",
            "VIDEO_PUBLISH_FROZEN",
            "MIXED_MEDIA_UNVERIFIED",
            "ORDERED_BLOCK_LAYOUT_UNVERIFIED",
        } <= reasons

    params = StdioServerParameters(
        command=sys.executable,
        args=[
            str(ROOT / "tests" / "stdio_harness.py"),
            "--content-root",
            str(root),
            "--calls-file",
            str(calls_path),
        ],
        cwd=str(tmp_path),
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join((str(ROOT / "src"), str(ROOT / "tests"))),
        },
    )

    async def run() -> None:
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                await scenario(session)

    asyncio.run(run())

    calls = [json.loads(line) for line in calls_path.read_text(encoding="utf-8").splitlines()]
    assert [call["method"] for call in calls] == ["publish_text", "publish_image"]
    assert calls[0]["text"] == "要发布的内容"
    assert Path(calls[1]["path"]).is_relative_to(root.resolve())

    forged = PublishPlan(
        text="伪造计划",
        content_type="images",
        layout_mode=ORDERED_LAYOUT,
        attachments=(
            ResolvedAttachment(
                kind="video",
                display_path="assets/clip.mp4",
                absolute_path=root / "assets/clip.mp4",
            ),
        ),
    )
    forged_out = ContentAdapter(root).execute(object(), forged)
    assert forged_out["ok"] is False
    assert forged_out["error"]["code"] == "INPUT_INVALID"
    assert forged_out["error"]["details"]["reason"] == "MIXED_MEDIA_LAYOUT"
    assert forged_out["error"]["details"]["runtime_calls"] == 0
