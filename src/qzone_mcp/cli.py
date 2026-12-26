"""Installable CLI compatibility layer for the verified text/image operations."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .service import QZoneService


def _emit(payload: dict[str, Any]) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload.get("ok") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="qzone-mcp",
        description="Evidence-bounded QQ Zone publishing CLI; use `serve` for MCP stdio.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("serve", help="Run the MCP server on stdio")
    subparsers.add_parser("capabilities", help="Print the static capability matrix")

    verify_post = subparsers.add_parser("verify-post", help="Read-only tid verification")
    verify_post.add_argument("--tid", required=True)

    publish_text = subparsers.add_parser("publish-text", help="Publish explicit text")
    publish_text.add_argument("--text", required=True)

    publish_image = subparsers.add_parser("publish-image", help="Publish explicit text plus one image")
    publish_image.add_argument("--text", required=True)
    publish_image.add_argument("--image", required=True, help="Image path relative to QZONE_CONTENT_ROOT")

    publish_content = subparsers.add_parser(
        "publish-content",
        help="Compile blocks or Markdown into RenderPlan v1 and optionally publish",
    )
    content_input = publish_content.add_mutually_exclusive_group(required=True)
    content_input.add_argument("--draft-json", help="A ContentDraft v1 JSON object")
    content_input.add_argument("--markdown-entry", help="Markdown path relative to QZONE_CONTENT_ROOT")
    content_input.add_argument("--document-json", help="A blocks or Markdown RenderPlan source document")
    publish_content.add_argument("--options-json", help="RenderPlan options JSON, for example {\"dry_run\": true}")
    publish_content.add_argument("--version", type=int, default=1)

    inspect_video = subparsers.add_parser(
        "inspect-video",
        help="Experimental read-only video-chain inspection",
    )
    inspect_video.add_argument("--target-svid")

    verify_video = subparsers.add_parser(
        "verify-video-evidence",
        help="Offline strict verdict over a JSON evidence file",
    )
    verify_video.add_argument("--evidence-json", required=True, type=Path)
    verify_video.add_argument("--expected-uin", required=True)
    verify_video.add_argument("--target-svid", required=True)
    verify_video.add_argument("--expected-content", required=True)
    verify_video.add_argument("--expected-mime", default="video/mp4")
    verify_video.add_argument("--expected-size", required=True, type=int)

    subparsers.add_parser(
        "publish-video",
        help="Always returns VIDEO_PUBLISH_FROZEN; retained to make the gate explicit",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "serve":
        from .server import main as serve_main

        serve_main()
        return 0

    service = QZoneService()
    if args.command == "capabilities":
        return _emit(service.get_capabilities())
    if args.command == "verify-post":
        return _emit(service.verify_post(args.tid))
    if args.command == "publish-text":
        return _emit(
            service.publish_content(
                draft={"version": 1, "content_type": "text", "text": args.text}
            )
        )
    if args.command == "publish-image":
        return _emit(
            service.publish_content(
                draft={
                    "version": 1,
                    "content_type": "images",
                    "text": args.text,
                    "media": [{"kind": "image", "path": args.image}],
                }
            )
        )
    if args.command == "publish-content":
        options = None
        if args.options_json is not None:
            try:
                options = json.loads(args.options_json)
            except ValueError:
                return _emit(
                    {
                        "ok": False,
                        "error": {
                            "code": "INPUT_INVALID",
                            "message": "options-json is not valid JSON",
                            "details": {
                                "write_attempted": False,
                                "network_calls": 0,
                                "runtime_calls": 0,
                            },
                        },
                    }
                )
        if args.document_json is not None:
            try:
                document = json.loads(args.document_json)
            except ValueError:
                return _emit(
                    {
                        "ok": False,
                        "error": {
                            "code": "INPUT_INVALID",
                            "message": "document-json is not valid JSON",
                            "details": {
                                "write_attempted": False,
                                "network_calls": 0,
                                "runtime_calls": 0,
                            },
                        },
                    }
                )
            return _emit(
                service.publish_content(
                    document=document,
                    options=options,
                    version=args.version,
                )
            )
        if args.draft_json is not None:
            try:
                draft = json.loads(args.draft_json)
            except ValueError:
                return _emit(
                    {
                        "ok": False,
                        "error": {
                            "code": "INPUT_INVALID",
                            "message": "draft-json is not valid JSON",
                            "details": {
                                "write_attempted": False,
                                "network_calls": 0,
                                "runtime_calls": 0,
                            },
                        },
                    }
                )
            return _emit(
                service.publish_content(
                    draft=draft,
                    options=options,
                    version=args.version,
                )
            )
        return _emit(
            service.publish_content(
                markdown_entry=args.markdown_entry,
                options=options,
                version=args.version,
            )
        )
    if args.command == "inspect-video":
        return _emit(service.inspect_video_status(args.target_svid))
    if args.command == "publish-video":
        return _emit(service.publish_video())
    if args.command == "verify-video-evidence":
        try:
            evidence = json.loads(args.evidence_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return _emit(
                {
                    "ok": False,
                    "error": {
                        "code": "INPUT_INVALID",
                        "message": "证据 JSON 文件无法读取或解析",
                        "details": {},
                    },
                }
            )
        candidates = evidence.get("candidates") if isinstance(evidence, dict) else None
        if isinstance(evidence, dict) and "media_probe" in evidence:
            return _emit(
                {
                    "ok": False,
                    "error": {
                        "code": "INPUT_INVALID",
                        "message": "media_probe 必须逐候选绑定，禁止全局 probe",
                        "details": {},
                    },
                }
            )
        if not isinstance(candidates, list):
            return _emit(
                {
                    "ok": False,
                    "error": {
                        "code": "INPUT_INVALID",
                        "message": "证据 JSON 必须包含 candidates 数组",
                        "details": {},
                    },
                }
            )
        return _emit(
            service.verify_video_evidence(
                candidates,
                expected_uin=args.expected_uin,
                target_svid=args.target_svid,
                expected_content=args.expected_content,
                expected_mime=args.expected_mime,
                expected_size=args.expected_size,
            )
        )
    parser.error("未知命令")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

