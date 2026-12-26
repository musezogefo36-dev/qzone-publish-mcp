"""Offline, deterministic protocol and legacy-CLI safety tests.

Run with either::

    python3 -m unittest discover -s tests -v
    python3 -m pytest tests/test_qzone_offline.py -q

No test opens a socket or reads real credentials. All sessions and responses are
fakes. The strict video verdict is tested with synthetic evidence only.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "qzone_publish.py"
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from qzone_mcp import protocol as p  # noqa: E402


DOM_ID = "fct_1234567890_311_0_1798000001_0_1"
REAL_MOOD_ID = "0123456789abcdef01234567"
OWNER_UIN = "1234567890"
TARGET_SVID = "1075_testVideo123"
EXPECTED_CONTENT = "Codex 公开视频说说验收（测试片段，64×64/1秒）"
VIDEO_URL = f"https://cdn.example.invalid/{TARGET_SVID}.f0.mp4"
CANARY = "CANARY_SKEY_DO_NOT_LEAK_1234567890"

_spec = importlib.util.spec_from_file_location("qzone_publish", SCRIPT)
assert _spec and _spec.loader
q = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(q)


class FakeResp:
    def __init__(self, status=200, text="", json_data=None, headers=None):
        self.status_code = status
        self.text = text
        self._json = json_data
        self.headers = headers or {}

    def json(self):
        return self._json


class FakeSession:
    """Records every call. No socket is ever opened."""

    def __init__(self, get_resp=None, post_resp=None, head_resp=None):
        self.get_resp = get_resp
        self.post_resp = post_resp
        self.head_resp = head_resp
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(("GET", url))
        return self.get_resp

    def post(self, url, **kw):
        self.calls.append(("POST", url))
        return self.post_resp

    def head(self, url, **kw):
        self.calls.append(("HEAD", url))
        return self.head_resp

    def posts(self):
        return [c for c in self.calls if c[0] == "POST"]


def jsonp(payload):
    return "_preloadCallback(" + json.dumps(payload) + ")"


def valid_record() -> dict:
    return {
        "appid": 311,
        "has_video": True,
        "uin": OWNER_UIN,
        "tid": REAL_MOOD_ID,
        "content": EXPECTED_CONTENT,
        "secret": 0,
        "ugc_right": 1,
        "video_right": 0,
        "video": {"actionurl": VIDEO_URL},
    }


def valid_probe(url: str = VIDEO_URL) -> dict:
    return {
        "url": url,
        "status": 200,
        "content_type": "video/mp4",
        "content_length": "1701",
    }


def evaluate(record=None, probe=None, **overrides):
    kwargs = {
        "expected_uin": OWNER_UIN,
        "target_svid": TARGET_SVID,
        "expected_content": EXPECTED_CONTENT,
        "expected_mime": "video/mp4",
        "expected_size": 1701,
    }
    kwargs.update(overrides)
    return p.evaluate_video_record(
        valid_record() if record is None else record,
        valid_probe() if probe is None else probe,
        **kwargs,
    )


class TestCliHelp(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_help_exit0_and_surface(self):
        result = self.run_cli("--help")
        self.assertEqual(result.returncode, 0)
        for flag in (
            "--text",
            "--image",
            "--verify-only",
            "--tid",
            "--verify-video",
            "--inspect-video-chain",
        ):
            self.assertIn(flag, result.stdout)
        self.assertIsNone(re.search(r"(?<![\w-])--video(?![\w-])", result.stdout))
        self.assertNotIn("--allow-video-publish", result.stdout)

    def test_unknown_arg_exit2(self):
        self.assertEqual(self.run_cli("--bogus").returncode, 2)


class TestLegacyPureProtocol(unittest.TestCase):
    def test_g_tk_golden(self):
        self.assertEqual(q.g_tk(""), 5381)
        self.assertEqual(q.g_tk("a"), 177670)
        self.assertEqual(q.g_tk("abc"), 193485963)

    def test_jsonp_ok_and_bad(self):
        self.assertEqual(q._jsonp(jsonp({"code": 0}))["code"], 0)
        with self.assertRaises(q.QZoneError) as caught:
            q._jsonp("not-jsonp CANARY_SECRET")
        self.assertEqual(caught.exception.code, "API_PARAM_ERROR")
        self.assertNotIn("CANARY_SECRET", json.dumps(caught.exception.detail))

    def test_build_richval_and_missing_bo(self):
        data = {
            "albumid": "A",
            "lloc": "L",
            "sloc": "S",
            "type": "1",
            "height": "10",
            "width": "20",
            "url": "https://x/?bo=BO123&k=1",
        }
        self.assertEqual(
            q.build_richval(data),
            (",A,L,S,1,10,20,,10,20", "BO123"),
        )
        with self.assertRaises(q.QZoneError) as caught:
            q.build_richval({**data, "url": "https://x/no-bo"})
        self.assertEqual(caught.exception.code, "API_PARAM_ERROR")

    def test_find_tid(self):
        data = {"msglist": [{"tid": "t1"}]}
        self.assertEqual(q.find_tid(data, "t1"), {"tid": "t1"})
        self.assertIsNone(q.find_tid(data, "t2"))


class TestLegacyVideoCandidates(unittest.TestCase):
    def test_appid4_only_is_not_public_311(self):
        out = q.classify_video_verification(
            None,
            {"items": [{"appid": 4, "has_video": True, "cellid": "V1", "sVid": "1075_x"}]},
        )
        self.assertTrue(out["album_appid4_confirmed"])
        self.assertFalse(out["public_appid311_confirmed"])
        self.assertFalse(out["appid311_candidate_found"])

    def test_dom_id_msglist_is_not_public_or_candidate(self):
        out = q.classify_video_verification(
            {"msglist": [{"tid": DOM_ID, "video": {"x": 1}}]},
            {"items": []},
        )
        self.assertFalse(out["public_appid311_confirmed"])
        self.assertFalse(out["appid311_candidate_found"])

    def test_video_field_is_only_candidate_never_confirmed(self):
        out = q.classify_video_verification(
            {"msglist": [{"tid": REAL_MOOD_ID, "video": {"x": 1}}]},
            {"items": []},
        )
        self.assertFalse(out["public_appid311_confirmed"])
        self.assertTrue(out["appid311_candidate_found"])
        self.assertIn("只是候选", out["note"])

    def test_mobile_appid311_svid_filter_only_finds_candidate(self):
        feed = {
            "items": [
                {
                    "appid": 311,
                    "has_video": True,
                    "cellid": REAL_MOOD_ID,
                    "sVid": TARGET_SVID,
                }
            ]
        }
        out = q.classify_video_verification(None, feed, s_vid=TARGET_SVID)
        self.assertFalse(out["public_appid311_confirmed"])
        self.assertTrue(out["appid311_candidate_found"])

    def test_strict_shell_is_partial_only(self):
        base = {
            "appid": "311",
            "tid": REAL_MOOD_ID,
            "uin": OWNER_UIN,
            "content": EXPECTED_CONTENT,
            "secret": 0,
            "ugc_right": "1",
            "video_right": 0,
            "sVid": TARGET_SVID,
            "video": {"actionurl": VIDEO_URL},
        }
        kwargs = dict(fid=REAL_MOOD_ID, uin=OWNER_UIN, s_vid=TARGET_SVID, content=EXPECTED_CONTENT)
        out = q.strict_video_shell_check(base, **kwargs)
        self.assertTrue(out["shell_ok"])
        self.assertFalse(out["final_pass"])

        dom = q.strict_video_shell_check({**base, "tid": DOM_ID}, **{**kwargs, "fid": DOM_ID})
        self.assertEqual(dom["failure_code"], "NO_REAL_MOOD_FID")
        self.assertEqual(
            q.strict_video_shell_check({**base, "secret": 1}, **kwargs)["failure_code"],
            "PRIVATE_OR_DELETED_SHELL",
        )
        self.assertEqual(
            q.strict_video_shell_check({**base, "video_right": 640}, **kwargs)["failure_code"],
            "PRIVATE_OR_DELETED_SHELL",
        )
        self.assertEqual(
            q.strict_video_shell_check(base, **{**kwargs, "content": "other"})["failure_code"],
            "CONTENT_MISMATCH",
        )
        self.assertEqual(
            q.strict_video_shell_check({**base, "uin": "8"}, **kwargs)["failure_code"],
            "HOST_UIN_MISMATCH",
        )


class TestStrictVideoProtocol(unittest.TestCase):
    def assert_failure(self, result, code):
        self.assertFalse(result["pass"], result)
        self.assertIn(code, result["failure_codes"], result)

    def test_all_gates_present_is_only_positive(self):
        result = evaluate()
        self.assertTrue(result["pass"], result)
        self.assertEqual(result["verified"]["appid"], 311)
        self.assertEqual(result["verified"]["mood_id"], REAL_MOOD_ID)
        self.assertEqual(result["verified"]["sVid"], TARGET_SVID)
        self.assertEqual(result["verified"]["content_length"], 1701)

    def test_has_video_is_mandatory(self):
        record = valid_record()
        record.pop("has_video")
        self.assert_failure(evaluate(record=record), "VIDEO_FIELD_MISSING")

    def test_explicit_false_has_video_rejected(self):
        record = {**valid_record(), "has_video": False}
        self.assert_failure(evaluate(record=record), "VIDEO_FIELD_MISSING")

    def test_video_right_restriction_beats_public_secret(self):
        record = {**valid_record(), "video_right": 640}
        self.assert_failure(evaluate(record=record), "PRIVATE_OR_DELETED_SHELL")

    def test_nonzero_video_right_is_not_assumed_public(self):
        record = {**valid_record(), "video_right": 1}
        self.assert_failure(evaluate(record=record), "PRIVATE_OR_DELETED_SHELL")

    def test_video_right_zero_is_required_but_never_affirmative_alone(self):
        missing = valid_record()
        missing.pop("video_right")
        self.assert_failure(evaluate(record=missing), "PRIVATE_OR_DELETED_SHELL")

        for value in (1, 640, "unknown"):
            record = {**valid_record(), "video_right": value}
            self.assert_failure(evaluate(record=record), "PRIVATE_OR_DELETED_SHELL")

        zero_only = valid_record()
        zero_only.pop("secret")
        zero_only.pop("ugc_right")
        self.assert_failure(evaluate(record=zero_only), "PRIVATE_OR_DELETED_SHELL")

    def test_missing_public_signal_rejected(self):
        record = valid_record()
        record.pop("secret")
        record.pop("ugc_right")
        self.assert_failure(evaluate(record=record), "PRIVATE_OR_DELETED_SHELL")

    def test_album_cellid_v_prefix_is_not_real_mood_id(self):
        record = valid_record()
        record.pop("tid")
        record["id"] = {"cellid": "V50dfZLD1saI2K1xVwZj1GRU5i3dtLMI"}
        self.assert_failure(evaluate(record=record), "NO_REAL_MOOD_FID")

    def test_any_dom_fct_prefix_is_rejected(self):
        for dom in (DOM_ID, "fct_1_311_2_3_4_5", "fct_arbitrary"):
            record = {**valid_record(), "tid": dom}
            self.assert_failure(evaluate(record=record), "NO_REAL_MOOD_FID")

    def test_missing_and_wrong_appid_classes_are_distinct(self):
        missing = valid_record()
        missing.pop("appid")
        self.assertEqual(evaluate(record=missing)["failure_code"], "APPID311_REQUIRED")
        appid4 = {**valid_record(), "appid": 4}
        self.assertEqual(evaluate(record=appid4)["failure_code"], "APPID4_ONLY")

    def test_owner_missing_or_different_never_falls_back(self):
        missing = valid_record()
        missing.pop("uin")
        self.assert_failure(evaluate(record=missing), "HOST_UIN_MISMATCH")
        wrong = {**valid_record(), "uin": "8"}
        self.assert_failure(evaluate(record=wrong), "HOST_UIN_MISMATCH")

    def test_content_requires_exact_match_and_nonempty_expectation(self):
        record = {**valid_record(), "content": EXPECTED_CONTENT + " "}
        self.assert_failure(evaluate(record=record), "CONTENT_MISMATCH")
        self.assert_failure(evaluate(expected_content=""), "API_PARAM_ERROR")

    def test_svid_requires_structured_exact_match(self):
        unrelated = {**valid_record(), "video": {"actionurl": "https://cdn/1075_other.f0.mp4"}, "comment": TARGET_SVID}
        self.assert_failure(evaluate(record=unrelated), "SV_MISMATCH")

        missing = valid_record()
        missing["video"] = {}
        self.assert_failure(evaluate(record=missing), "VIDEO_FIELD_MISSING")

    def test_multiple_conflicting_svid_values_rejected(self):
        record = valid_record()
        record["svid"] = "1075_otherVideo"
        self.assert_failure(evaluate(record=record), "SV_MISMATCH")

    def test_probe_must_bind_to_candidate_exact_url(self):
        wrong_probe = valid_probe("https://cdn.example.invalid/1075_other.f0.mp4")
        result = evaluate(probe=wrong_probe)
        self.assert_failure(result, "VIDEO_URL_UNREADABLE")
        self.assertEqual(result["media_failure"], "media_probe_not_bound_to_candidate_url")

    def test_probe_http_mime_and_length_failures_never_pass(self):
        for probe, expected_code in (
            ({**valid_probe(), "status": 404}, "VIDEO_URL_UNREADABLE"),
            ({**valid_probe(), "content_type": "text/html"}, "VIDEO_URL_UNREADABLE"),
            ({**valid_probe(), "content_length": None}, "VIDEO_SIZE_UNKNOWN"),
            ({**valid_probe(), "content_length": "1700"}, "VIDEO_SIZE_MISMATCH"),
            ({**valid_probe(), "content_length": "not-a-number"}, "VIDEO_SIZE_MISMATCH"),
        ):
            self.assert_failure(evaluate(probe=probe), expected_code)

    def test_missing_probe_rejected(self):
        self.assert_failure(evaluate(probe={}), "VIDEO_URL_UNREADABLE")

    def test_candidate_evidence_cannot_be_stitched_across_records(self):
        candidate_a = valid_record()
        candidate_b = {
            **valid_record(),
            "appid": 4,
            "video": {"actionurl": VIDEO_URL},
        }
        result = p.verify_video_candidates(
            [candidate_a, candidate_b],
            valid_probe("https://other.invalid/1075_other.f0.mp4"),
            expected_uin=OWNER_UIN,
            target_svid=TARGET_SVID,
            expected_content=EXPECTED_CONTENT,
            expected_size=1701,
        )
        self.assertFalse(result["pass"])
        self.assertEqual(result["failure_code"], "MEDIA_PROBE_NOT_BOUND")

    def test_empty_candidates_are_not_found(self):
        result = p.verify_video_candidates(
            [],
            valid_probe(),
            expected_uin=OWNER_UIN,
            target_svid=TARGET_SVID,
            expected_content=EXPECTED_CONTENT,
            expected_size=1701,
        )
        self.assertFalse(result["pass"])
        self.assertEqual(result["failure_code"], "APPID311_NOT_FOUND")


class TestReadonlyAndRedaction(unittest.TestCase):
    def test_verify_get_only_and_error_codes(self):
        session = FakeSession(get_resp=FakeResp(200, jsonp({"code": 0, "msglist": []})))
        self.assertEqual(q.verify(session, "9", 123)["code"], 0)
        self.assertEqual(session.posts(), [])
        for status, payload, code in (
            (403, "", "RISK_QR_REQUIRED"),
            (200, jsonp({"code": -100, "message": "expired"}), "AUTH_EXPIRED"),
        ):
            session = FakeSession(get_resp=FakeResp(status, payload))
            with self.assertRaises(q.QZoneError) as caught:
                q.verify(session, "9", 123)
            self.assertEqual(caught.exception.code, code)
            self.assertEqual(session.posts(), [])

    def test_verify_nonzero_never_echoes_untrusted_message(self):
        session = FakeSession(
            get_resp=FakeResp(200, jsonp({"code": -100, "message": CANARY}))
        )
        with self.assertRaises(q.QZoneError) as caught:
            q.verify(session, "9", 123)
        self.assertEqual(caught.exception.code, "AUTH_EXPIRED")
        self.assertNotIn(CANARY, json.dumps(caught.exception.detail, ensure_ascii=False))

    def test_provider_minus_3000_is_static_auth_expired(self):
        session = FakeSession(
            get_resp=FakeResp(200, jsonp({"code": -3000, "message": CANARY}))
        )
        with self.assertRaises(q.QZoneError) as caught:
            q.verify(session, "9", 123)
        self.assertEqual(caught.exception.code, "AUTH_EXPIRED")
        self.assertEqual(str(caught.exception), "回查被服务端以认证错误拒绝")
        self.assertEqual(caught.exception.detail, {"provider_code": -3000})
        self.assertNotIn(CANARY, json.dumps(caught.exception.as_dict() if hasattr(caught.exception, "as_dict") else caught.exception.detail, ensure_ascii=False))

    def test_mobile_feeds_get_and_head_only(self):
        feed = {
            "code": 0,
            "data": {
                "vFeeds": [
                    {
                        "id": {"cellid": "V1"},
                        "comm": {"appid": 4, "time": 1},
                        "video": {"actionurl": "https://cdn/1075_abc.f0.mp4"},
                    },
                    {"id": {"cellid": "T1"}, "comm": {"appid": 1, "time": 2}},
                ]
            },
        }
        head = FakeResp(
            200,
            headers={"Content-Type": "video/mp4", "Content-Length": "1701"},
        )
        session = FakeSession(
            get_resp=FakeResp(200, json_data=feed),
            head_resp=head,
        )
        out = q.verify_mobile_feeds(session, "9", 123)
        self.assertEqual(out["items"][0]["sVid"], "1075_abc")
        self.assertFalse(out["items"][1]["has_video"])
        self.assertEqual(session.posts(), [])
        self.assertEqual(len([call for call in session.calls if call[0] == "HEAD"]), 1)

    def test_inspect_albums_http500_degrades_without_post(self):
        session = FakeSession(get_resp=FakeResp(500, ""))
        out = q.inspect_public_albums(session, "9", 123)
        self.assertFalse(out["has_public_video_album"])
        self.assertEqual(session.posts(), [])

    def test_cli_readonly_result_does_not_emit_derived_token_or_canary(self):
        cookies = [
            {"name": "p_skey", "value": CANARY, "domain": ".qzone.qq.com", "path": "/"},
            {"name": "skey", "value": CANARY, "domain": ".qq.com", "path": "/"},
        ]
        response = {
            "code": 0,
            "msglist": [],
            "data": {"vFeeds": []},
        }
        session = FakeSession(
            get_resp=FakeResp(
                200,
                text=jsonp(response),
                json_data=response,
            )
        )
        stdout = io.StringIO()
        with mock.patch.object(q, "load_cookies", return_value=(cookies, "9")), \
             mock.patch.object(q, "make_session", return_value=session), \
             mock.patch.object(sys, "argv", ["qzone_publish.py", "--verify-video"]), \
             contextlib.redirect_stdout(stdout):
            self.assertEqual(q.main(), 0)
        text = stdout.getvalue()
        self.assertNotIn(CANARY, text)
        self.assertNotIn("g_tk", text)
        self.assertIn('"video_public_appid311_confirmed": false', text)
        self.assertEqual(session.posts(), [])


class TestPublishBoundaries(unittest.TestCase):
    def test_publish_success_exactly_one_post(self):
        session = FakeSession(
            post_resp=FakeResp(
                200,
                'frameElement.callback({"code":0,"feedinfo":"fct_x"});',
            )
        )
        self.assertEqual(q.publish_post(session, "9", 123, "hello")["code"], 0)
        self.assertEqual(len(session.posts()), 1)

    def test_publish_http_and_code_errors_single_post(self):
        for response in (
            FakeResp(500, ""),
            FakeResp(200, 'frameElement.callback({"code":-1});'),
            FakeResp(200, "garbage-no-code"),
        ):
            session = FakeSession(post_resp=response)
            with self.assertRaises(q.QZoneError) as caught:
                q.publish_post(session, "9", 123, "hello")
            self.assertEqual(caught.exception.code, "API_PARAM_ERROR")
            self.assertEqual(len(session.posts()), 1)

    def test_publish_no_code_never_echoes_response_head(self):
        session = FakeSession(post_resp=FakeResp(200, "garbage " + CANARY))
        with self.assertRaises(q.QZoneError) as caught:
            q.publish_post(session, "9", 123, "hello")
        self.assertNotIn(CANARY, json.dumps(caught.exception.detail, ensure_ascii=False))


class TestVideoFrozen(unittest.TestCase):
    def test_frozen_constant(self):
        self.assertIs(q.VIDEO_PUBLISH_FROZEN, True)


if __name__ == "__main__":
    unittest.main()
