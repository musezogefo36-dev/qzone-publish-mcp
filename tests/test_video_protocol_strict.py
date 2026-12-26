"""Fail-closed tests for the public appid=311 video evidence contract.

Every input is synthetic. These tests never load credentials or open a socket.
"""

from __future__ import annotations

from qzone_mcp.protocol import evaluate_video_record, verify_video_candidates


EXPECTED_UIN = "1234567890"
EXPECTED_SVID = "1075_targetvideo"
EXPECTED_CONTENT = "Codex 公开视频说说验收（测试片段，64×64/1秒）"
VIDEO_URL = f"https://cdn.example.test/{EXPECTED_SVID}.f0.mp4"


def record(**changes):
    value = {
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
    value.update(changes)
    return value


def probe(**changes):
    value = {
        "url": VIDEO_URL,
        "status": 200,
        "content_type": "video/mp4",
        "content_length": "1701",
    }
    value.update(changes)
    return value


def evaluate(value=None, media=None, **kwargs):
    return evaluate_video_record(
        record() if value is None else value,
        probe() if media is None else media,
        expected_uin=EXPECTED_UIN,
        target_svid=EXPECTED_SVID,
        expected_content=EXPECTED_CONTENT,
        expected_size=1701,
        **kwargs,
    )


def test_one_complete_same_candidate_passes_all_eight_gates():
    out = evaluate()
    assert out["pass"] is True
    assert out["verified"]["appid"] == 311
    assert out["verified"]["content_length"] == 1701
    assert out["verified"]["owner_matches"] is True
    assert out["verified"]["content_matches"] is True


def test_single_boolean_claim_can_never_pass():
    claimed = {"public_appid311_confirmed": True}
    out = evaluate(claimed)
    assert out["pass"] is False
    assert "verified" not in out

    minimal = {"appid": 311, "has_video": True}
    out = evaluate(minimal)
    assert out["pass"] is False
    assert "verified" not in out


def test_appid_and_true_mood_id_gates_are_explicit():
    assert evaluate(record(appid=4))["failure_code"] == "APPID4_ONLY"
    assert evaluate(record(appid=None))["failure_code"] == "APPID311_REQUIRED"
    dom = "fct_1234567890_311_0_1798000000_0_1"
    assert evaluate(record(tid=dom))["failure_code"] == "NO_REAL_MOOD_FID"
    assert evaluate(record(tid="V50dfZLD1saI2K1xVwZj1GRU5i3dtLMI"))["failure_code"] == "NO_REAL_MOOD_FID"
    assert evaluate(record(tid=None))["failure_code"] == "NO_REAL_MOOD_FID"


def test_has_video_and_svid_are_exact_not_substring_checks():
    assert evaluate(record(has_video=None))["failure_code"] == "VIDEO_FIELD_MISSING"
    assert evaluate(record(has_video=False))["failure_code"] == "VIDEO_FIELD_MISSING"
    assert evaluate(record(svid=f"x{EXPECTED_SVID}"))["failure_code"] == "SV_MISMATCH"
    assert evaluate(record(svid=f"{EXPECTED_SVID}x"))["failure_code"] == "SV_MISMATCH"
    assert evaluate(record(svid="1075_other"))["failure_code"] == "SV_MISMATCH"


def test_owner_content_and_visibility_are_fail_closed():
    assert evaluate(record(host_uin=None))["failure_code"] == "HOST_UIN_MISMATCH"
    assert evaluate(record(host_uin="1"))["failure_code"] == "HOST_UIN_MISMATCH"
    assert evaluate(record(content=EXPECTED_CONTENT + " "))["failure_code"] == "CONTENT_MISMATCH"
    assert evaluate(record(content=None))["failure_code"] == "CONTENT_MISMATCH"
    assert evaluate(record(secret=1))["failure_code"] == "PRIVATE_OR_DELETED_SHELL"
    assert evaluate(record(secret=None))["failure_code"] == "PRIVATE_OR_DELETED_SHELL"
    assert evaluate(record(secret=0, video_right=640))["failure_code"] == "PRIVATE_OR_DELETED_SHELL"


def test_head_status_mime_and_length_have_stable_codes():
    for status in (206, 302, 307, 500):
        assert evaluate(media=probe(status=status))["failure_code"] == "VIDEO_URL_UNREADABLE"
    assert evaluate(media=probe(content_type="text/html"))["failure_code"] == "VIDEO_URL_UNREADABLE"
    assert evaluate(media=probe(content_length=None))["failure_code"] == "VIDEO_SIZE_UNKNOWN"
    assert evaluate(media=probe(content_length="not-a-number"))["failure_code"] == "VIDEO_SIZE_MISMATCH"
    for length in ("1700", "1702"):
        assert evaluate(media=probe(content_length=length))["failure_code"] == "VIDEO_SIZE_MISMATCH"


def test_candidates_use_their_own_media_probe_and_never_stitch_evidence():
    failed_record = record(content="wrong", video_url="https://cdn.example.test/a.mp4")
    failed_probe = probe(url=failed_record["video_url"], status=206)
    good_record = record(tid="89abcdef0123456789abcdef")
    good_probe = probe()

    result = verify_video_candidates(
        [
            {"record": failed_record, "media_probe": failed_probe},
            {"record": good_record, "media_probe": good_probe},
        ],
        expected_uin=EXPECTED_UIN,
        target_svid=EXPECTED_SVID,
        expected_content=EXPECTED_CONTENT,
        expected_size=1701,
    )
    assert result["pass"] is True
    assert result["verified"]["mood_id"] == good_record["tid"]

    # A caller-provided global probe must not be reused for several raw records.
    partial_one = record(content="wrong")
    partial_two = record(host_uin="other")
    result = verify_video_candidates(
        [partial_one, partial_two],
        probe(),
        expected_uin=EXPECTED_UIN,
        target_svid=EXPECTED_SVID,
        expected_content=EXPECTED_CONTENT,
        expected_size=1701,
    )
    assert result["pass"] is False
    assert result["failure_code"] == "MEDIA_PROBE_NOT_BOUND"
    assert "verified" not in result


def test_probe_for_another_candidate_url_cannot_be_borrowed():
    out = evaluate(record(video_url="https://cdn.example.test/other.mp4"))
    assert out["pass"] is False
    assert out["failure_code"] == "VIDEO_URL_UNREADABLE"


def test_failure_response_does_not_echo_expected_uin_content_or_raw_url():
    out = evaluate(record(secret=0, video_right=640), media=probe(url=VIDEO_URL + "?secret=canary"))
    rendered = str(out)
    assert EXPECTED_UIN not in rendered
    assert EXPECTED_CONTENT not in rendered
    assert "canary" not in rendered
