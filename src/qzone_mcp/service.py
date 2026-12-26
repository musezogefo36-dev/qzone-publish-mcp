"""Application service shared by the MCP server and CLI."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .capabilities import capability_matrix
from .content_adapter import ContentAdapter, ContentAdapterError
from .content_document import DocumentInputError, compile_document
from .errors import QZoneError, error_response
from .protocol import verify_video_candidates
from .runtime import QZoneRuntime


class QZoneService:
    def __init__(
        self,
        runtime: QZoneRuntime | None = None,
        content_root: str | os.PathLike[str] | None = None,
    ) -> None:
        self.runtime = runtime or QZoneRuntime()
        configured = content_root
        if configured is None:
            configured = os.environ.get("QZONE_CONTENT_ROOT") or Path.cwd()
        self.content_root = Path(configured)

    @staticmethod
    def _internal_error() -> dict[str, Any]:
        return error_response("INTERNAL_ERROR", "服务内部异常，未返回原始响应或凭据")

    def get_capabilities(self) -> dict[str, Any]:
        return capability_matrix()

    def verify_video_evidence(
        self,
        candidates: list[dict[str, Any]],
        media_probe: dict[str, Any] | None = None,
        *,
        expected_uin: str,
        target_svid: str,
        expected_content: str,
        expected_mime: str = "video/mp4",
        expected_size: int = 1701,
    ) -> dict[str, Any]:
        try:
            verdict = verify_video_candidates(
                candidates,
                media_probe,
                expected_uin=expected_uin,
                target_svid=target_svid,
                expected_content=expected_content,
                expected_mime=expected_mime,
                expected_size=expected_size,
            )
            passed = verdict.get("pass") is True
            response: dict[str, Any] = {
                "ok": passed,
                "tool": "verify_video_evidence",
                "capability": "video_evidence_verdict",
                "capability_status": "available_offline",
                "strict_pass": passed,
                "verified": verdict.get("verified") if passed else False,
                "strict_verdict": verdict,
                "video_publish_frozen": True,
            }
            if not passed:
                code = str(verdict.get("failure_code") or "VIDEO_STRICT_VERIFICATION_FAILED")
                response["error"] = {
                    "code": code,
                    "message": "同一候选记录未满足全部严格视频证据门禁",
                    "details": {
                        "failure_codes": list(verdict.get("failure_codes") or [code]),
                    },
                }
            return response
        except (TypeError, ValueError, KeyError):
            return error_response("INPUT_INVALID", "离线视频证据结构或期望值无效")
        except Exception:
            return self._internal_error()

    def verify_post(self, tid: str) -> dict[str, Any]:
        if not isinstance(tid, str) or not tid.strip():
            return error_response("INPUT_INVALID", "tid 必须是非空字符串")
        try:
            return self.runtime.verify_post(tid)
        except QZoneError as exc:
            return exc.as_dict()
        except Exception:
            return self._internal_error()

    def publish_text(self, text: str) -> dict[str, Any]:
        if not isinstance(text, str) or not text.strip():
            return error_response("INPUT_INVALID", "正文必须是非空字符串，且不会被自动改写")
        try:
            result = self.runtime.publish_text(text)
            result.update({"capability": "text_publish", "capability_status": "verified"})
            return result
        except QZoneError as exc:
            return exc.as_dict()
        except Exception:
            return self._internal_error()

    def publish_content(
        self,
        *,
        document: Mapping[str, Any] | None = None,
        options: Mapping[str, Any] | None = None,
        version: int = 1,
        draft: Mapping[str, Any] | None = None,
        markdown_entry: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Publish one ordered RenderPlan document or legacy v1 content input."""

        if extra:
            fields = sorted(extra)
            return DocumentInputError(
                "unknown top-level fields are not accepted",
                field="arguments",
                reason="UNKNOWN_FIELDS",
                details={"fields": fields},
            ).as_dict()

        supplied = sum(item is not None for item in (document, draft, markdown_entry))
        if supplied != 1:
            return error_response(
                "INPUT_INVALID",
                "provide exactly one of document, draft, or markdown_entry",
                write_attempted=False,
                network_calls=0,
                runtime_calls=0,
            )
        try:
            dry_run = self._document_options(options)
        except DocumentInputError as exc:
            return exc.as_dict()
        if document is not None:
            return self._publish_document(document, options=options, version=version)
        if markdown_entry is not None:
            return self._publish_document(
                {"source_format": "markdown", "entry": markdown_entry},
                options=options,
                version=version,
            )
        if isinstance(draft, Mapping):
            try:
                normalized = self._document_from_draft(draft)
            except DocumentInputError as exc:
                return exc.as_dict()
            if normalized is not None:
                return self._publish_document(normalized, options=options, version=version)
        if type(version) is not int or version != 1:
            return DocumentInputError(
                "version must be the integer 1",
                field="version",
                reason="UNSUPPORTED_VERSION",
            ).as_dict()
        try:
            adapter = ContentAdapter(self.content_root)
            plan = (
                adapter.plan_from_draft(draft)
                if draft is not None
                else adapter.plan_from_markdown(markdown_entry or "")
            )
            if dry_run:
                return {
                    "ok": True,
                    "status": "dry_run",
                    "dry_run": True,
                    "write_attempted": False,
                    "network_calls": 0,
                    "runtime_calls": 0,
                    "retry_safe": True,
                    "layout_mode": plan.layout_mode,
                    "content_type": plan.content_type,
                    "attachment_paths": [item.display_path for item in plan.attachments],
                }
            result = adapter.execute(self, plan)
            if result.get("ok") is True:
                return {
                    **result,
                    "status": "published_and_verified",
                    "write_attempted": True,
                    "runtime_calls": 1,
                    "retry_safe": False,
                }
            return result
        except ContentAdapterError as exc:
            return exc.as_dict()

    @staticmethod
    def _document_from_draft(draft: Mapping[str, Any]) -> Mapping[str, Any] | None:
        if "document" in draft:
            unknown = sorted(set(draft) - {"version", "document"})
            if unknown:
                raise DocumentInputError(
                    "unknown wrapper fields",
                    field="draft",
                    reason="UNKNOWN_FIELDS",
                    details={"fields": unknown},
                )
            if "version" in draft and (
                type(draft["version"]) is not int or draft["version"] != 1
            ):
                raise DocumentInputError(
                    "version must be the integer 1",
                    field="version",
                    reason="UNSUPPORTED_VERSION",
                )
            inner = draft["document"]
            if not isinstance(inner, Mapping):
                raise DocumentInputError(
                    "document must be an object",
                    field="document",
                    reason="INVALID_DOCUMENT",
                )
            return inner
        if "source_format" in draft:
            copied = dict(draft)
            if "version" in copied:
                if type(copied["version"]) is not int or copied["version"] != 1:
                    raise DocumentInputError(
                        "version must be the integer 1",
                        field="version",
                        reason="UNSUPPORTED_VERSION",
                    )
                copied.pop("version")
            return copied
        if "blocks" in draft and "content_type" not in draft:
            unknown = sorted(set(draft) - {"version", "blocks"})
            if unknown:
                raise DocumentInputError(
                    "unknown blocks draft fields",
                    field="draft",
                    reason="UNKNOWN_FIELDS",
                    details={"fields": unknown},
                )
            if "version" in draft and (
                type(draft["version"]) is not int or draft["version"] != 1
            ):
                raise DocumentInputError(
                    "version must be the integer 1",
                    field="version",
                    reason="UNSUPPORTED_VERSION",
                )
            return {"source_format": "blocks", "blocks": draft["blocks"]}
        return None

    @staticmethod
    def _document_options(options: Mapping[str, Any] | None) -> bool:
        if options is None:
            return False
        if not isinstance(options, Mapping):
            raise DocumentInputError(
                "options must be an object",
                field="options",
                reason="INVALID_OPTIONS",
            )
        unknown = sorted(set(options) - {"dry_run"})
        if unknown:
            raise DocumentInputError(
                "unknown options are not accepted",
                field="options",
                reason="UNKNOWN_OPTIONS",
                details={"fields": unknown},
            )
        dry_run = options.get("dry_run", False)
        if type(dry_run) is not bool:
            raise DocumentInputError(
                "options.dry_run must be a boolean",
                field="options.dry_run",
                reason="INVALID_DRY_RUN",
            )
        return dry_run

    def _publish_document(
        self,
        document: Mapping[str, Any],
        *,
        options: Mapping[str, Any] | None,
        version: int,
    ) -> dict[str, Any]:
        try:
            if type(version) is not int or version != 1:
                raise DocumentInputError(
                    "version must be the integer 1",
                    field="version",
                    reason="UNSUPPORTED_VERSION",
                )
            dry_run = self._document_options(options)
            compiled = compile_document(document, self.content_root)
        except DocumentInputError as exc:
            return exc.as_dict()

        common: dict[str, Any] = {
            "dry_run": dry_run,
            "render_plan": compiled.render_plan,
            "block_capabilities": compiled.block_capabilities,
            "composition_capabilities": compiled.composition_capabilities,
            "blockers": compiled.blockers,
            "blocked_dimensions": compiled.blocked_dimensions,
            "next_actions": compiled.next_actions,
            "publishable": compiled.publishable,
        }
        if dry_run:
            return {
                "ok": True,
                "status": "dry_run",
                "write_attempted": False,
                "runtime_calls": 0,
                "retry_safe": True,
                **common,
            }
        if not compiled.publishable:
            return {
                "ok": False,
                "status": "blocked_before_write",
                "write_attempted": False,
                "runtime_calls": 0,
                "retry_safe": True,
                "error": {
                    "code": "CAPABILITY_MISMATCH",
                    "message": "整篇内容含未验证、冻结或不支持的语义，未开始写入",
                    "details": {
                        "blockers": compiled.blockers,
                        "blocked_dimensions": compiled.blocked_dimensions,
                        "write_attempted": False,
                        "network_calls": 0,
                        "runtime_calls": 0,
                    },
                },
                **common,
            }

        block = compiled.render_plan["blocks"][0]
        try:
            adapter = ContentAdapter(self.content_root)
            plan = adapter.plan_from_draft(
                {
                    "version": 1,
                    "content_type": "text",
                    "text": block["text"],
                    "media": [],
                }
            )
            result = adapter.execute(self, plan)
        except ContentAdapterError as exc:
            result = exc.as_dict()

        if result.get("ok") is True:
            verified = result.get("verified") if isinstance(result.get("verified"), Mapping) else {}
            if verified.get("content") == block["text"]:
                return {
                    **result,
                    "status": "published_and_verified",
                    "write_attempted": True,
                    "runtime_calls": 1,
                    "retry_safe": False,
                    "verification": {
                        "status": "verified",
                        "properties": {
                            "text_exact": True,
                            "single_paragraph": True,
                        },
                    },
                    **common,
                }
            result = error_response(
                "VERIFY_FAILED",
                "发布后未能证明正文逐字匹配",
                write_attempted=True,
                network_calls=0,
                runtime_calls=1,
            )

        error = result.get("error") if isinstance(result.get("error"), Mapping) else {}
        details = dict(error.get("details") or {}) if isinstance(error, Mapping) else {}
        write_attempted = bool(details.get("write_attempted", False))
        details.update({"runtime_calls": 1, "write_attempted": write_attempted})
        return {
            **result,
            "ok": False,
            "status": "write_outcome_uncertain" if write_attempted else "runtime_rejected",
            "write_attempted": write_attempted,
            "runtime_calls": 1,
            "retry_safe": not write_attempted,
            **common,
        }

    def publish_image(self, text: str, image_path: str | os.PathLike[str]) -> dict[str, Any]:
        if not isinstance(text, str) or not text.strip():
            return error_response("INPUT_INVALID", "正文必须是非空字符串，且不会被自动改写")
        try:
            root = self.content_root.resolve(strict=True)
            path = Path(image_path).resolve(strict=False)
            if not path.is_relative_to(root):
                return error_response(
                    "INPUT_INVALID",
                    "图片路径必须位于服务端 content_root 内",
                    write_attempted=False,
                    network_calls=0,
                    runtime_calls=0,
                )
            if path.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
                return error_response(
                    "INPUT_INVALID",
                    "文件扩展名不是受支持的图片类型",
                    write_attempted=False,
                    network_calls=0,
                    runtime_calls=0,
                )
            if not path.is_file():
                return error_response(
                    "INPUT_INVALID",
                    "图片文件不存在",
                    write_attempted=False,
                    network_calls=0,
                    runtime_calls=0,
                )
        except (TypeError, ValueError, OSError):
            return error_response("INPUT_INVALID", "图片路径无效")
        try:
            result = self.runtime.publish_image(text, path)
            result.update({"capability": "image_publish", "capability_status": "verified"})
            return result
        except QZoneError as exc:
            return exc.as_dict()
        except Exception:
            return self._internal_error()

    def inspect_video_status(self, target_svid: str | None = None) -> dict[str, Any]:
        if target_svid is not None:
            import re

            if not isinstance(target_svid, str) or not re.fullmatch(r"\d+_[A-Za-z0-9]+", target_svid):
                return error_response("INPUT_INVALID", "target_svid 格式无效")
        try:
            result = self.runtime.inspect_video_chain(target_svid)
            result.update(
                {
                    "capability": "video_status_inspect",
                    "capability_status": "experimental_read_only",
                    "video_publish_status": "frozen",
                    "video_publish_error_code": "VIDEO_PUBLISH_FROZEN",
                    "video_publish_frozen": True,
                    "strict_pass": False,
                    "video_state": result.get("state", "OBSERVED_UNVERIFIED"),
                    "publish_allowed": False,
                }
            )
            return result
        except QZoneError as exc:
            details = dict(exc.details)
            details.setdefault("write_attempted", False)
            stage = str(details.get("stage") or "video_chain")
            response = error_response(exc.code, exc.message, **details)
            response.update(
                {
                    "capability": "video_status_inspect",
                    "capability_status": "experimental_read_only",
                    "video_publish_status": "frozen",
                    "video_publish_error_code": "VIDEO_PUBLISH_FROZEN",
                    "video_publish_frozen": True,
                    "strict_pass": False,
                    "video_state": "QUERY_BLOCKED",
                    "query_status": exc.code,
                    "publish_allowed": False,
                    "write_attempted": False,
                    "checked_stages": [stage],
                }
            )
            return response
        except Exception:
            response = self._internal_error()
            response.update(
                {
                    "video_publish_status": "frozen",
                    "video_publish_error_code": "VIDEO_PUBLISH_FROZEN",
                    "video_publish_frozen": True,
                    "strict_pass": False,
                    "video_state": "QUERY_BLOCKED",
                    "publish_allowed": False,
                    "write_attempted": False,
                }
            )
            return response

    def publish_video(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        """Always refuse before touching credentials or the network."""

        return error_response(
            "VIDEO_PUBLISH_FROZEN",
            "视频发布在当前证据和认证状态下保持冻结",
            gate="VIDEO_PUBLISH_FROZEN",
            state="FROZEN",
            write_attempted=False,
            network_calls=0,
            runtime_calls=0,
        )

