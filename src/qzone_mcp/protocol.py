"""Pure, offline contract checks. No credentials or network access here.

The video verdict is intentionally conservative: every piece of evidence must
belong to the same candidate record. A candidate found by a permissive scan is
not a verified public ``appid=311`` video mood.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any


DOM_MOOD_ID_RE = re.compile(r"^fct_", re.IGNORECASE)
ALBUM_RESOURCE_ID_RE = re.compile(r"^V[0-9A-Za-z]+$")
SVID_VALUE_RE = re.compile(r"^\d+_[A-Za-z0-9]+$")
SVID_IN_TEXT_RE = re.compile(r"(?<![A-Za-z0-9_])(\d+_[A-Za-z0-9]+)(?![A-Za-z0-9_])")

PUBLIC_RIGHT_VALUES = {
    "1",
    "public",
    "all",
    "everyone",
    "all_visible",
    "all-visible",
}
CLEAR_SECRET_VALUES = {0, False, "0", "false", "no", "n", "off"}
# Only 0 has evidence of being non-restrictive. Other bit values are not
# assumed public merely because ugc_right=1 is public.
VIDEO_RIGHT_PUBLIC_VALUES = {"0"}
ALLOWED_VIDEO_MIME_TYPES = frozenset({"video/mp4", "video/webm", "video/quicktime"})
DENIED_MARKERS = ("主人设置保密", "没有访问操作权限", "access denied")

TRUTHY_FLAGS = {True, 1, "1", "true", "yes", "y", "on"}
FALSY_FLAGS = {False, 0, "0", "false", "no", "n", "off"}


def _get(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _nested(mapping: Mapping[str, Any], container: str, *keys: str) -> Any:
    nested = mapping.get(container)
    if isinstance(nested, Mapping):
        return _get(nested, *keys)
    return None


def _appid(record: Mapping[str, Any]) -> int | None:
    value = _get(record, "appid", "appId")
    if value is None:
        value = _nested(record, "comm", "appid", "appId")
    if value is None:
        value = _nested(record, "video", "appid", "appId")
    if value is None:
        return None
    # JSON numbers such as 311.9 must never be truncated into the required
    # integer appid. Accept an actual integer (excluding bool) or an exact
    # canonical string spelling only.
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip() in {"4", "311"}:
        return int(value.strip())
    return None


def _host_uin(record: Mapping[str, Any]) -> str | None:
    value = _get(record, "host_uin", "hostuin", "uin")
    if value is None:
        value = _nested(record, "comm", "host_uin", "hostuin", "uin")
    if value is None:
        value = _nested(record, "user", "uin")
    if value is None or str(value).strip() == "":
        return None
    return str(value).strip().lstrip("o")


def _has_video(record: Mapping[str, Any]) -> bool:
    """Require an explicit affirmative has_video flag.

    A non-empty ``video`` object may drive candidate discovery, but it is not
    proof by itself that the candidate represents a video mood.
    """

    observed: list[bool] = []
    for source in (record, record.get("comm"), record.get("video")):
        if isinstance(source, Mapping) and "has_video" in source:
            value = source.get("has_video")
            normalized = value.lower() if isinstance(value, str) else value
            observed.append(normalized in TRUTHY_FLAGS and normalized not in FALSY_FLAGS)
    return bool(observed) and all(observed)


def _mood_id_values(record: Mapping[str, Any]) -> list[str]:
    values: list[str] = []
    for key in ("tid", "fid"):
        if key in record and record[key] is not None:
            values.append(str(record[key]).strip())
    for container in ("comm", "id"):
        nested = record.get(container)
        if isinstance(nested, Mapping):
            for key in ("tid", "fid", "cellid"):
                if key in nested and nested[key] is not None:
                    values.append(str(nested[key]).strip())
    return values


def _real_mood_id(record: Mapping[str, Any]) -> str | None:
    values = _mood_id_values(record)
    if not values or any(not value for value in values):
        return None
    if any(DOM_MOOD_ID_RE.search(value) for value in values):
        return None
    if any(ALBUM_RESOURCE_ID_RE.fullmatch(value) for value in values):
        return None
    unique = set(values)
    if len(unique) != 1:
        return None
    return next(iter(unique))


def _parse_svids_from_text(value: str) -> Iterable[str]:
    for match in SVID_IN_TEXT_RE.finditer(value):
        candidate = match.group(1)
        if SVID_VALUE_RE.fullmatch(candidate):
            yield candidate


def _iter_svid_values(value: Any, *, key: str | None = None) -> Iterable[str]:
    if isinstance(value, Mapping):
        for child_key, child in value.items():
            yield from _iter_svid_values(child, key=str(child_key))
        return
    if isinstance(value, list):
        for child in value:
            yield from _iter_svid_values(child, key=key)
        return
    if not isinstance(value, str) or key is None:
        return

    lowered = key.lower()
    explicit_keys = {"svid", "s_vid", "video_svid", "vid"}
    structured_keys = {
        "url",
        "actionurl",
        "playurl",
        "downloadurl",
        "origin_url",
        "richval",
    }
    if lowered in explicit_keys:
        stripped = value.strip()
        if SVID_VALUE_RE.fullmatch(stripped):
            yield stripped
        else:
            # Preserve an invalid explicit value as a mismatch. Searching it for
            # a target substring would turn prefix-plus-target into a false pass.
            yield stripped
    elif lowered in structured_keys:
        yield from _parse_svids_from_text(value)


def extract_svids(record: Mapping[str, Any]) -> set[str]:
    return set(_iter_svid_values(record))


def _video_urls(record: Mapping[str, Any]) -> set[str]:
    urls: set[str] = set()
    for key in ("video_url", "actionurl", "playurl", "downloadurl", "url"):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            urls.add(value.strip())
    for container in ("video", "comm"):
        nested = record.get(container)
        if not isinstance(nested, Mapping):
            continue
        for key in ("video_url", "actionurl", "playurl", "downloadurl", "url"):
            value = nested.get(key)
            if isinstance(value, str) and value.strip():
                urls.add(value.strip())
    return urls


def _public_visibility(record: Mapping[str, Any]) -> bool:
    containers = [
        source
        for source in (record, record.get("comm"), record.get("video"))
        if isinstance(source, Mapping)
    ]
    for source in containers:
        for message_key in ("message", "msg"):
            message = str(source.get(message_key) or "").lower()
            if any(marker.lower() in message for marker in DENIED_MARKERS):
                return False

    secret_public = False
    secret_seen = False
    for source in containers:
        if "secret" not in source:
            continue
        secret_seen = True
        secret_value = source.get("secret")
        normalized_secret = (
            secret_value.strip().lower()
            if isinstance(secret_value, str)
            else secret_value
        )
        if normalized_secret not in CLEAR_SECRET_VALUES:
            return False
        secret_public = True
    if secret_seen and not secret_public:
        return False

    ugc_rights: list[Any] = []
    video_right_values: list[Any] = []
    for source in (record, record.get("comm"), record.get("video")):
        if not isinstance(source, Mapping):
            continue
        for key in ("ugc_right",):
            if key not in source or source[key] is None:
                continue
            value = source[key]
            if str(value).strip().lower() not in PUBLIC_RIGHT_VALUES:
                return False
            ugc_rights.append(value)
        if "video_right" in source and source["video_right"] is not None:
            video_right_values.append(source["video_right"])

    # video_right is an independent bitmask. It must be explicitly observed as
    # zero; missing/1/640/unknown values are all fail-closed. A zero is only a
    # restriction gate and never supplies the affirmative public signal alone.
    if not video_right_values:
        return False
    if any(str(value).strip().lower() not in VIDEO_RIGHT_PUBLIC_VALUES for value in video_right_values):
        return False

    return secret_public or bool(ugc_rights)


def _content(record: Mapping[str, Any]) -> str | None:
    value = _get(record, "content", "con")
    if value is None:
        value = _nested(record, "comm", "content", "con")
    return None if value is None else str(value)


def _probe_valid(
    record: Mapping[str, Any],
    media_probe: Mapping[str, Any] | None,
    *,
    expected_mime: str,
    expected_size: int,
) -> tuple[str | None, str | None]:
    if not isinstance(media_probe, Mapping):
        return "VIDEO_URL_UNREADABLE", "missing_media_probe"

    probe_url = str(media_probe.get("url") or "").strip()
    if not probe_url or probe_url not in _video_urls(record):
        return "VIDEO_URL_UNREADABLE", "media_probe_not_bound_to_candidate_url"

    try:
        status = int(media_probe.get("status"))
    except (TypeError, ValueError):
        status = 0
    if status != 200:
        return "VIDEO_URL_UNREADABLE", "http_status_not_200"

    actual_mime = str(media_probe.get("content_type") or "").strip().lower()
    wanted_mime = expected_mime.strip().lower()
    if (
        wanted_mime not in ALLOWED_VIDEO_MIME_TYPES
        or actual_mime not in ALLOWED_VIDEO_MIME_TYPES
        or actual_mime != wanted_mime
    ):
        return "VIDEO_URL_UNREADABLE", "content_type_mismatch"

    raw_length = media_probe.get("content_length")
    if raw_length is None or str(raw_length).strip() == "":
        return "VIDEO_SIZE_UNKNOWN", "content_length_unknown"
    try:
        actual_size = int(raw_length)
    except (TypeError, ValueError):
        return "VIDEO_SIZE_MISMATCH", "content_length_invalid"
    if expected_size <= 0:
        return "VIDEO_URL_UNREADABLE", "expected_size_invalid"
    if actual_size != expected_size:
        return "VIDEO_SIZE_MISMATCH", "content_length_mismatch"
    return None, None


def _safe_url(url: str) -> str:
    """Return scheme, host and path only; query strings may contain signatures."""

    from urllib.parse import urlsplit

    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return "[redacted-url]"
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def evaluate_video_record(
    record: Mapping[str, Any],
    media_probe: Mapping[str, Any] | None,
    *,
    expected_uin: str,
    target_svid: str,
    expected_content: str,
    expected_mime: str = "video/mp4",
    expected_size: int,
) -> dict[str, Any]:
    """Evaluate one candidate using a fail-closed conjunction.

    ``media_probe`` must carry the URL it probed. It must exactly match one of
    the candidate's explicit video URLs, preventing evidence stitching from
    another feed item. Only ``pass=True`` is a final verdict.
    """

    expected_owner = str(expected_uin).strip().lstrip("o")
    expected_svid = str(target_svid).strip()
    if (
        not expected_owner
        or not SVID_VALUE_RE.fullmatch(expected_svid)
        or expected_content == ""
        or expected_size <= 0
    ):
        return {
            "pass": False,
            "failure_code": "API_PARAM_ERROR",
            "failure_codes": ["API_PARAM_ERROR"],
        }

    appid = _appid(record)
    if appid != 311:
        code = "APPID4_ONLY" if appid == 4 else "APPID311_REQUIRED"
        return {"pass": False, "failure_code": code, "failure_codes": [code]}

    failures: list[str] = []
    media_failure: str | None = None

    if not _has_video(record):
        failures.append("VIDEO_FIELD_MISSING")
    if _host_uin(record) != expected_owner:
        failures.append("HOST_UIN_MISMATCH")
    if _real_mood_id(record) is None:
        failures.append("NO_REAL_MOOD_FID")
    if _content(record) != expected_content:
        failures.append("CONTENT_MISMATCH")
    if not _public_visibility(record):
        failures.append("PRIVATE_OR_DELETED_SHELL")

    svids = extract_svids(record)
    if not svids:
        failures.append("VIDEO_FIELD_MISSING")
    elif svids != {expected_svid}:
        failures.append("SV_MISMATCH")

    probe_failure_code, probe_reason = _probe_valid(
        record,
        media_probe,
        expected_mime=expected_mime,
        expected_size=expected_size,
    )
    if probe_failure_code:
        failures.append(probe_failure_code)
        media_failure = probe_reason

    if failures:
        return {
            "pass": False,
            "failure_code": failures[0],
            "failure_codes": failures,
            **({"media_failure": media_failure} if media_failure else {}),
        }

    return {
        "pass": True,
        "failure_code": None,
        "failure_codes": [],
        "verified": {
            "appid": 311,
            "mood_id": _real_mood_id(record),
            "owner_matches": True,
            "content_matches": True,
            "public": True,
            "has_video": True,
            "sVid": expected_svid,
            "content_type": expected_mime,
            "content_length": expected_size,
            "video_url": _safe_url(str((media_probe or {}).get("url")).strip()),
        },
    }


def verify_video_candidates(
    candidates: list[Mapping[str, Any]],
    media_probe: Mapping[str, Any] | None = None,
    *,
    expected_uin: str,
    target_svid: str,
    expected_content: str,
    expected_mime: str = "video/mp4",
    expected_size: int,
) -> dict[str, Any]:
    """Return PASS only when one candidate satisfies every requirement."""

    if not candidates:
        return {
            "pass": False,
            "failure_code": "APPID311_NOT_FOUND",
            "failure_codes": ["APPID311_NOT_FOUND"],
        }

    results: list[dict[str, Any]] = []
    multiple = len(candidates) > 1
    for candidate in candidates:
        candidate_record = (
            candidate.get("record")
            if isinstance(candidate.get("record"), Mapping)
            else None
        )
        if candidate_record is not None:
            record = candidate_record
            candidate_probe = candidate.get("media_probe")
        else:
            record = candidate
            # One global probe is only unambiguous for a single raw candidate.
            candidate_probe = None if multiple else media_probe

        if candidate_probe is None:
            code = (
                "MEDIA_PROBE_NOT_BOUND"
                if multiple or media_probe is not None
                else "VIDEO_URL_UNREADABLE"
            )
            results.append(
                {
                    "pass": False,
                    "failure_code": code,
                    "failure_codes": [code],
                    "media_failure": "missing_per_candidate_media_probe",
                }
            )
            continue

        results.append(
            evaluate_video_record(
                record,
                candidate_probe,
                expected_uin=expected_uin,
                target_svid=target_svid,
                expected_content=expected_content,
                expected_mime=expected_mime,
                expected_size=expected_size,
            )
        )
    for result in results:
        if result["pass"]:
            return {
                "pass": True,
                "failure_code": None,
                "failure_codes": [],
                "verified": result["verified"],
            }

    codes: list[str] = []
    for result in results:
        for code in result.get("failure_codes", []):
            if code not in codes:
                codes.append(code)
    primary = codes[0] if codes else "APPID311_NOT_FOUND"
    return {
        "pass": False,
        "failure_code": primary,
        "failure_codes": codes,
        "candidate_results": results,
    }
