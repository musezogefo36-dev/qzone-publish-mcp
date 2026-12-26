"""Static product contract and the last evidenced video boundary."""

from __future__ import annotations

from typing import Any

MVP_VERSION = "0.1.0"


def capability_matrix() -> dict[str, Any]:
    """Return claims that are supported by checked-in acceptance evidence.

    This is deliberately static and does not probe QQ. Online state belongs to
    read-only tools, which return their own evidence or failure classification.
    """

    return {
        "ok": True,
        "service": "qzone-mcp",
        "version": MVP_VERSION,
        "evidence_mode": "static_capability_contract",
        "capabilities": {
            "post_verify_read_only": {
                "status": "available",
                "tool": "verify_post",
                "write": False,
            },
            "text_publish": {
                "status": "verified",
                "tool": "publish_text",
                "write": True,
                "evidence": [
                    "verified text-post read-back in release acceptance tests",
                ],
            },
            "image_publish": {
                "status": "verified",
                "tool": "publish_image",
                "write": True,
                "evidence": [
                    "verified one-image post read-back in release acceptance tests",
                ],
            },
            "content_publish": {
                "status": "partial",
                "tool": "publish_content",
                "write": True,
                "render_plan_version": 1,
                "layout_intent": "ordered_blocks",
                "real_publication_allowed": ["single_paragraph"],
                "dry_run": {"status": "available", "write": False},
                "block_status": {
                    "paragraph": "verified",
                    "image": "unverified",
                    "video": "frozen",
                },
                "composition_status": {
                    "ordered_block_layout": "unverified",
                    "block_join": "unverified",
                    "mixed_media": "unverified",
                    "multi_image": "unverified",
                    "media_order": "unverified",
                    "captions": "unverified",
                },
            },
            "video_evidence_verdict": {
                "status": "available_offline",
                "tool": "verify_video_evidence",
                "write": False,
                "rule": "strict_same_candidate_conjunction",
            },
            "video_status_inspect": {
                "status": "experimental_read_only",
                "tool": "inspect_video_status",
                "write": False,
            },
            "video_publish": {
                "status": "frozen",
                "tool": None,
                "write": True,
                "state": "FROZEN",
                "error_code": "VIDEO_PUBLISH_FROZEN",
                "reason": (
                    "No public appid=311 video mood has passed strict same-candidate "
                    "read-back. An inconclusive inspection is not evidence that video "
                    "publishing is ready, so video writes remain frozen."
                ),
                "evidence": [
                    "strict appid=311 same-candidate evidence is required before unfreezing",
                ],
            },
        },
        "security": {
            "credentials_returned": False,
            "derived_tokens_returned": False,
            "video_write_exposed_as_mcp_tool": False,
        },
    }

