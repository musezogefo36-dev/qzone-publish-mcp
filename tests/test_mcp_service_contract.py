"""Offline service/runtime contract tests for MCP failure semantics."""

from __future__ import annotations

import json

import pytest

from qzone_mcp.errors import QZoneError
from qzone_mcp.runtime import QZoneRuntime
from qzone_mcp.service import QZoneService


EXPECTED_UIN = "1234567890"
EXPECTED_SVID = "1075_targetvideo"
EXPECTED_CONTENT = "Codex 公开视频说说验收（测试片段，64×64/1秒）"
VIDEO_URL = f"https://cdn.example.test/{EXPECTED_SVID}.f0.mp4?token=CANARY_QUERY_TOKEN"


def complete_candidate():
    record = {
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
    probe = {
        "url": VIDEO_URL,
        "status": 200,
        "content_type": "video/mp4",
        "content_length": "1701",
    }
    return record, probe


def test_service_reports_strict_failure_as_ok_false():
    service = QZoneService(runtime=object())
    record, probe = complete_candidate()
    record["appid"] = 4
    out = service.verify_video_evidence(
        [record],
        probe,
        expected_uin=EXPECTED_UIN,
        target_svid=EXPECTED_SVID,
        expected_content=EXPECTED_CONTENT,
        expected_size=1701,
    )
    assert out["ok"] is False
    assert out["strict_pass"] is False
    assert out["strict_verdict"]["pass"] is False
    assert out["error"]["code"] == "APPID4_ONLY"


def test_service_reports_complete_record_as_ok_true_without_echoing_inputs():
    service = QZoneService(runtime=object())
    record, probe = complete_candidate()
    out = service.verify_video_evidence(
        [record],
        probe,
        expected_uin=EXPECTED_UIN,
        target_svid=EXPECTED_SVID,
        expected_content=EXPECTED_CONTENT,
        expected_size=1701,
    )
    assert out["ok"] is True
    assert out["strict_pass"] is True
    rendered = json.dumps(out, ensure_ascii=False)
    assert EXPECTED_UIN not in rendered
    assert EXPECTED_CONTENT not in rendered
    assert "CANARY_QUERY_TOKEN" not in rendered


def test_frozen_video_publish_has_stable_error_code():
    out = QZoneService(runtime=object()).publish_video()
    assert out["ok"] is False
    assert out["error"]["code"] == "VIDEO_PUBLISH_FROZEN"
    assert out["error"]["details"]["gate"] == "VIDEO_PUBLISH_FROZEN"
    assert out["error"]["details"]["write_attempted"] is False
    assert out["error"]["details"]["network_calls"] == 0


class FakeResponse:
    def __init__(self, status=200, text="", payload=None, headers=None):
        self.status_code = status
        self.text = text
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, *, get_response=None, head_response=None):
        self.get_response = get_response
        self.head_response = head_response
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(("GET", url))
        return self.get_response

    def head(self, url, **kwargs):
        self.calls.append(("HEAD", url))
        return self.head_response


def test_runtime_auth_minus_3000_is_failure_and_stops_before_video_queries():
    session = FakeSession(
        get_response=FakeResponse(200, 'callback({"code":-3000,"message":"请先登录空间"})')
    )
    runtime = QZoneRuntime(session_factory=lambda: session)
    with pytest.raises(QZoneError) as caught:
        runtime._verify_messages(session, EXPECTED_UIN, 123)
    assert caught.value.code == "AUTH_EXPIRED"
    assert caught.value.details == {"provider_code": -3000}
    assert session.calls == [("GET", runtime.MSG_LIST_URL if hasattr(runtime, "MSG_LIST_URL") else "https://h5.qzone.qq.com/proxy/domain/taotao.qq.com/cgi-bin/emotion_cgi_msglist_v6")]


def test_runtime_http_500_is_inconclusive_not_an_empty_success():
    session = FakeSession(get_response=FakeResponse(500, ""))
    runtime = QZoneRuntime(session_factory=lambda: session)
    with pytest.raises(QZoneError) as caught:
        runtime._albums(session, EXPECTED_UIN, 123)
    assert caught.value.code == "UPSTREAM_INCONCLUSIVE"
    assert caught.value.details["http_status"] == 500
    assert caught.value.details["write_attempted"] is False

    with pytest.raises(QZoneError) as caught:
        runtime._mobile_feeds(session, EXPECTED_UIN, 123)
    assert caught.value.code == "UPSTREAM_INCONCLUSIVE"
    assert caught.value.details["http_status"] == 500


def test_runtime_inspect_retains_redacted_per_candidate_probe_facts(monkeypatch):
    feed = {
        "id": {"cellid": "0123456789abcdef01234567"},
        "tid": "0123456789abcdef01234567",
        "hostuin": EXPECTED_UIN,
        "content": EXPECTED_CONTENT,
        "has_video": False,
        "svid": EXPECTED_SVID,
        "comm": {
            "appid": 311,
            "hostuin": EXPECTED_UIN,
            "secret": 0,
            "ugc_right": "1",
        },
        "video": {
            "actionurl": VIDEO_URL,
            "video_right": 640,
        },
    }
    session = FakeSession(
        head_response=FakeResponse(
            200,
            headers={"Content-Type": "video/mp4", "Content-Length": "1701"},
        )
    )
    runtime = QZoneRuntime(session_factory=lambda: session)
    monkeypatch.setattr(runtime, "_context_verified", lambda num=20: (session, EXPECTED_UIN, {}, 123, {}))
    monkeypatch.setattr(runtime, "_albums", lambda *args: {"state": "missing", "album_count": 0})
    monkeypatch.setattr(
        runtime,
        "_mobile_feeds",
        lambda *args: {"code": 0, "data": {"vFeeds": [feed]}},
    )

    out = runtime.inspect_video_chain(EXPECTED_SVID)
    assert out["ok"] is True
    assert out["strict_pass"] is False
    assert out["video_publish_frozen"] is True
    assert out["state"] == "OBSERVED_UNVERIFIED"
    assert out["candidate_count"] == 1
    candidate = out["candidate_summaries"][0]
    assert candidate["appid"] == 311
    assert candidate["mood_id"] == "0123456789abcdef01234567"
    assert candidate["sVid"] == EXPECTED_SVID
    assert candidate["has_video"] is False
    assert candidate["media_probe"] == {
        "url": f"https://cdn.example.test/{EXPECTED_SVID}.f0.mp4",
        "status": 200,
        "content_type": "video/mp4",
        "content_length": "1701",
    }
    rendered = json.dumps(out, ensure_ascii=False)
    assert EXPECTED_UIN not in rendered
    assert "CANARY_QUERY_TOKEN" not in rendered
    assert "FROZEN_AUTH_BLOCKED" not in rendered


def test_service_auth_failure_is_not_count_zero_success():
    class FailingRuntime:
        def inspect_video_chain(self, target_svid=None):
            raise QZoneError(
                "AUTH_EXPIRED",
                "视频只读回查被服务端拒绝，请先登录空间",
                {"provider_code": -3000, "write_attempted": False},
            )

    out = QZoneService(runtime=FailingRuntime()).inspect_video_status(EXPECTED_SVID)
    assert out["ok"] is False
    assert out["error"]["code"] == "AUTH_EXPIRED"
    assert out["error"]["details"]["provider_code"] == -3000
    assert out["video_publish_frozen"] is True
    assert out["strict_pass"] is False
    assert out["video_state"] == "QUERY_BLOCKED"
    assert out["query_status"] == "AUTH_EXPIRED"
    assert "candidate_count" not in out
