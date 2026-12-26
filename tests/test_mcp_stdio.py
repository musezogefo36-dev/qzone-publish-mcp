from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_UIN = "1234567890"
EXPECTED_SVID = "1075_targetvideo"
EXPECTED_CONTENT = "Codex 公开视频说说验收（测试片段，64×64/1秒）"
VIDEO_URL = f"https://cdn.example.test/{EXPECTED_SVID}.f0.mp4?token=CANARY"


def _video_arguments(*, appid: int = 311) -> dict:
    record = {
        "appid": appid,
        "tid": "0123456789abcdef01234567",
        "host_uin": EXPECTED_UIN,
        "content": EXPECTED_CONTENT,
        "secret": 0,
        "ugc_right": "1",
        "video_right": 0,
        "has_video": True,
        "svid": EXPECTED_SVID,
        "video_url": VIDEO_URL,
    }
    probe = {
        "url": VIDEO_URL,
        "status": 200,
        "content_type": "video/mp4",
        "content_length": "1701",
    }
    return {
        "candidates": [{"record": record, "media_probe": probe}],
        "expected_uin": EXPECTED_UIN,
        "target_svid": EXPECTED_SVID,
        "expected_content": EXPECTED_CONTENT,
        "expected_size": 1701,
    }


async def _with_session(test):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "qzone_mcp.server"],
        cwd=str(ROOT),
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            await test(session)


def test_real_stdio_lists_tools_and_calls_offline_capabilities() -> None:
    async def scenario(session: ClientSession) -> None:
        listed = await session.list_tools()
        assert all(
            tool.input_schema["additionalProperties"] is False
            for tool in listed.tools
        )
        names = {tool.name for tool in listed.tools}
        assert names == {
            "get_capabilities",
            "verify_video_evidence",
            "verify_post",
            "publish_content",
            "publish_text",
            "publish_image",
            "inspect_video_status",
        }
        assert "publish_video" not in names

        result = await session.call_tool("get_capabilities", {})
        content = result.structured_content
        assert content["ok"] is True
        assert content["capabilities"]["text_publish"]["status"] == "verified"
        assert content["capabilities"]["image_publish"]["status"] == "verified"
        assert content["capabilities"]["video_publish"]["status"] == "frozen"
        assert content["capabilities"]["video_publish"]["state"] == "FROZEN"
        assert content["capabilities"]["video_publish"]["error_code"] == "VIDEO_PUBLISH_FROZEN"
        assert content["security"]["credentials_returned"] is False
        assert content["security"]["derived_tokens_returned"] is False

    asyncio.run(_with_session(scenario))


def test_real_stdio_strict_video_evidence_has_honest_top_level_verdict() -> None:
    async def scenario(session: ClientSession) -> None:
        good = await session.call_tool("verify_video_evidence", _video_arguments())
        good_content = good.structured_content
        assert good_content["ok"] is True
        assert good_content["strict_pass"] is True
        assert good_content["strict_verdict"]["pass"] is True
        rendered_good = str(good_content)
        assert EXPECTED_UIN not in rendered_good
        assert EXPECTED_CONTENT not in rendered_good
        assert "CANARY" not in rendered_good

        appid4 = await session.call_tool(
            "verify_video_evidence",
            _video_arguments(appid=4),
        )
        appid4_content = appid4.structured_content
        assert appid4_content["ok"] is False
        assert appid4_content["strict_pass"] is False
        assert appid4_content["strict_verdict"]["pass"] is False
        assert appid4_content["error"]["code"] == "APPID4_ONLY"

        single_claim = _video_arguments()
        single_claim["candidates"][0]["record"] = {"public_appid311_confirmed": True}
        claim = await session.call_tool("verify_video_evidence", single_claim)
        claim_content = claim.structured_content
        assert claim_content["ok"] is False
        assert claim_content["strict_pass"] is False
        assert claim_content["error"]["code"] == "APPID311_REQUIRED"

    asyncio.run(_with_session(scenario))


def test_real_stdio_invalid_call_is_structured_and_local() -> None:
    async def scenario(session: ClientSession) -> None:
        result = await session.call_tool("publish_text", {"text": "   "})
        content = result.structured_content
        assert content["ok"] is False
        assert content["error"]["code"] == "INPUT_INVALID"
        assert content["error"]["details"]["reason"] == "EMPTY_TEXT"
        assert content["error"]["details"]["runtime_calls"] == 0

    asyncio.run(_with_session(scenario))

