"""Regression cases reproduced by the independent protocol audit."""

from __future__ import annotations

from qzone_mcp.protocol import evaluate_video_record


EXPECTED_UIN = "1234567890"
EXPECTED_SVID = "1075_targetvideo"
EXPECTED_CONTENT = "正文"
VIDEO_URL = f"https://cdn.example.test/{EXPECTED_SVID}.f0.mp4"


def _record() -> dict[str, object]:
    return {
        "appid": 311,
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


def _probe(**overrides: object) -> dict[str, object]:
    result: dict[str, object] = {
        "url": VIDEO_URL,
        "status": 200,
        "content_type": "video/mp4",
        "content_length": "1701",
    }
    result.update(overrides)
    return result


def _evaluate(record: dict[str, object], probe: dict[str, object] | None = None):
    return evaluate_video_record(
        record,
        probe or _probe(),
        expected_uin=EXPECTED_UIN,
        target_svid=EXPECTED_SVID,
        expected_content=EXPECTED_CONTENT,
        expected_size=1701,
    )


def test_nested_private_secret_and_denied_marker_fail_closed() -> None:
    record = _record()
    record.pop("secret")
    record["comm"] = {"secret": 1, "ugc_right": "1", "message": "主人设置保密"}
    assert _evaluate(record)["pass"] is False

    record["comm"]["secret"] = 0
    assert _evaluate(record)["pass"] is False


def test_fractional_appid_is_not_truncated_to_311() -> None:
    record = _record()
    record["appid"] = 311.9
    assert _evaluate(record)["pass"] is False


def test_video_mime_requires_exact_allowlisted_value() -> None:
    assert _evaluate(_record(), _probe(content_type="video/mp4-not-really"))["pass"] is False
    assert _evaluate(_record(), _probe(content_type="video/mp4"))["pass"] is True
