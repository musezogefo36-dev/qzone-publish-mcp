"""Stdio MCP entry point. No video-write tool is registered."""

from __future__ import annotations

import json
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, ValidationError

from .publish_contract import (
    ContentDocument,
    LegacyPublishDraft,
    PublishOptions,
    StrictVersion,
)
from .service import QZoneService

service = QZoneService()


def _argument_error(reason: str, message: str, **details: Any) -> CallToolResult:
    payload: dict[str, Any] = {
        "ok": False,
        "status": "invalid_input",
        "write_attempted": False,
        "network_calls": 0,
        "runtime_calls": 0,
        "retry_safe": True,
        "error": {
            "code": "INPUT_INVALID",
            "message": message,
            "details": {
                "reason": reason,
                "write_attempted": False,
                "network_calls": 0,
                "runtime_calls": 0,
                **details,
            },
        },
    }
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
        structured_content=payload,
    )


class StrictMCPServer(MCPServer):
    """Reject unknown wire arguments before SDK/Pydantic drops them."""

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None):
        tool = self._tool_manager.get_tool(name)
        if tool is not None:
            if name == "publish_content" and "dry_run" in arguments:
                return _argument_error(
                    "MISPLACED_DRY_RUN",
                    "dry_run is valid only as options.dry_run",
                    field="dry_run",
                    fields=["dry_run"],
                )
            properties = tool.parameters.get("properties", {})
            unknown = sorted(key for key in arguments if key not in properties)
            if unknown:
                return _argument_error(
                    "UNKNOWN_FIELDS",
                    "unknown top-level tool arguments are not accepted",
                    field="arguments",
                    fields=unknown,
                )
            try:
                tool.fn_metadata.validate_arguments(arguments)
            except ValidationError as exc:
                fields = sorted(
                    {
                        ".".join(str(part) for part in error["loc"])
                        for error in exc.errors()
                    }
                )
                return _argument_error(
                    "INVALID_ARGUMENTS",
                    "arguments do not match the tool input schema",
                    fields=fields,
                )
        return await super().call_tool(name, arguments, context)


def _model_payload(value: BaseModel | None) -> dict[str, Any] | None:
    def dump(item: Any) -> Any:
        if isinstance(item, BaseModel):
            return {
                name: dump(getattr(item, name))
                for name in item.__class__.model_fields
                if name in item.model_fields_set
            }
        if isinstance(item, list):
            return [dump(child) for child in item]
        if isinstance(item, dict):
            return {key: dump(child) for key, child in item.items()}
        return item

    return None if value is None else dump(value)


def create_server(active_service: QZoneService | None = None) -> MCPServer:
    active = active_service or QZoneService()
    server = StrictMCPServer(
        "qzone-mcp",
        version="0.1.0",
        instructions=(
            "QQ Zone publishing is evidence-bounded. publish_content compiles ordered blocks or "
            "restricted Markdown into RenderPlan v1, supports zero-write dry_run, and rejects "
            "unverified or frozen semantics before runtime with CAPABILITY_MISMATCH. Only one "
            "paragraph is currently verified for real publication through this entry. Video "
            "publishing is frozen. Never infer a video PASS from appid=4 resources or DOM ids."
        ),
        log_level="ERROR",
    )

    @server.tool(description="Return the static capability matrix and evidenced video freeze state.")
    def get_capabilities() -> dict[str, Any]:
        return active.get_capabilities()

    @server.tool(description="Offline strict video-evidence verdict. No credentials or network access.")
    def verify_video_evidence(
        candidates: list[dict[str, Any]],
        expected_uin: str,
        target_svid: str,
        expected_content: str,
        expected_mime: str = "video/mp4",
        expected_size: int = 1701,
    ) -> dict[str, Any]:
        return active.verify_video_evidence(
            candidates,
            expected_uin=expected_uin,
            target_svid=target_svid,
            expected_content=expected_content,
            expected_mime=expected_mime,
            expected_size=expected_size,
        )

    @server.tool(description="Read-only verification of an existing QQ Zone post by tid.")
    def verify_post(tid: str) -> dict[str, Any]:
        return active.verify_post(tid)

    @server.tool(
        description=(
            "Compile one ordered article from document.source_format=blocks or markdown into "
            "RenderPlan v1 with explicit captions and source order. options.dry_run=true returns "
            "the full plan with zero writes. Non-dry-run requests fail atomically with "
            "CAPABILITY_MISMATCH and runtime_calls=0 unless every block is verified. Legacy "
            "callers may instead supply draft or markdown_entry. version must be integer 1. "
            "Unknown fields are rejected; dry_run is valid only as options.dry_run."
        )
    )
    def publish_content(
        document: ContentDocument | None = None,
        options: PublishOptions | None = None,
        version: StrictVersion = 1,
        draft: LegacyPublishDraft | None = None,
        markdown_entry: str | None = None,
    ) -> dict[str, Any]:
        return active.publish_content(
            document=_model_payload(document),
            options=_model_payload(options),
            version=version,
            draft=_model_payload(draft),
            markdown_entry=markdown_entry,
        )

    @server.tool(description="Publish one ContentDraft v1 text post through the content adapter.")
    def publish_text(text: str) -> dict[str, Any]:
        return active.publish_content(
            draft={"version": 1, "content_type": "text", "text": text}
        )

    @server.tool(
        description=(
            "Publish one image post through the content adapter. image_path must be relative "
            "to QZONE_CONTENT_ROOT."
        )
    )
    def publish_image(text: str, image_path: str) -> dict[str, Any]:
        return active.publish_content(
            draft={
                "version": 1,
                "content_type": "images",
                "text": text,
                "media": [{"kind": "image", "path": image_path}],
            }
        )

    @server.tool(description="Experimental read-only video-chain inspection. Never publishes video.")
    def inspect_video_status(target_svid: str | None = None) -> dict[str, Any]:
        return active.inspect_video_status(target_svid)

    @server.resource("qzone://capabilities", mime_type="application/json")
    def capabilities_resource() -> str:
        return json.dumps(active.get_capabilities(), ensure_ascii=False)

    for tool in server._tool_manager.list_tools():
        tool.parameters["additionalProperties"] = False
    return server


server = create_server(service)


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()

