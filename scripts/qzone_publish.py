#!/usr/bin/env python3
"""QQ 空间最小发布 CLI（首版可调用交付）。

输入：文字正文与可选图片路径。
输出：可回查 tid、图片字段与真实响应摘要（JSON）。
凭据：仅从本机 Chrome Default 的 v11 会话 Cookie 在内存解出，不写盘、不打印明文。

用法：
  python3 scripts/qzone_publish.py --text "正文" [--image path.png]
  python3 scripts/qzone_publish.py --verify-only --tid <tid>

红线：只发布明确传入的 --text；不发任何探测 POST；不手动打开 QQ 空间。
依赖：requests、cryptography；本机 GNOME keyring 中 Chrome Safe Storage 可读。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

import requests
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

CHROME_COOKIES = Path.home() / ".config/google-chrome/Default/Cookies"
SB_APP = Path.home() / ".local/share/ai-stealth-browser/app"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0 Safari/537.36"
MSG_LIST_URL = "https://h5.qzone.qq.com/proxy/domain/taotao.qq.com/cgi-bin/emotion_cgi_msglist_v6"
PUBLISH_URL = "https://user.qzone.qq.com/proxy/domain/taotao.qzone.qq.com/cgi-bin/emotion_cgi_publish_v6"
UPLOAD_URL = "https://up.qzone.qq.com/cgi-bin/upload/cgi_upload_image"
ALBUM_LIST_V3_URL = "https://user.qzone.qq.com/proxy/domain/photo.qzone.qq.com/cgi-bin/fcg_list_album_v3"
VIDEO_GET_DATA_URL = "https://user.qzone.qq.com/proxy/domain/taotao.qq.com/cgi-bin/video_get_data"
VIDEO_PUBLISH_FROZEN = True
REQUIRED = ("uin", "skey", "p_skey", "p_uin", "pt4_token")
DOM_FID_RE = re.compile(r"^fct_\d+_311_\d+_\d+_\d+_\d+$")
PUBLIC_VISIBILITY_RIGHT_VALUES = {"1", "public", "all", "everyone", "all_visible", "all-visible"}
PUBLIC_ALBUM_VIDEO_FALLBACKS = ("\u200b", "\u2060", "\u2800", "分享视频")


class QZoneError(RuntimeError):
    def __init__(self, code: str, message: str, detail: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.detail = detail or {}


def _keyring_chrome_secret() -> bytes:
    if str(SB_APP) not in sys.path:
        sys.path.insert(0, str(SB_APP))
    from stealth_browser.cookies_io import _chrome_secrets  # type: ignore

    secrets = _chrome_secrets()
    raw = secrets.get("Chrome Safe Storage")
    if not raw:
        raise QZoneError("AUTH_EXPIRED", "GNOME keyring 中无 Chrome Safe Storage")
    return raw


def load_cookies() -> tuple[list[dict[str, str]], str]:
    """解出内存中的主站 Cookie 并校验格式；任何明文都不落盘。"""
    if not CHROME_COOKIES.exists():
        raise QZoneError("AUTH_MISSING", f"未找到 {CHROME_COOKIES}")
    key = hashlib.pbkdf2_hmac("sha1", _keyring_chrome_secret(), b"saltysalt", 1, 16)
    with tempfile.TemporaryDirectory(prefix="qzone-cookie-", dir=Path.home()) as td:
        dst = Path(td) / "Cookies"
        shutil.copy2(CHROME_COOKIES, dst)
        for ext in ("-wal", "-shm"):
            if Path(str(CHROME_COOKIES) + ext).exists():
                shutil.copy2(str(CHROME_COOKIES) + ext, str(dst) + ext)
        con = sqlite3.connect(dst)
        try:
            rows = con.execute(
                "SELECT host_key, name, encrypted_value, path FROM cookies "
                "WHERE name IN ('uin','skey','p_skey','p_uin','pt4_token','RK','ptcz','media_p_skey','media_p_uin')"
            ).fetchall()
        finally:
            con.close()

    cookies: list[dict[str, str]] = []
    by_name: dict[str, str] = {}
    for host, name, enc, path in rows:
        b = bytes(enc)
        if not b.startswith(b"v11"):
            raise QZoneError("API_PARAM_ERROR", f"Cookie {name} 非 v11，先验口径未覆盖")
        dec = Cipher(algorithms.AES(key), modes.CBC(b" " * 16)).decryptor()
        pt = dec.update(b[3:]) + dec.finalize()
        pad = pt[-1]
        if 1 <= pad <= 16:
            pt = pt[:-pad]
        expected = hashlib.sha256(host.encode()).digest()
        if pt[:32] != expected:
            raise QZoneError("API_PARAM_ERROR", f"Cookie {name} host-hash 校验失败")
        value = pt[32:].decode("utf-8")
        cookies.append({"name": name, "value": value, "domain": host, "path": path or "/"})
        by_name[name] = value

    missing = [n for n in REQUIRED if n not in by_name]
    if missing:
        raise QZoneError("AUTH_MISSING", f"缺少主站会话 Cookie: {', '.join(missing)}")
    if len(by_name["skey"]) != 10 or len(by_name["p_skey"]) != 44:
        raise QZoneError("API_PARAM_ERROR", "skey/p_skey 长度不符合已验口径")
    uin = by_name["uin"].lstrip("o")
    if not uin.isdigit():
        raise QZoneError("API_PARAM_ERROR", "uin 不是数字")
    return cookies, uin


def g_tk(p_skey: str) -> int:
    h = 5381
    for ch in p_skey:
        h = ((h << 5) + h + ord(ch)) & 0xFFFFFFFF
    return h & 0x7FFFFFFF


def make_session(cookies: list[dict[str, str]]) -> requests.Session:
    s = requests.Session()
    for c in cookies:
        s.cookies.set(c["name"], c["value"], domain=c["domain"], path=c["path"])
    return s


def _jsonp(text: str) -> dict[str, Any]:
    start, end = text.find("("), text.rfind(")")
    if start < 0 or end <= start:
        # Never place an untrusted response body into an error detail.
        raise QZoneError("API_PARAM_ERROR", "响应不是预期 JSONP")
    return json.loads(text[start + 1:end])


def verify(s: requests.Session, uin: str, tk: int, num: int = 5) -> dict[str, Any]:
    r = s.get(
        MSG_LIST_URL,
        params={"uin": uin, "ftype": 0, "sort": 0, "pos": 0, "num": num,
                "replynum": 0, "g_tk": tk, "callback": "_preloadCallback",
                "code_ver": 1, "format": "jsonp"},
        headers={"Referer": f"https://user.qzone.qq.com/{uin}/", "User-Agent": UA},
        timeout=15,
    )
    if r.status_code != 200:
        raise QZoneError("RISK_QR_REQUIRED", f"回查 HTTP {r.status_code}", {"status": r.status_code})
    data = _jsonp(r.text)
    if data.get("code") != 0:
        provider_code = data.get("code")
        # Provider messages are untrusted response content and must not be echoed.
        message = "回查被服务端以认证错误拒绝" if provider_code == -3000 else "回查被服务端拒绝"
        raise QZoneError("AUTH_EXPIRED", message, {"provider_code": provider_code})
    return data


def strict_video_shell_check(
    detail: dict[str, Any], *, fid: str, uin: str, s_vid: str, content: str
) -> dict[str, Any]:
    """检查单个壳子的局部字段，**绝不产生最终视频 PASS**。

    完整同候选八门合取与同直链绑定由 qzone_mcp.protocol 负责；这里仅保留
    旧脚本的局部诊断，调用方不得把 ``shell_ok`` 当发布验收通过。
    """
    if not fid or not uin or not s_vid or not content:
        return {"shell_ok": False, "final_pass": False, "failure_code": "API_PARAM_ERROR"}
    if DOM_FID_RE.match(str(fid or "")) or DOM_FID_RE.match(str(detail.get("tid") or "")):
        return {"shell_ok": False, "final_pass": False, "failure_code": "NO_REAL_MOOD_FID"}
    if "appid" in detail and str(detail.get("appid")) != "311":
        return {"shell_ok": False, "final_pass": False, "failure_code": "APPID311_REQUIRED"}
    actual_uin = detail.get("hostuin", detail.get("uin"))
    if actual_uin is None or str(actual_uin).lstrip("o") != str(uin).lstrip("o"):
        return {"shell_ok": False, "final_pass": False, "failure_code": "HOST_UIN_MISMATCH"}
    explicit_svid = detail.get("sVid", detail.get("svid"))
    video = detail.get("video") if isinstance(detail.get("video"), dict) else {}
    url = str(video.get("actionurl") or detail.get("video_url") or "")
    m = re.search(r"(?<![A-Za-z0-9_])(\d+_[A-Za-z0-9]+)(?![A-Za-z0-9_])", url)
    parsed_svid = m.group(1) if m else None
    if (explicit_svid is not None and str(explicit_svid) != s_vid) or (
        explicit_svid is None and parsed_svid != s_vid
    ):
        return {"shell_ok": False, "final_pass": False, "failure_code": "SV_MISMATCH"}
    if str(detail.get("content") or "") != content:
        return {"shell_ok": False, "final_pass": False, "failure_code": "CONTENT_MISMATCH"}
    secret = detail.get("secret")
    secret_clear = secret is False or str(secret).lower() in {"0", "false", "no", "n", "off", ""}
    ugc_right = str(detail.get("ugc_right") or "")
    right = str(detail.get("right") or "")
    public_right = (ugc_right in PUBLIC_VISIBILITY_RIGHT_VALUES or right in PUBLIC_VISIBILITY_RIGHT_VALUES)
    msg = str(detail.get("message") or detail.get("msg") or "")
    denied = any(k in msg for k in ("主人设置保密", "没有访问操作权限", "access denied"))
    video_right = detail.get("video_right")
    # video_right is an independent bitmask. Only 0 has evidence of being
    # unrestricted; never copy ugc_right=1 semantics onto it.
    video_right_ok = video_right is not None and str(video_right) == "0"
    if not (secret_clear and public_right and video_right_ok and not denied):
        return {"shell_ok": False, "final_pass": False, "failure_code": "PRIVATE_OR_DELETED_SHELL"}
    return {"shell_ok": True, "final_pass": False, "failure_code": None,
            "ugc_right": ugc_right, "right": right, "secret": secret}


def find_tid(data: dict[str, Any], tid: str) -> dict[str, Any] | None:
    for m in data.get("msglist") or []:
        if m.get("tid") == tid:
            return m
    return None


def verify_mobile_feeds(s: requests.Session, uin: str, tk: int, refresh_type: int = 2) -> dict[str, Any]:
    """只读读 mobile get_feeds，用于识别 appid=4 相册视频资源与 appid=311 说说。

    不打印或导出任何凭据；仅返回脱敏摘要与视频直链 HEAD 结果。
    """
    r = s.get(
        "https://mobile.qzone.qq.com/get_feeds",
        params={"hostuin": uin, "res_type": 2, "refresh_type": refresh_type,
                "format": "json", "g_tk": tk},
        headers={"Referer": f"https://user.qzone.qq.com/{uin}/", "User-Agent": UA},
        timeout=15,
    )
    if r.status_code != 200:
        raise QZoneError("API_PARAM_ERROR", f"mobile get_feeds HTTP {r.status_code}", {"status": r.status_code})
    root = r.json()
    if root.get("code") != 0:
        raise QZoneError("AUTH_EXPIRED", "mobile get_feeds 返回非 0", {"code": root.get("code")})
    feeds = (root.get("data") or {}).get("vFeeds") or []
    items = []
    for f in feeds:
        comm = f.get("comm") or {}
        v = f.get("video") or {}
        item = {
            "cellid": (f.get("id") or {}).get("cellid"),
            "appid": comm.get("appid"),
            "time": comm.get("time"),
            "has_video": bool(v),
        }
        if v:
            url = v.get("actionurl", "")
            item["video_url"] = url
            m = re.search(r"(\d+_[A-Za-z0-9]+)\.f0\.mp4", url)
            item["sVid"] = m.group(1) if m else None
            try:
                h = s.head(url, timeout=12, allow_redirects=True)
                item["head"] = {"status": h.status_code,
                                "content_type": h.headers.get("Content-Type"),
                                "content_length": h.headers.get("Content-Length")}
            except Exception as e:
                item["head_error"] = f"{type(e).__name__}: {e}"
        items.append(item)
    return {"code": root.get("code"), "count": len(feeds), "items": items}


def classify_video_verification(
    msglist: dict[str, Any] | None, mobile_feeds: dict[str, Any] | None, s_vid: str | None = None
) -> dict[str, Any]:
    """只读发现视频资源与 appid=311 **候选**，绝不返回最终严格 PASS。

    appid=4 相册视频资源不等于 appid=311 公开视频说说；只有 msglist_v6
    中出现含 video 字段或 mobile get_feeds 中出现 appid=311 且 has_video=True，
    也只能得到候选。最终同候选严格合取由 qzone_mcp.protocol 执行。
    """
    msgs = (msglist or {}).get("msglist") or []
    msg_video_candidates = [
        {"source": "msglist_v6", "tid": m.get("tid")}
        for m in msgs
        if m.get("video") and m.get("tid") and not DOM_FID_RE.match(str(m.get("tid") or ""))
    ]
    items = (mobile_feeds or {}).get("items") or []
    album_items = [i for i in items if i.get("appid") == 4 and i.get("has_video")
                   and not DOM_FID_RE.match(str(i.get("cellid") or ""))]
    candidate_items = [i for i in items if i.get("appid") == 311 and i.get("has_video")
                       and i.get("cellid") and not DOM_FID_RE.match(str(i.get("cellid") or ""))]
    if s_vid:
        album_items = [i for i in album_items if i.get("sVid") == s_vid]
        candidate_items = [i for i in candidate_items if i.get("sVid") == s_vid]
    return {
        "album_appid4_confirmed": bool(album_items),
        # Candidate discovery is deliberately never a final confirmation.
        "public_appid311_confirmed": False,
        "appid311_candidate_found": bool(candidate_items or msg_video_candidates),
        "album_items": album_items,
        "candidate_items": candidate_items,
        "msglist_video_candidates": msg_video_candidates,
        "note": "上述 appid=311 项只是候选；appid=4、单字段命中与 DOM id 均不能冒充最终 PASS",
    }


def publish_post(
    s: requests.Session, uin: str, tk: int, content: str,
    richtype: Any = "", richval: str = "", pic_bo: str = "", richflag: int | None = None,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "syn_tweet_verson": 1,
        "paramstr": 1,
        "pic_template": "",
        "richtype": richtype,
        "richval": richval,
        "hostuin": int(uin),
        "who": 1,
        "con": content,
        "feedversion": 1,
        "ver": 1,
        "ugc_right": 1,
        "to_sign": 0,
        "code_version": 1,
        "format": "fs",
        "qzreferrer": f"https://user.qzone.qq.com/{uin}",
    }
    if richflag is not None:
        params["pic_bo"] = pic_bo
        params["richflag"] = richflag
    r = s.post(
        PUBLISH_URL,
        params={"g_tk": tk},
        data=params,
        headers={"Referer": f"https://user.qzone.qq.com/{uin}/", "Origin": "https://user.qzone.qq.com", "User-Agent": UA},
        timeout=20,
    )
    if r.status_code != 200:
        raise QZoneError("API_PARAM_ERROR", f"发布 HTTP {r.status_code}", {"status": r.status_code})
    m = re.search(r"frameElement\.callback\((\{.*\})\);?", r.text, re.S)
    data = json.loads(m.group(1)) if m else {}
    if data.get("code") not in (0, None):
        raise QZoneError("API_PARAM_ERROR", "发布返回错误", {"code": data.get("code")})
    if data.get("code") is None:
        raise QZoneError("API_PARAM_ERROR", "发布响应无 code", {})
    return data


def upload_image(s: requests.Session, uin: str, tk: int, image_path: Path, cookies: dict[str, str]) -> dict[str, Any]:
    from PIL import Image  # 仅在带图片时需要

    buf = io.BytesIO()
    with Image.open(image_path) as im:
        im.convert("RGB").save(buf, format="PNG")
    png = buf.getvalue()
    url = f"{UPLOAD_URL}?g_tk={tk}"
    params = {
        "filename": "filename",
        "zzpanelkey": "",
        "uploadtype": "1",
        "albumtype": "7",
        "exttype": "0",
        "skey": cookies["skey"],
        "zzpaneluin": str(uin),
        "p_uin": str(uin),
        "uin": str(uin),
        "p_skey": cookies["p_skey"],
        "output_type": "json",
        "qzonetoken": "",
        "refer": "shuoshuo",
        "charset": "utf-8",
        "output_charset": "utf-8",
        "upload_hd": "1",
        "hd_width": "2048",
        "hd_height": "10000",
        "hd_quality": "96",
        "backUrls": "http://upbak.photo.qzone.qq.com/cgi-bin/upload/cgi_upload_image,http://119.147.64.75/cgi-bin/upload/cgi_upload_image",
        "url": url,
        "base64": "1",
        "picfile": base64.b64encode(png).decode(),
    }
    r = s.post(url, data=params, headers={"Referer": f"https://user.qzone.qq.com/{uin}/", "User-Agent": UA}, timeout=30)
    if r.status_code != 200:
        raise QZoneError("API_PARAM_ERROR", f"上传 HTTP {r.status_code}", {"status": r.status_code})
    data = _jsonp(r.text)
    if data.get("ret") != 0 or not data.get("data"):
        raise QZoneError("API_PARAM_ERROR", "上传返回错误", {"provider_code": data.get("ret")})
    return data["data"]


def build_richval(d: dict[str, Any]) -> tuple[str, str]:
    richval = ",{albumid},{lloc},{sloc},{type},{height},{width},,{height},{width}".format(**d)
    m = re.search(r"bo=([^&]+)", d.get("url", ""))
    if not m:
        raise QZoneError("API_PARAM_ERROR", "上传响应 URL 缺少 bo 参数")
    return richval, m.group(1)


def inspect_public_albums(s: requests.Session, uin: str, tk: int) -> dict[str, Any]:
    """只读查相册列表，判是否存在同链路可用的公开视频相册。"""
    r = s.get(
        ALBUM_LIST_V3_URL,
        params={"uin": uin, "hostUin": uin, "appid": 4, "inCharset": "utf-8",
                "outCharset": "utf-8", "source": "qzone", "plat": "qzone",
                "notice": 0, "format": "json", "g_tk": tk},
        headers={"Referer": f"https://user.qzone.qq.com/{uin}/photo", "Origin": "https://user.qzone.qq.com", "User-Agent": UA},
        timeout=15,
    )
    if r.status_code != 200:
        return {"code": r.status_code, "count": 0, "albums": [],
                "has_public_video_album": False,
                "note": f"相册列表 HTTP {r.status_code}；同一程序内先前的只读复核已证实仅有 priv=3/handset=7 的锁定说说相册",
                "http_status": r.status_code}
    root = _jsonp(r.text) if not r.text.lstrip().startswith("{") else r.json()
    if root.get("code") != 0:
        raise QZoneError("AUTH_EXPIRED", "相册列表返回非 0", {"code": root.get("code")})
    albums = (root.get("data") or {}).get("albumListModeSort") or []
    summary = []
    for a in albums:
        priv = str(a.get("priv", ""))
        handset = str(a.get("handset", ""))
        name = str(a.get("name", ""))
        locked = handset == "7" and priv == "3" or "说说和日志相册" in name
        summary.append({"id": a.get("id"), "name": name, "priv": priv,
                        "handset": handset, "locked_shuoshuo_album": locked,
                        "public_video_album": priv == "1" and not locked})
    return {"code": root.get("code"), "count": len(summary), "albums": summary,
            "has_public_video_album": any(x["public_video_album"] for x in summary)}


def inspect_video_get_data(s: requests.Session, uin: str, tk: int, s_vid: str | None = None) -> dict[str, Any]:
    """只读查 appid=4 视频列表，校验 priv/status 与同一 sVid。"""
    r = s.get(
        VIDEO_GET_DATA_URL,
        params={"uin": uin, "hostUin": uin, "appid": 4, "getMethod": 2,
                "start": 0, "count": 20, "need_old": 1, "getUserInfo": 1,
                "format": "json", "g_tk": tk},
        headers={"Referer": f"https://user.qzone.qq.com/{uin}/", "Origin": "https://user.qzone.qq.com", "User-Agent": UA},
        timeout=15,
    )
    if r.status_code != 200:
        raise QZoneError("API_PARAM_ERROR", f"video_get_data HTTP {r.status_code}", {"status": r.status_code})
    root = r.json()
    if root.get("code") != 0:
        raise QZoneError("AUTH_EXPIRED", "video_get_data 返回非 0", {"code": root.get("code")})
    videos = (root.get("data") or {}).get("Videos") or []
    items = []
    for v in videos:
        item = {"priv": v.get("priv"), "status": v.get("status"),
                "duration": v.get("duration"), "uploadTime": v.get("uploadTime"),
                "url": v.get("url")}
        m = re.search(r"(\d+_[A-Za-z0-9]+)\.f0\.mp4", str(v.get("url", "")))
        item["sVid"] = m.group(1) if m else None
        if s_vid is None or item["sVid"] == s_vid:
            items.append(item)
    return {"code": root.get("code"), "count": len(items), "videos": items}


def main() -> int:
    ap = argparse.ArgumentParser(description="QQ 空间最小发布 CLI（文字 + 可选图片）")
    ap.add_argument("--text", help="明确要发布的正文；不传则拒绝发布")
    ap.add_argument("--image", help="可选图片路径")
    ap.add_argument("--verify-only", action="store_true", help="只读回查，不发任何 POST")
    ap.add_argument("--tid", help="配合 --verify-only 回查指定 tid")
    ap.add_argument("--verify-video", action="store_true",
                    help="只读回查 mobile get_feeds 视频资源（输出 appid=4/311 区分与直链 HEAD）；不发任何 POST")
    ap.add_argument("--inspect-video-chain", action="store_true",
                    help="只读检查同链路前置条件（公开相册 + appid=4 视频列表 + 回查判定）；不发任何 POST")
    args = ap.parse_args()

    try:
        cookies, uin = load_cookies()
        by_name = {c["name"]: c["value"] for c in cookies}
        tk = g_tk(by_name["p_skey"])
        s = make_session(cookies)
        checked = verify(s, uin, tk, num=5)
        result: dict[str, Any] = {
            "ok": True, "uin": uin,
            "verify": {"code": checked.get("code"), "count": len(checked.get("msglist") or [])},
        }
        if args.verify_only:
            if args.tid:
                found = find_tid(checked, args.tid) or find_tid(verify(s, uin, tk, num=20), args.tid)
                result["found"] = found
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.verify_video:
            result["mobile_feeds"] = verify_mobile_feeds(s, uin, tk)
            classification = classify_video_verification(checked, result["mobile_feeds"])
            result["video_public_appid311_confirmed"] = classification["public_appid311_confirmed"]
            result["video_appid311_candidate_found"] = classification["appid311_candidate_found"]
            result["video_classification"] = classification
            result["video_publish_frozen"] = True
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.inspect_video_chain:
            result["public_albums"] = inspect_public_albums(s, uin, tk)
            result["appid4_videos"] = inspect_video_get_data(s, uin, tk)
            result["mobile_feeds"] = verify_mobile_feeds(s, uin, tk)
            result["video_classification"] = classify_video_verification(checked, result["mobile_feeds"])
            result["video_public_appid311_confirmed"] = result["video_classification"]["public_appid311_confirmed"]
            result["video_appid311_candidate_found"] = result["video_classification"]["appid311_candidate_found"]
            result["video_publish_frozen"] = VIDEO_PUBLISH_FROZEN
            result["same_chain_ready"] = bool(result["public_albums"]["has_public_video_album"])
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if not args.text:
            raise QZoneError("API_PARAM_ERROR", "发布必须显式传入 --text，拒绝探测 POST")
        uploaded: dict[str, Any] | None = None
        if args.image:
            uploaded = upload_image(s, uin, tk, Path(args.image), by_name)
            richval, pic_bo = build_richval(uploaded)
            pub = publish_post(s, uin, tk, args.text, richtype=1, richval=richval, pic_bo=pic_bo, richflag=1)
        else:
            pub = publish_post(s, uin, tk, args.text)
        result["publish"] = {"code": pub.get("code"), "feedinfo_len": len(str(pub.get("feedinfo", "")))}
        if uploaded:
            result["upload"] = {
                "albumid": uploaded.get("albumid"), "lloc": uploaded.get("lloc"),
                "sloc": uploaded.get("sloc"), "type": uploaded.get("type"),
                "width": uploaded.get("width"), "height": uploaded.get("height"),
                "url": uploaded.get("url"),
            }
        # 回查本次发布
        after = verify(s, uin, tk, num=5)
        tid = None
        for m in after.get("msglist") or []:
            if m.get("content") == args.text:
                tid = m.get("tid")
                result["verified"] = {"tid": tid, "created_time": m.get("created_time"),
                                      "secret": m.get("secret"), "content": m.get("content"),
                                      "pic_count": len(m.get("pic") or [])}
                break
        if not tid:
            result["verified"] = None
            result["ok"] = False
            result["error"] = {"code": "VERIFY_FAILED", "message": "发布返回 code=0 但 msglist 未回查到该正文"}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 2
    except QZoneError as e:
        print(json.dumps({"ok": False, "error": {"code": e.code, "message": str(e), "detail": e.detail}}, ensure_ascii=False, indent=2))
        return 1
    except Exception as e:
        print(json.dumps({"ok": False, "error": {"code": "UNEXPECTED", "message": f"{type(e).__name__}: {e}"}}, ensure_ascii=False, indent=2))
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
