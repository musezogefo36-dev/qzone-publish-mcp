"""QQ Zone Web-session runtime used by the MCP service.

Credentials are decrypted in memory from the local Chrome session and are never
returned, logged, or written by this package. Network methods never retry a
write. Tests inject a fake session and never touch QQ.
"""

from __future__ import annotations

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
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .errors import QZoneError
from .protocol import extract_svids

CHROME_COOKIES = Path.home() / ".config/google-chrome/Default/Cookies"
SB_APP = Path.home() / ".local/share/ai-stealth-browser/app"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/152.0 Safari/537.36"
)
MSG_LIST_URL = (
    "https://h5.qzone.qq.com/proxy/domain/taotao.qq.com/cgi-bin/"
    "emotion_cgi_msglist_v6"
)
PUBLISH_URL = (
    "https://user.qzone.qq.com/proxy/domain/taotao.qzone.qq.com/cgi-bin/"
    "emotion_cgi_publish_v6"
)
UPLOAD_URL = "https://up.qzone.qq.com/cgi-bin/upload/cgi_upload_image"
MOBILE_FEEDS_URL = "https://mobile.qzone.qq.com/get_feeds"
ALBUM_LIST_URL = (
    "https://user.qzone.qq.com/proxy/domain/photo.qzone.qq.com/cgi-bin/"
    "fcg_list_album_v3"
)
REQUIRED_COOKIES = ("uin", "skey", "p_skey", "p_uin", "pt4_token")
SV_ID_RE = re.compile(r"(\d+_[A-Za-z0-9]+)")


def g_tk(p_skey: str) -> int:
    value = 5381
    for character in p_skey:
        value = ((value << 5) + value + ord(character)) & 0xFFFFFFFF
    return value & 0x7FFFFFFF


def _clean_uin(value: object) -> str:
    text = str(value)
    return text[1:] if text.startswith("o") else text


def _jsonp(text: str) -> dict[str, Any]:
    start = text.find("(")
    end = text.rfind(")")
    if start < 0 or end <= start:
        raise QZoneError("API_PARAM_ERROR", "服务端响应不是预期 JSONP")
    try:
        payload = json.loads(text[start + 1 : end])
    except (TypeError, ValueError) as exc:
        raise QZoneError("API_PARAM_ERROR", "服务端 JSONP 解析失败") from exc
    if not isinstance(payload, dict):
        raise QZoneError("API_PARAM_ERROR", "服务端 JSONP 根节点不是对象")
    return payload


def _json_object(text: str) -> dict[str, Any]:
    try:
        payload = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise QZoneError("API_PARAM_ERROR", "服务端 JSON 解析失败") from exc
    if not isinstance(payload, dict):
        raise QZoneError("API_PARAM_ERROR", "服务端 JSON 根节点不是对象")
    return payload


def _safe_video_url(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    parts = urlsplit(text)
    if not parts.scheme or not parts.netloc:
        return "[redacted-url]"
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def _explicit_has_video(*containers: Any) -> Any:
    """Return a raw explicit flag; a non-empty video object is not proof."""

    for container in containers:
        if isinstance(container, dict) and "has_video" in container:
            return container.get("has_video")
    return None


def _raise_for_api_code(payload: dict[str, Any], *, operation: str) -> None:
    code = payload.get("code")
    if code == 0:
        return
    if code == -3000:
        raise QZoneError(
            "AUTH_EXPIRED",
            f"{operation}被服务端以认证错误拒绝",
            {"provider_code": code},
        )
    message = str(payload.get("message") or payload.get("msg") or "").lower()
    if any(token in message for token in ("登录", "login", "空间")):
        raise QZoneError(
            "AUTH_EXPIRED",
            f"{operation}被服务端以认证错误拒绝",
            {"provider_code": code},
        )
    raise QZoneError(
        "API_PARAM_ERROR",
        f"{operation}返回非零业务码",
        {"provider_code": code},
    )


class QZoneRuntime:
    """Synchronous runtime with explicit read-only and single-write operations."""

    def __init__(
        self,
        *,
        cookie_db: Path | None = None,
        secret_provider: Callable[[], bytes] | None = None,
        session_factory: Callable[[], requests.Session] = requests.Session,
    ) -> None:
        self.cookie_db = Path(cookie_db or os.environ.get("QZONE_COOKIE_DB", CHROME_COOKIES))
        self._secret_provider = secret_provider
        self._session_factory = session_factory

    def _chrome_secret(self) -> bytes:
        if self._secret_provider is not None:
            return self._secret_provider()
        if str(SB_APP) not in sys.path:
            sys.path.insert(0, str(SB_APP))
        try:
            from stealth_browser.cookies_io import _chrome_secrets  # type: ignore
        except Exception as exc:
            raise QZoneError(
                "AUTH_MISSING",
                "无法从本机安全存储读取 Chrome Safe Storage",
            ) from exc
        secret = _chrome_secrets().get("Chrome Safe Storage")
        if not secret:
            raise QZoneError("AUTH_MISSING", "GNOME keyring 中无 Chrome Safe Storage")
        return secret

    def _load_cookies(self) -> list[dict[str, str]]:
        if not self.cookie_db.exists():
            raise QZoneError("AUTH_MISSING", "未找到本机 Chrome 会话存储")
        secret = self._chrome_secret()
        key = hashlib.pbkdf2_hmac("sha1", secret, b"saltysalt", 1, 16)
        try:
            with tempfile.TemporaryDirectory(prefix="qzone-cookie-", dir=Path.home()) as temp:
                copied = Path(temp) / "Cookies"
                shutil.copy2(self.cookie_db, copied)
                for suffix in ("-wal", "-shm"):
                    source = Path(str(self.cookie_db) + suffix)
                    if source.exists():
                        shutil.copy2(source, Path(str(copied) + suffix))
                connection = sqlite3.connect(copied)
                try:
                    rows = connection.execute(
                        "SELECT host_key, name, encrypted_value, path FROM cookies "
                        "WHERE name IN ('uin','skey','p_skey','p_uin','pt4_token','RK',"
                        "'ptcz','media_p_skey','media_p_uin')"
                    ).fetchall()
                finally:
                    connection.close()
        except QZoneError:
            raise
        except Exception as exc:
            raise QZoneError("AUTH_MISSING", "无法读取本机会话存储") from exc

        cookies: list[dict[str, str]] = []
        by_name: dict[str, str] = {}
        for host, name, encrypted, path in rows:
            raw = bytes(encrypted)
            if not raw.startswith(b"v11"):
                raise QZoneError("API_PARAM_ERROR", "会话 Cookie 加密格式未被当前版本支持")
            decryptor = Cipher(algorithms.AES(key), modes.CBC(b" " * 16)).decryptor()
            plain = decryptor.update(raw[3:]) + decryptor.finalize()
            padding = plain[-1] if plain else 0
            if 1 <= padding <= 16:
                plain = plain[:-padding]
            if plain[:32] != hashlib.sha256(str(host).encode()).digest():
                raise QZoneError("API_PARAM_ERROR", "会话 Cookie host 校验失败")
            try:
                value = plain[32:].decode("utf-8")
            except UnicodeDecodeError as exc:
                raise QZoneError("API_PARAM_ERROR", "会话 Cookie 解码失败") from exc
            cookies.append({"name": name, "value": value, "domain": host, "path": path or "/"})
            by_name[name] = value

        missing = [name for name in REQUIRED_COOKIES if name not in by_name]
        if missing:
            raise QZoneError("AUTH_MISSING", "缺少必要的主站会话 Cookie")
        if len(by_name["skey"]) != 10 or len(by_name["p_skey"]) != 44:
            raise QZoneError("API_PARAM_ERROR", "主站会话 Cookie 长度不符合已验口径")
        if not _clean_uin(by_name["uin"]).isdigit():
            raise QZoneError("API_PARAM_ERROR", "会话 uin 格式无效")
        return cookies

    def _session_context(self) -> tuple[requests.Session, str, dict[str, str], int]:
        cookies = self._load_cookies()
        by_name = {cookie["name"]: cookie["value"] for cookie in cookies}
        session = self._session_factory()
        for cookie in cookies:
            session.cookies.set(
                cookie["name"],
                cookie["value"],
                domain=cookie["domain"],
                path=cookie["path"],
            )
        uin = _clean_uin(by_name["uin"])
        return session, uin, by_name, g_tk(by_name["p_skey"])

    @staticmethod
    def _headers(uin: str, *, origin: bool = False) -> dict[str, str]:
        headers = {
            "Referer": f"https://user.qzone.qq.com/{uin}/",
            "User-Agent": USER_AGENT,
        }
        if origin:
            headers["Origin"] = "https://user.qzone.qq.com"
        return headers

    def _verify_messages(
        self,
        session: requests.Session,
        uin: str,
        token: int,
        *,
        num: int = 20,
    ) -> dict[str, Any]:
        try:
            response = session.get(
                MSG_LIST_URL,
                params={
                    "uin": uin,
                    "ftype": 0,
                    "sort": 0,
                    "pos": 0,
                    "num": num,
                    "replynum": 0,
                    "g_tk": token,
                    "callback": "_preloadCallback",
                    "code_ver": 1,
                    "format": "jsonp",
                },
                headers=self._headers(uin),
                timeout=15,
            )
        except requests.RequestException as exc:
            raise QZoneError("NETWORK_ERROR", "说说回查网络请求失败") from exc
        if response.status_code != 200:
            code = (
                "RISK_QR_REQUIRED"
                if response.status_code in (401, 403, 429)
                else "UPSTREAM_INCONCLUSIVE"
            )
            raise QZoneError(
                code,
                "说说回查未取得可靠响应",
                {
                    "http_status": response.status_code,
                    "stage": "auth",
                    "write_attempted": False,
                },
            )
        payload = _jsonp(response.text)
        _raise_for_api_code(payload, operation="说说回查")
        return payload

    def _context_verified(self, *, num: int = 20) -> tuple[requests.Session, str, dict[str, str], int, dict[str, Any]]:
        session, uin, by_name, token = self._session_context()
        first_page = self._verify_messages(session, uin, token, num=num)
        return session, uin, by_name, token, first_page

    @staticmethod
    def _message_view(message: dict[str, Any]) -> dict[str, Any]:
        return {
            "tid": message.get("tid"),
            "created_time": message.get("created_time"),
            "secret": message.get("secret"),
            "content": message.get("content"),
            "pic_count": len(message.get("pic") or []),
            "has_video": bool(message.get("video")),
        }

    def verify_post(self, tid: str) -> dict[str, Any]:
        if not isinstance(tid, str) or not tid.strip():
            raise QZoneError("INPUT_INVALID", "tid 必须是非空字符串")
        session, uin, _, token, page = self._context_verified(num=20)
        found = next((message for message in page.get("msglist") or [] if message.get("tid") == tid), None)
        if found is None:
            # One wider read-only page is safe and never retries a write.
            page = self._verify_messages(session, uin, token, num=50)
            found = next((message for message in page.get("msglist") or [] if message.get("tid") == tid), None)
        if found is None:
            raise QZoneError("VERIFY_FAILED", "只读回查未找到指定 tid", {"write_attempted": False})
        return {"ok": True, "verified": self._message_view(found)}

    def _publish_post(
        self,
        session: requests.Session,
        uin: str,
        token: int,
        content: str,
        *,
        richtype: Any = "",
        richval: str = "",
        pic_bo: str = "",
        richflag: int | None = None,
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
        try:
            response = session.post(
                PUBLISH_URL,
                params={"g_tk": token},
                data=params,
                headers=self._headers(uin, origin=True),
                timeout=20,
            )
        except requests.RequestException as exc:
            raise QZoneError(
                "NETWORK_ERROR",
                "发布请求网络结果不确定",
                {"write_attempted": True, "phase": "publish"},
            ) from exc
        if response.status_code != 200:
            raise QZoneError(
                "API_PARAM_ERROR",
                "发布接口 HTTP 状态异常",
                {"http_status": response.status_code, "write_attempted": True, "phase": "publish"},
            )
        match = re.search(r"frameElement\.callback\((\{.*\})\);?", response.text, re.S)
        if not match:
            raise QZoneError(
                "API_PARAM_ERROR",
                "发布响应格式不符",
                {"write_attempted": True, "phase": "publish"},
            )
        try:
            payload = json.loads(match.group(1))
        except (TypeError, ValueError) as exc:
            raise QZoneError(
                "API_PARAM_ERROR",
                "发布响应解析失败",
                {"write_attempted": True, "phase": "publish"},
            ) from exc
        if payload.get("code") != 0:
            raise QZoneError(
                "API_PARAM_ERROR",
                "发布接口返回非零业务码",
                {
                    "provider_code": payload.get("code"),
                    "write_attempted": True,
                    "phase": "publish",
                },
            )
        return payload

    def _verify_new_post(
        self,
        session: requests.Session,
        uin: str,
        token: int,
        *,
        content: str,
        before_tids: set[str],
        require_picture: bool,
    ) -> dict[str, Any]:
        page = self._verify_messages(session, uin, token, num=20)
        for message in page.get("msglist") or []:
            tid = message.get("tid")
            picture_count = len(message.get("pic") or [])
            if (
                tid
                and tid not in before_tids
                and message.get("content") == content
                and (not require_picture or picture_count >= 1)
            ):
                return {"ok": True, "verified": self._message_view(message)}
        raise QZoneError(
            "VERIFY_FAILED",
            "发布响应成功后未回查到本轮新说说，未重试",
            {"write_attempted": True, "phase": "verify", "published_response_code": 0},
        )

    def publish_text(self, content: str) -> dict[str, Any]:
        if not isinstance(content, str) or not content.strip():
            raise QZoneError("INPUT_INVALID", "正文必须是非空字符串，且不会被自动改写")
        session, uin, _, token, before = self._context_verified(num=20)
        before_tids = {
            str(message.get("tid"))
            for message in before.get("msglist") or []
            if message.get("tid")
        }
        payload = self._publish_post(session, uin, token, content)
        result = self._verify_new_post(
            session,
            uin,
            token,
            content=content,
            before_tids=before_tids,
            require_picture=False,
        )
        result["publish_response_code"] = payload.get("code")
        return result

    def _upload_image(
        self,
        session: requests.Session,
        uin: str,
        token: int,
        image_path: Path,
        by_name: dict[str, str],
    ) -> dict[str, Any]:
        try:
            from PIL import Image
        except ImportError as exc:
            raise QZoneError("INPUT_INVALID", "图片发布需要安装 images 可选依赖") from exc
        if not image_path.is_file():
            raise QZoneError("INPUT_INVALID", "图片文件不存在")
        try:
            buffer = io.BytesIO()
            with Image.open(image_path) as image:
                image.convert("RGB").save(buffer, format="PNG")
            encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
        except Exception as exc:
            raise QZoneError("INPUT_INVALID", "图片无法读取或转换") from exc
        params = {
            "filename": "filename",
            "zzpanelkey": "",
            "uploadtype": "1",
            "albumtype": "7",
            "exttype": "0",
            "skey": by_name["skey"],
            "zzpaneluin": uin,
            "p_uin": uin,
            "uin": uin,
            "p_skey": by_name["p_skey"],
            "output_type": "json",
            "qzonetoken": "",
            "refer": "shuoshuo",
            "charset": "utf-8",
            "output_charset": "utf-8",
            "upload_hd": "1",
            "hd_width": "2048",
            "hd_height": "10000",
            "hd_quality": "96",
            "backUrls": (
                "http://upbak.photo.qzone.qq.com/cgi-bin/upload/cgi_upload_image,"
                "http://119.147.64.75/cgi-bin/upload/cgi_upload_image"
            ),
            "url": f"{UPLOAD_URL}?g_tk={token}",
            "base64": "1",
            "picfile": encoded,
        }
        try:
            response = session.post(
                UPLOAD_URL,
                params={"g_tk": token},
                data=params,
                headers=self._headers(uin),
                timeout=30,
            )
        except requests.RequestException as exc:
            raise QZoneError(
                "NETWORK_ERROR",
                "图片上传网络结果不确定",
                {"write_attempted": True, "phase": "upload"},
            ) from exc
        if response.status_code != 200:
            raise QZoneError(
                "API_PARAM_ERROR",
                "图片上传 HTTP 状态异常",
                {"http_status": response.status_code, "write_attempted": True, "phase": "upload"},
            )
        payload = _jsonp(response.text)
        if payload.get("ret") != 0 or not isinstance(payload.get("data"), dict):
            raise QZoneError(
                "API_PARAM_ERROR",
                "图片上传返回非零业务码",
                {"provider_code": payload.get("ret"), "write_attempted": True, "phase": "upload"},
            )
        return payload["data"]

    @staticmethod
    def _build_richval(uploaded: dict[str, Any]) -> tuple[str, str]:
        richval = ",{albumid},{lloc},{sloc},{type},{height},{width},,{height},{width}".format(**uploaded)
        match = re.search(r"bo=([^&]+)", str(uploaded.get("url") or ""))
        if not match:
            raise QZoneError("API_PARAM_ERROR", "图片上传响应缺少 bo 字段")
        return richval, match.group(1)

    def publish_image(self, content: str, image_path: str | os.PathLike[str]) -> dict[str, Any]:
        if not isinstance(content, str) or not content.strip():
            raise QZoneError("INPUT_INVALID", "正文必须是非空字符串，且不会被自动改写")
        path = Path(image_path)
        if not path.is_file():
            raise QZoneError("INPUT_INVALID", "图片文件不存在")
        session, uin, by_name, token, before = self._context_verified(num=20)
        before_tids = {
            str(message.get("tid"))
            for message in before.get("msglist") or []
            if message.get("tid")
        }
        uploaded = self._upload_image(session, uin, token, path, by_name)
        richval, pic_bo = self._build_richval(uploaded)
        payload = self._publish_post(
            session,
            uin,
            token,
            content,
            richtype=1,
            richval=richval,
            pic_bo=pic_bo,
            richflag=1,
        )
        result = self._verify_new_post(
            session,
            uin,
            token,
            content=content,
            before_tids=before_tids,
            require_picture=True,
        )
        result["publish_response_code"] = payload.get("code")
        result["upload"] = {
            "albumid": uploaded.get("albumid"),
            "width": uploaded.get("width"),
            "height": uploaded.get("height"),
        }
        return result

    @staticmethod
    def _extract_svid(value: Any) -> str | None:
        match = SV_ID_RE.search(str(value or ""))
        return match.group(1) if match else None

    def _mobile_feeds(self, session: requests.Session, uin: str, token: int) -> dict[str, Any]:
        try:
            response = session.get(
                MOBILE_FEEDS_URL,
                params={
                    "hostuin": uin,
                    "res_type": 2,
                    "refresh_type": 2,
                    "format": "json",
                    "g_tk": token,
                },
                headers=self._headers(uin),
                timeout=15,
            )
        except requests.RequestException as exc:
            raise QZoneError(
                "UPSTREAM_INCONCLUSIVE",
                "视频只读回查网络请求失败，结果不确定",
                {"stage": "video_feeds", "write_attempted": False},
            ) from exc
        if response.status_code != 200:
            code = (
                "RISK_QR_REQUIRED"
                if response.status_code in (401, 403, 429)
                else "UPSTREAM_INCONCLUSIVE"
            )
            raise QZoneError(
                code,
                "视频只读回查未取得可靠响应",
                {
                    "http_status": response.status_code,
                    "stage": "video_feeds",
                    "write_attempted": False,
                },
            )
        payload = _json_object(response.text)
        _raise_for_api_code(payload, operation="视频只读回查")
        return payload

    def _albums(self, session: requests.Session, uin: str, token: int) -> dict[str, Any]:
        try:
            response = session.get(
                ALBUM_LIST_URL,
                params={
                    "uin": uin,
                    "hostUin": uin,
                    "appid": 4,
                    "inCharset": "utf-8",
                    "outCharset": "utf-8",
                    "source": "qzone",
                    "plat": "qzone",
                    "notice": 0,
                    "format": "json",
                    "g_tk": token,
                },
                headers=self._headers(uin, origin=True),
                timeout=15,
            )
        except requests.RequestException as exc:
            raise QZoneError(
                "UPSTREAM_INCONCLUSIVE",
                "公开相册只读检查网络请求失败，结果不确定",
                {
                    "reason": "network_error",
                    "stage": "public_album",
                    "write_attempted": False,
                },
            ) from exc
        if response.status_code != 200:
            code = (
                "RISK_QR_REQUIRED"
                if response.status_code in (401, 403, 429)
                else "UPSTREAM_INCONCLUSIVE"
            )
            raise QZoneError(
                code,
                "公开相册只读检查未取得可靠响应",
                {
                    "reason": "http_status",
                    "http_status": response.status_code,
                    "stage": "public_album",
                    "write_attempted": False,
                },
            )
        try:
            payload = _jsonp(response.text) if not response.text.lstrip().startswith("{") else _json_object(response.text)
            _raise_for_api_code(payload, operation="公开相册只读检查")
        except QZoneError as exc:
            # Album discovery is evidence collection, never permission to assume
            # an empty album list. Preserve the stable failure code and add the
            # read-only stage marker without echoing upstream response text.
            details = dict(exc.details)
            details.setdefault("stage", "public_album")
            details.setdefault("write_attempted", False)
            raise QZoneError(exc.code, exc.message, details) from exc
        albums = (payload.get("data") or {}).get("albumListModeSort") or []
        public_album = False
        specified_album = False
        summaries: list[dict[str, Any]] = []
        for album in albums:
            private = str(album.get("priv", ""))
            handset = str(album.get("handset", ""))
            name = str(album.get("name", ""))
            locked = (handset == "7" and private == "3") or "说说和日志相册" in name
            public_video_album = private == "1" and not locked
            if name == "QzoneVideoDirect" and public_video_album:
                specified_album = True
            if public_video_album:
                public_album = True
            summaries.append(
                {
                    "id": album.get("id"),
                    "name": name,
                    "priv": private,
                    "handset": handset,
                    "locked_shuoshuo_album": locked,
                    "public_video_album": public_video_album,
                }
            )
        return {
            "state": "candidate_public_album_found" if public_album else "missing",
            "any_public_video_album_found": public_album,
            "specified_video_album_candidate_name": "QzoneVideoDirect",
            "specified_video_album_found": specified_album,
            "album_count": len(albums),
            "albums": summaries,
        }

    def _collect_video_evidence(self, target_svid: str | None = None) -> dict[str, Any]:
        """Collect read-only facts, retaining one media probe per candidate."""

        session, uin, _, token, first_page = self._context_verified(num=20)
        del first_page
        albums = self._albums(session, uin, token)
        feeds_payload = self._mobile_feeds(session, uin, token)
        feeds = (feeds_payload.get("data") or {}).get("vFeeds") or []
        candidates: list[dict[str, Any]] = []
        for feed in feeds:
            comm = feed.get("comm") if isinstance(feed.get("comm"), dict) else {}
            video = feed.get("video") if isinstance(feed.get("video"), dict) else {}
            explicit_svid = feed.get("svid")
            if explicit_svid is None:
                explicit_svid = feed.get("s_vid")
            if explicit_svid is None:
                explicit_svid = comm.get("svid", comm.get("s_vid"))
            parsed_svid = self._extract_svid(video.get("actionurl"))
            svid = explicit_svid if explicit_svid is not None else parsed_svid
            if target_svid and svid != target_svid:
                continue
            probe: dict[str, Any] | None = None
            url = video.get("actionurl")
            if url:
                try:
                    head = session.head(url, timeout=12, allow_redirects=True)
                    probe = {
                        "url": url,
                        "status": head.status_code,
                        "content_type": head.headers.get("Content-Type"),
                        "content_length": head.headers.get("Content-Length"),
                    }
                except requests.RequestException:
                    probe = {"url": url, "status": None}
            record: dict[str, Any] = {
                "appid": comm.get("appid"),
                "host_uin": comm.get("hostuin", comm.get("host_uin", feed.get("hostuin"))),
                "tid": feed.get("tid"),
                "fid": feed.get("fid"),
                "id": feed.get("id"),
                "content": feed.get("content", comm.get("content")),
                "secret": comm.get("secret"),
                "ugc_right": comm.get("ugc_right"),
                "right": comm.get("right"),
                "video_right": video.get("video_right"),
                "has_video": _explicit_has_video(feed, comm, video),
                "video_url": url,
            }
            if explicit_svid is not None:
                record["svid"] = explicit_svid
            candidates.append(
                {
                    "source": "mobile_get_feeds",
                    "record": record,
                    "media_probe": probe,
                }
            )
        return {"albums": albums, "candidates": candidates}

    @staticmethod
    def _candidate_summary(candidate: dict[str, Any]) -> dict[str, Any]:
        record = candidate["record"]
        probe = candidate.get("media_probe") or {}
        mood_id = record.get("fid") or record.get("tid") or (
            (record.get("id") or {}).get("cellid")
            if isinstance(record.get("id"), dict)
            else None
        )
        svids = sorted(extract_svids(record))
        if record.get("svid") is not None and str(record.get("svid")) not in svids:
            svids.append(str(record.get("svid")))
        rights = {
            key: record[key]
            for key in ("ugc_right", "right", "video_right")
            if record.get(key) is not None
        }
        return {
            "source": candidate["source"],
            "appid": record.get("appid"),
            "mood_id": mood_id,
            "mood_id_present": bool(mood_id),
            "sVid": svids[0] if len(svids) == 1 else None,
            "svid_values": svids,
            "has_video": record.get("has_video"),
            "owner_present": bool(record.get("host_uin")),
            "content_present": record.get("content") is not None,
            "visibility": {
                "secret_clear": isinstance(record.get("secret"), (int, bool))
                and record.get("secret") in (0, False),
                "rights": rights,
            },
            "media_probe": {
                "url": _safe_video_url(probe.get("url")),
                "status": probe.get("status"),
                "content_type": probe.get("content_type"),
                "content_length": probe.get("content_length"),
            },
        }

    def inspect_video_chain(self, target_svid: str | None = None) -> dict[str, Any]:
        """Read-only observable state. This never emits a strict publish verdict."""

        evidence = self._collect_video_evidence(target_svid)
        candidates = evidence["candidates"]
        state = "OBSERVED_UNVERIFIED" if candidates else "NO_VIDEO_CANDIDATES"
        return {
            "ok": True,
            "read_only": True,
            "write_attempted": False,
            "state": state,
            "state_reason": "candidate_observed" if candidates else "no_candidate_observed",
            "video_publish_frozen": True,
            "strict_pass": False,
            "publish_allowed": False,
            "public_album": evidence["albums"],
            "candidate_count": len(candidates),
            "candidate_summaries": [
                self._candidate_summary(candidate) for candidate in candidates
            ],
            "strict_verdict": None,
            "note": "Online observation only; only strict verification may emit PASS.",
        }

