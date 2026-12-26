from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from qzone_mcp.errors import QZoneError
from qzone_mcp.runtime import QZoneRuntime, _raise_for_api_code
from qzone_mcp.service import QZoneService


CANARY = "SERVER_CANARY_DO_NOT_ECHO_7f93"


class Response:
    def __init__(
        self,
        status: int = 200,
        text: str = "",
        *,
        json_data: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status
        self.text = text
        self._json_data = json_data
        self.headers = headers or {}

    def json(self) -> dict[str, Any]:
        if self._json_data is None:
            return json.loads(self.text)
        return self._json_data


class Session:
    def __init__(self, *, get_responses: list[Response] | None = None, post_responses: list[Response] | None = None) -> None:
        self.get_responses = list(get_responses or [])
        self.post_responses = list(post_responses or [])
        self.calls: list[tuple[str, str]] = []

    def get(self, url: str, **_kwargs: Any) -> Response:
        self.calls.append(("GET", url))
        return self.get_responses.pop(0)

    def post(self, url: str, **_kwargs: Any) -> Response:
        self.calls.append(("POST", url))
        return self.post_responses.pop(0)

    def head(self, url: str, **_kwargs: Any) -> Response:
        self.calls.append(("HEAD", url))
        return Response(200, headers={"Content-Type": "video/mp4", "Content-Length": "1701"})


def jsonp(payload: dict[str, Any]) -> str:
    return "_preloadCallback(" + json.dumps(payload, ensure_ascii=False) + ")"


def publish_ok() -> Response:
    return Response(200, 'frameElement.callback({"code":0,"feedinfo":"fct_1_311_0_1"});')


class TestRuntimeNoRetryAndRedaction:
    def test_publish_text_has_one_post_and_verifies_new_tid(self) -> None:
        before = {"code": 0, "msglist": [{"tid": "old-tid-0001", "content": "same"}]}
        after = {
            "code": 0,
            "msglist": [
                {"tid": "new-tid-0002", "content": "same", "created_time": 2, "secret": 0, "pic": []},
                {"tid": "old-tid-0001", "content": "same", "created_time": 1, "secret": 0, "pic": []},
            ],
        }
        session = Session(
            get_responses=[Response(200, jsonp(after))],
            post_responses=[publish_ok()],
        )

        class Runtime(QZoneRuntime):
            def _context_verified(self, *, num: int = 20):
                return session, "1234567890", {"skey": "not-returned"}, 123, before

        result = Runtime().publish_text("same")
        assert result["ok"] is True
        assert result["verified"]["tid"] == "new-tid-0002"
        assert [kind for kind, _ in session.calls] == ["POST", "GET"]

    def test_publish_bad_code_does_not_echo_response_and_never_retries(self) -> None:
        session = Session(
            post_responses=[Response(200, f"frameElement.callback({{\"code\":-1,\"msg\":\"{CANARY}\"}});")]
        )
        runtime = QZoneRuntime()
        try:
            runtime._publish_post(session, "9", 123, "hello")
        except QZoneError as exc:
            rendered = json.dumps(exc.as_dict(), ensure_ascii=False)
            assert exc.code == "API_PARAM_ERROR"
            assert exc.details["write_attempted"] is True
            assert CANARY not in rendered
        else:
            raise AssertionError("bad publish response was accepted")
        assert [kind for kind, _ in session.calls] == ["POST"]

    def test_publish_malformed_response_does_not_echo_body(self) -> None:
        session = Session(post_responses=[Response(200, "garbage " + CANARY)])
        try:
            QZoneRuntime()._publish_post(session, "9", 123, "hello")
        except QZoneError as exc:
            assert exc.code == "API_PARAM_ERROR"
            assert CANARY not in json.dumps(exc.as_dict(), ensure_ascii=False)
        else:
            raise AssertionError("malformed publish response was accepted")

    def test_verify_nonzero_does_not_echo_provider_message(self) -> None:
        session = Session(
            get_responses=[Response(200, jsonp({"code": -100, "message": CANARY}))]
        )
        try:
            QZoneRuntime()._verify_messages(session, "9", 123)
        except QZoneError as exc:
            assert exc.code == "API_PARAM_ERROR"
            assert CANARY not in json.dumps(exc.as_dict(), ensure_ascii=False)
        else:
            raise AssertionError("nonzero verification was accepted")

    def test_provider_minus_3000_is_auth_expired(self) -> None:
        try:
            _raise_for_api_code({"code": -3000, "message": CANARY}, operation="测试")
        except QZoneError as exc:
            assert exc.code == "AUTH_EXPIRED"
            assert exc.details == {"provider_code": -3000}
            assert CANARY not in json.dumps(exc.as_dict(), ensure_ascii=False)
        else:
            raise AssertionError("provider auth rejection was accepted")


class FailingRuntime:
    def inspect_video_chain(self, _target_svid: str | None) -> dict[str, Any]:
        raise QZoneError("AUTH_EXPIRED", "视频只读检查被服务端以认证错误拒绝", {"provider_code": -3000})


class SpyRuntime:
    def __init__(self) -> None:
        self.calls = 0

    def __getattr__(self, _name: str):
        def call(*_args: Any, **_kwargs: Any):
            self.calls += 1
            raise AssertionError("runtime must not be called")

        return call


class TestServiceBoundaries:
    def test_video_inspect_auth_block_never_claims_progress(self) -> None:
        result = QZoneService(FailingRuntime()).inspect_video_status()  # type: ignore[arg-type]
        assert result["ok"] is False
        assert result["error"]["code"] == "AUTH_EXPIRED"
        assert result["video_state"] == "QUERY_BLOCKED"
        assert result["video_publish_frozen"] is True
        assert result["publish_allowed"] is False
        assert result["write_attempted"] is False
        assert result["checked_stages"] == ["video_chain"]

    def test_public_album_http_500_is_inconclusive_and_not_an_auth_gate(self) -> None:
        class PublicAlbumRuntime:
            def inspect_video_chain(self, _target_svid: str | None = None):
                raise QZoneError(
                    "UPSTREAM_INCONCLUSIVE",
                    "公开相册只读检查未取得可靠响应",
                    {"http_status": 500, "stage": "public_album"},
                )

        result = QZoneService(PublicAlbumRuntime()).inspect_video_status()  # type: ignore[arg-type]
        assert result["ok"] is False
        assert result["error"]["code"] == "UPSTREAM_INCONCLUSIVE"
        assert result["error"]["details"]["http_status"] == 500
        assert result["video_state"] == "QUERY_BLOCKED"
        assert result["checked_stages"] == ["public_album"]
        assert result["video_publish_frozen"] is True
        assert result["publish_allowed"] is False
        assert result["write_attempted"] is False

    def test_video_publish_is_refused_before_runtime(self) -> None:
        spy = SpyRuntime()
        result = QZoneService(spy).publish_video("ignored", image_path="ignored")
        assert result["ok"] is False
        assert result["error"]["code"] == "VIDEO_PUBLISH_FROZEN"
        assert result["error"]["details"]["network_calls"] == 0
        assert result["error"]["details"]["write_attempted"] is False
        assert spy.calls == 0

    def test_input_validation_happens_before_runtime(self, tmp_path: Path) -> None:
        spy = SpyRuntime()
        service = QZoneService(spy)
        assert service.verify_post("  ")["error"]["code"] == "INPUT_INVALID"
        assert service.publish_text(" \n\t")["error"]["code"] == "INPUT_INVALID"
        assert service.publish_image("text", tmp_path / "missing.png")["error"]["code"] == "INPUT_INVALID"
        assert service.inspect_video_status("not-an-svid")["error"]["code"] == "INPUT_INVALID"
        scoped_root = tmp_path / "root"
        scoped_root.mkdir()
        outside = tmp_path / "outside.png"
        outside.write_bytes(b"x")
        video_like_image = scoped_root / "clip.mp4"
        video_like_image.write_bytes(b"v")
        scoped = QZoneService(spy, content_root=scoped_root)
        for rejected_path in (outside, video_like_image):
            rejected = scoped.publish_image("text", rejected_path)
            assert rejected["error"]["code"] == "INPUT_INVALID"
            assert rejected["error"]["details"]["runtime_calls"] == 0
        assert spy.calls == 0

    def test_capability_matrix_marks_video_frozen(self) -> None:
        result = QZoneService(FailingRuntime()).get_capabilities()  # type: ignore[arg-type]
        assert result["ok"] is True
        assert result["capabilities"]["text_publish"]["status"] == "verified"
        assert result["capabilities"]["image_publish"]["status"] == "verified"
        assert result["capabilities"]["video_publish"]["status"] == "frozen"
        assert result["capabilities"]["video_publish"]["tool"] is None
        assert result["capabilities"]["video_publish"]["state"] == "FROZEN"
        assert result["capabilities"]["video_evidence_verdict"]["rule"] == (
            "strict_same_candidate_conjunction"
        )
        rendered = json.dumps(result, ensure_ascii=False)
        assert "AUTH_BLOCKED" not in rendered
        assert "请先登录" not in rendered


def test_video_inspection_does_not_infer_missing_owner_from_session() -> None:
    feeds = {
        "code": 0,
        "data": {
            "vFeeds": [
                {
                    "id": {"cellid": "V50dfExample"},
                    "comm": {"appid": 4, "secret": 0},
                    "video": {"actionurl": "https://cdn.example/1075_target.f0.mp4"},
                }
            ]
        },
    }
    session = Session(
        get_responses=[
            Response(200, json.dumps({"code": 0, "data": {"albumListModeSort": []}})),
            Response(200, json.dumps(feeds)),
        ]
    )

    class Runtime(QZoneRuntime):
        def _context_verified(self, *, num: int = 20):
            return session, "1234567890", {}, 123, {"code": 0, "msglist": []}

    result = Runtime().inspect_video_chain("1075_target")
    candidate = result["candidate_summaries"][0]
    assert candidate["appid"] == 4
    assert candidate["owner_present"] is False
    assert candidate["mood_id"] == "V50dfExample"
    assert result["state"] == "OBSERVED_UNVERIFIED"
    assert result["strict_pass"] is False
    assert result["video_publish_frozen"] is True
    assert all(kind != "POST" for kind, _ in session.calls)


def test_album_summary_is_preserved_and_inconclusive_is_not_missing() -> None:
    albums = {
        "code": 0,
        "data": {
            "albumListModeSort": [
                {
                    "id": "V50dfLocked",
                    "name": "说说和日志相册",
                    "priv": 3,
                    "handset": 7,
                }
            ]
        },
    }
    runtime = QZoneRuntime()
    session = Session(get_responses=[Response(200, json.dumps(albums))])
    result = runtime._albums(session, "9", 123)
    assert result["state"] == "missing"
    assert result["albums"] == [
        {
            "id": "V50dfLocked",
            "name": "说说和日志相册",
            "priv": "3",
            "handset": "7",
            "locked_shuoshuo_album": True,
            "public_video_album": False,
        }
    ]

    failed = Session(get_responses=[Response(500, "")])
    try:
        runtime._albums(failed, "9", 123)
    except QZoneError as exc:
        assert exc.code == "UPSTREAM_INCONCLUSIVE"
        assert exc.details["http_status"] == 500
        assert exc.details["write_attempted"] is False
    else:
        raise AssertionError("HTTP 500 was incorrectly reported as an empty album list")


def test_public_album_is_candidate_not_automatic_qzonevideodirect() -> None:
    payload = {
        "code": 0,
        "data": {
            "albumListModeSort": [
                {"id": "A1", "name": "Some Public Album", "priv": 1, "handset": 0}
            ]
        },
    }
    result = QZoneRuntime()._albums(
        Session(get_responses=[Response(200, json.dumps(payload))]),
        "9",
        123,
    )
    assert result["state"] == "candidate_public_album_found"
    assert result["any_public_video_album_found"] is True
    assert result["specified_video_album_found"] is False

