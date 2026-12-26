#!/usr/bin/env python3
"""Black-box MCP stdio verification for an installed wheel."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


def _draft(content_type: str, media: list[dict[str, str]] | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "version": 1,
        "content_type": content_type,
        "text": "安装包 stdio 验收正文",
        "media": media or [],
        **extra,
    }


def _blocks_document() -> dict[str, Any]:
    return {
        "source_format": "blocks",
        "blocks": [
            {"type": "paragraph", "text": "安装包导语"},
            {"type": "image", "path": "assets/a.png", "caption": "图片图注"},
            {"type": "video", "path": "assets/clip.mp4", "caption": "视频说明"},
            {"type": "paragraph", "text": "安装包收尾"},
        ],
    }


def _assert_strict_publish_schema(schema: dict[str, Any]) -> None:
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert "dry_run" not in schema["properties"]
    version_schema = schema["properties"]["version"]
    if version_schema.get("type") == "integer":
        assert version_schema.get("minimum") == version_schema.get("maximum") == 1
    else:
        assert version_schema.get("const") == 1 or version_schema.get("enum") == [1]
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
    assert defs["PublishOptions"]["properties"]["dry_run"]["type"] == "boolean"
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


def _assert_blocked(
    result: Any,
    *,
    code: str,
    reason: str | None = None,
) -> dict[str, Any]:
    payload = result.structured_content
    assert payload["ok"] is False
    assert payload["error"]["code"] == code
    details = payload["error"]["details"]
    assert details["runtime_calls"] == 0
    assert details["write_attempted"] is False
    if reason is not None:
        assert details["reason"] == reason
    return payload


async def _verify(args: argparse.Namespace) -> dict[str, Any]:
    root = args.content_root.resolve()
    assets = root / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    (assets / "a.png").write_bytes(b"a")
    (assets / "b.png").write_bytes(b"b")
    (assets / "clip.mp4").write_bytes(b"v")
    (root / "inline.md").write_text("正文![x](assets/a.png)\n", encoding="utf-8")
    (root / "article.md").write_text(
        "安装包导语\n\n"
        "![图片图注](assets/a.png)\n\n"
        "![视频说明](assets/clip.mp4)\n\n"
        "安装包收尾\n",
        encoding="utf-8",
    )

    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env["QZONE_CONTENT_ROOT"] = str(root)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    params = StdioServerParameters(
        command=args.command,
        args=args.arg,
        cwd=str(args.cwd.resolve()),
        env=env,
    )

    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            initialized = await session.initialize()
            listed = await session.list_tools()
            tool_names = sorted(tool.name for tool in listed.tools)
            assert set(tool_names) == {
                "get_capabilities",
                "inspect_video_status",
                "publish_content",
                "publish_image",
                "publish_text",
                "verify_post",
                "verify_video_evidence",
            }
            publish_tool = next(tool for tool in listed.tools if tool.name == "publish_content")
            assert publish_tool.input_schema["additionalProperties"] is False
            assert all(
                tool.input_schema["additionalProperties"] is False
                for tool in listed.tools
            )
            _assert_strict_publish_schema(publish_tool.input_schema)

            unknown_probe = _draft("text")
            if args.mode == "installed":
                unknown_probe["text"] = ""
            unknown_top = await session.call_tool(
                "publish_content",
                {"draft": unknown_probe, "totally_unknown": True},
            )
            unknown_payload = unknown_top.structured_content
            assert unknown_payload["ok"] is False
            assert unknown_payload["error"]["code"] == "INPUT_INVALID"
            assert unknown_payload["error"]["details"]["reason"] == "UNKNOWN_FIELDS"
            assert unknown_payload["error"]["details"]["fields"] == ["totally_unknown"]
            assert unknown_payload["runtime_calls"] == 0

            paragraph_document = {
                "source_format": "blocks",
                "blocks": [{"type": "paragraph", "text": "正文"}],
            }
            top_dry_probe = _draft("text")
            if args.mode == "installed":
                top_dry_probe["text"] = ""
            top_dry = await session.call_tool(
                "publish_content",
                {"draft": top_dry_probe, "dry_run": True},
            )
            top_dry_payload = top_dry.structured_content
            assert top_dry_payload["ok"] is False
            assert top_dry_payload["error"]["code"] == "INPUT_INVALID"
            assert (
                top_dry_payload["error"]["details"]["reason"]
                == "MISPLACED_DRY_RUN"
            )
            assert top_dry_payload["runtime_calls"] == 0

            strict_probes = (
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
            )
            strict_payloads: list[dict[str, Any]] = []
            for arguments in strict_probes:
                rejected = await session.call_tool("publish_content", arguments)
                rejected_payload = rejected.structured_content
                assert rejected_payload["ok"] is False
                assert rejected_payload["error"]["code"] == "INPUT_INVALID"
                assert rejected_payload["write_attempted"] is False
                assert rejected_payload["runtime_calls"] == 0
                strict_payloads.append(rejected_payload)

            other_unknown = await session.call_tool(
                "get_capabilities", {"totally_unknown": True}
            )
            other_payload = other_unknown.structured_content
            assert other_payload["error"]["code"] == "INPUT_INVALID"
            assert other_payload["error"]["details"]["reason"] == "UNKNOWN_FIELDS"
            assert other_payload["runtime_calls"] == 0

            capabilities_result = await session.call_tool("get_capabilities", {})
            capabilities = capabilities_result.structured_content
            assert capabilities["ok"] is True
            assert capabilities["capabilities"]["text_publish"]["status"] == "verified"
            assert capabilities["capabilities"]["image_publish"]["status"] == "verified"
            assert capabilities["capabilities"]["video_publish"]["status"] == "frozen"
            assert capabilities["capabilities"]["video_publish"]["state"] == "FROZEN"
            assert capabilities["capabilities"]["video_publish"]["error_code"] == "VIDEO_PUBLISH_FROZEN"
            assert capabilities["capabilities"]["video_publish"]["tool"] is None
            assert capabilities["security"]["video_write_exposed_as_mcp_tool"] is False

            blocks_dry = await session.call_tool(
                "publish_content",
                {
                    "document": _blocks_document(),
                    "options": {"dry_run": True},
                    "version": 1,
                },
            )
            blocks_payload = blocks_dry.structured_content
            markdown_dry = await session.call_tool(
                "publish_content",
                {
                    "document": {"source_format": "markdown", "entry": "article.md"},
                    "options": {"dry_run": True},
                    "version": 1,
                },
            )
            markdown_payload = markdown_dry.structured_content
            assert blocks_payload["ok"] is True
            assert markdown_payload["ok"] is True
            assert blocks_payload["status"] == markdown_payload["status"] == "dry_run"
            assert blocks_payload["render_plan"] == markdown_payload["render_plan"]
            assert blocks_payload["runtime_calls"] == markdown_payload["runtime_calls"] == 0
            assert blocks_payload["write_attempted"] is False
            assert blocks_payload["render_plan"]["blocks"][1]["caption"] == "图片图注"
            assert blocks_payload["render_plan"]["media_order"] == [
                {"ordinal": 0, "block_index": 1, "kind": "image", "path": "assets/a.png"},
                {"ordinal": 1, "block_index": 2, "kind": "video", "path": "assets/clip.mp4"},
            ]

            mismatch = await session.call_tool(
                "publish_content",
                {"document": _blocks_document(), "version": 1},
            )
            mismatch_payload = _assert_blocked(
                mismatch,
                code="CAPABILITY_MISMATCH",
            )
            assert mismatch_payload["runtime_calls"] == 0
            mismatch_reasons = {
                item["reason_code"] for item in mismatch_payload["blockers"]
            }
            assert {
                "IMAGE_CAPTION_UNVERIFIED",
                "VIDEO_PUBLISH_FROZEN",
                "MIXED_MEDIA_UNVERIFIED",
                "ORDERED_BLOCK_LAYOUT_UNVERIFIED",
            } <= mismatch_reasons

            calls: dict[str, Any] = {}
            calls["unknown_top_level"] = unknown_payload
            calls["top_level_dry_run"] = top_dry_payload
            calls["strict_schema_probes"] = strict_payloads
            calls["other_tool_unknown_top_level"] = other_payload
            calls["blocks_dry_run"] = blocks_payload
            calls["markdown_dry_run"] = markdown_payload
            calls["capability_mismatch"] = mismatch_payload
            if args.mode == "harness":
                text = await session.call_tool(
                    "publish_content",
                    {"draft": _draft("text")},
                )
                text_payload = text.structured_content
                assert text_payload["ok"] is True
                assert text_payload["content_type"] == "text"
                assert text_payload["layout_mode"] == "ordered_attachments"
                calls["text"] = text_payload

                image = await session.call_tool(
                    "publish_content",
                    {
                        "draft": _draft(
                            "images",
                            [{"kind": "image", "path": "assets/a.png"}],
                        )
                    },
                )
                image_payload = image.structured_content
                assert image_payload["ok"] is True
                assert image_payload["content_type"] == "images"
                assert image_payload["attachment_paths"] == ["assets/a.png"]
                assert str(root) not in json.dumps(image_payload, ensure_ascii=False)
                calls["single_image"] = image_payload

                canonical = await session.call_tool(
                    "publish_content",
                    {
                        "document": {
                            "source_format": "blocks",
                            "blocks": [{"type": "paragraph", "text": "统一入口正文"}],
                        },
                        "version": 1,
                    },
                )
                canonical_payload = canonical.structured_content
                assert canonical_payload["ok"] is True
                assert canonical_payload["status"] == "published_and_verified"
                assert canonical_payload["runtime_calls"] == 1
                calls["canonical_paragraph"] = canonical_payload

            multi = await session.call_tool(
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
            calls["multi_image"] = _assert_blocked(
                multi,
                code="MULTI_IMAGE_UNVERIFIED",
            )

            video = await session.call_tool(
                "publish_content",
                {
                    "draft": _draft(
                        "video",
                        [{"kind": "video", "path": "assets/clip.mp4"}],
                    )
                },
            )
            calls["video"] = _assert_blocked(video, code="VIDEO_PUBLISH_FROZEN")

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
            calls["inline_structured"] = _assert_blocked(
                inline,
                code="INPUT_INVALID",
                reason="UNSUPPORTED_INLINE_LAYOUT",
            )

            markdown_inline = await session.call_tool(
                "publish_content",
                {"markdown_entry": "inline.md"},
            )
            calls["inline_markdown"] = _assert_blocked(
                markdown_inline,
                code="INPUT_INVALID",
                reason="UNSUPPORTED_INLINE_LAYOUT",
            )

    recorded_calls: list[dict[str, Any]] = []
    if args.calls_file is not None:
        path = args.calls_file.resolve()
        if path.exists():
            recorded_calls = [
                json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines()
                if line
            ]
    if args.mode == "harness":
        assert [item["method"] for item in recorded_calls] == [
            "publish_text",
            "publish_image",
            "publish_text",
        ]
    else:
        assert recorded_calls == []

    return {
        "mode": args.mode,
        "command": args.command,
        "initialize": initialized.model_dump(by_alias=True, mode="json"),
        "tools_list": tool_names,
        "capabilities": {
            "ok": capabilities["ok"],
            "text_publish": capabilities["capabilities"]["text_publish"]["status"],
            "image_publish": capabilities["capabilities"]["image_publish"]["status"],
            "video_publish": capabilities["capabilities"]["video_publish"]["status"],
        },
        "tool_calls": calls,
        "render_plan_parity": True,
        "capability_mismatch_runtime_calls": 0,
        "additional_properties": False,
        "top_level_unknown_rejected": True,
        "top_level_dry_run_zero_runtime": True,
        "recorded_runtime_calls": recorded_calls,
        "ok": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("installed", "harness"), required=True)
    parser.add_argument("--command", required=True)
    parser.add_argument("--arg", action="append", default=[])
    parser.add_argument("--cwd", required=True, type=Path)
    parser.add_argument("--content-root", required=True, type=Path)
    parser.add_argument("--calls-file", type=Path)
    args = parser.parse_args()
    report = asyncio.run(_verify(args))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
