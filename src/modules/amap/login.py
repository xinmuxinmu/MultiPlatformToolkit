"""Official Amap web QR login, with scoped cookies and encrypted local storage.

This connects the ordinary Amap web account. UGC/Daren authentication must be
verified separately by its own read endpoint. No capture files are used.
"""
from __future__ import annotations

import base64
import binascii
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time
from urllib.parse import urlparse

import httpx

from app.paths import DATA_ROOT
from .activity import AmapError, now

ORIGIN = "https://www.amap.com"
SDK_PATH = Path(__file__).with_name("assets") / "amap-login-core.umd.js"
SDK_VERSION = "1.2.21"
POLL_INTERVAL = 3
MAX_SESSION_BYTES = 2 * 1024 * 1024
MAX_IMAGE_BYTES = 256 * 1024
MAGIC = b"AMAP-DPAPI1\0"
_METHOD_PATHS = {
    "getQrcode": "qrcode/get", "qrcodeScan": "qrcode/scan",
    "qrcodeLogin": "qrcode/login", "checkLogin": "account/check-login",
    "getUserProfile": "account/profile/get",
}
_WEB_SESSION_METHOD = "checkWebSession"
_WEB_SESSION_PATH = "/service/checklogin"
_WEB_SESSION_SCRIPT = """async () => {
  const run = async () => {
    try {
      const headers = {};
      let uuid = localStorage.getItem('amap-uuid');
      if (uuid) { try { uuid = JSON.parse(uuid); } catch (_) {} }
      if (typeof uuid === 'string' && uuid) headers.amapuuid = uuid;
      const csrf = document.cookie.split('; ').map(value => value.split('='))
        .find(parts => parts[0] === 'x-csrf-token');
      if (csrf && csrf[1]) headers['x-csrf-token'] = unescape(csrf[1]);
      const response = await fetch('/service/checklogin?', {
        method: 'POST', headers, credentials: 'include', mode: 'same-origin', redirect: 'error'
      });
      if (!response.ok) return {ok:false, code:0};
      return {ok:true, data:await response.json()};
    } catch (_) { return {ok:false, code:0}; }
  };
  return await Promise.race([run(), new Promise(resolve =>
    setTimeout(() => resolve({ok:false, code:0}), 70000))]);
}"""


def _dpapi(value: bytes, *, decrypt=False) -> bytes:
    if os.name != "nt":
        raise AmapError("高德会话加密需要 Windows 当前用户环境。")

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = ctypes.create_string_buffer(value)
    source = Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    if decrypt:
        fn = crypt.CryptUnprotectData
        fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                       ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        ok = fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output))
    else:
        fn = crypt.CryptProtectData
        fn.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p,
                       ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        ok = fn(ctypes.byref(source), "MultiPlatformToolkit Amap", None, None, None, 1, ctypes.byref(output))
    if not ok:
        raise AmapError("无法保护高德会话，请使用保存会话时的 Windows 用户。")
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        kernel.LocalFree(output.pbData)


def _identity(value):
    if type(value) not in (str, int):
        return ""
    text = str(value)
    return text if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", text) else ""


def _storage(value):
    """Retain server-issued scope exactly; never widen host-only cookies."""
    if not isinstance(value, dict):
        raise AmapError("官方登录未返回可用会话。")
    cookies = []
    source = value.get("cookies", [])
    if not isinstance(source, list) or len(source) > 200:
        raise AmapError("官方登录会话格式无效。")
    for cookie in source:
        if not isinstance(cookie, dict):
            raise AmapError("官方登录会话格式无效。")
        domain = cookie.get("domain")
        if domain not in (".amap.com", "amap.com", "www.amap.com", ".www.amap.com"):
            continue
        if (not isinstance(cookie.get("name"), str) or not isinstance(cookie.get("value"), str)
                or not isinstance(cookie.get("path"), str) or not cookie["path"].startswith("/")):
            raise AmapError("官方登录会话格式无效。")
        cookies.append({k: cookie[k] for k in ("name", "value", "domain", "path", "expires",
                                               "httpOnly", "secure", "sameSite") if k in cookie})
    origins = []
    for origin in value.get("origins", []):
        if not isinstance(origin, dict) or origin.get("origin") != ORIGIN:
            continue
        entries = {}
        for item in origin.get("localStorage", []):
            if (isinstance(item, dict) and item.get("name") in ("login_sdk_sessionid", "amap-uuid")
                    and isinstance(item.get("value"), str)):
                entries.setdefault(item["name"], {"name": item["name"], "value": item["value"]})
        origins.append({"origin": ORIGIN, "localStorage": list(entries.values())})
    return {"cookies": cookies, "origins": origins}


class SessionStore:
    """Only DPAPI ciphertext reaches disk; no plaintext fallback."""
    def __init__(self, path, *, protect=None, unprotect=None):
        self.path = Path(path)
        self.protect = protect or _dpapi
        self.unprotect = unprotect or (lambda data: _dpapi(data, decrypt=True))

    def exists(self):
        return self.path.is_file()

    def read(self):
        if not self.exists():
            return None
        try:
            with self.path.open("rb") as source:
                raw = source.read(MAX_SESSION_BYTES + 1)
            if len(raw) > MAX_SESSION_BYTES or not raw.startswith(MAGIC):
                raise ValueError
            value = json.loads(self.unprotect(raw[len(MAGIC):]))
            if not isinstance(value, dict) or value.get("version") != 1 or not _identity(value.get("uid")):
                raise ValueError
            value["storage"] = _storage(value.get("storage"))
            return value
        except AmapError:
            raise
        except Exception:
            raise AmapError("无法读取高德加密会话，请重新扫码登录。") from None

    def save(self, value):
        temp = None
        try:
            raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
            if len(raw) > MAX_SESSION_BYTES:
                raise ValueError
            sealed = MAGIC + self.protect(raw)
            if len(sealed) > MAX_SESSION_BYTES:
                raise ValueError
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix=".amap-session-", delete=False) as target:
                temp = Path(target.name)
                os.chmod(temp, 0o600)
                target.write(sealed)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temp, self.path)
        except AmapError:
            raise
        except Exception:
            raise AmapError("无法保存高德加密会话，请检查本地数据目录。") from None
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)

    def clear(self):
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            raise AmapError("无法移除高德本地会话。") from None


def _account_id(uid):
    uid = _identity(uid)
    if not uid:
        raise AmapError("高德账号身份无效。")
    return hashlib.sha256(("amap-account:" + uid).encode("utf-8")).hexdigest()


class AccountSessionStore:
    """Keep each verified UID in its own DPAPI-protected account folder.

    The former single ``session.dat`` is read as a one-time import, then removed
    after its encrypted account copy and migration marker are durable. The
    marker prevents a deleted account from silently reappearing later.
    """
    def __init__(self, home, *, legacy_store=None):
        self.home = Path(home)
        self.root = self.home / "accounts"
        self.index_path = self.root / "index.json"
        self.migration_path = self.root / ".legacy-imported"
        self.legacy_store = legacy_store or SessionStore(self.home / "session.dat")
        self._lock = threading.RLock()

    @staticmethod
    def _valid_id(value):
        return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None

    def _store(self, account_id):
        if not self._valid_id(account_id):
            raise AmapError("高德账号标识无效。")
        return SessionStore(self.root / account_id / "session.dat",
                            protect=self.legacy_store.protect,
                            unprotect=self.legacy_store.unprotect)

    def _read_index(self):
        try:
            raw = self.index_path.read_bytes()
        except FileNotFoundError:
            return {"version": 1, "active_id": "", "account_ids": []}
        except OSError:
            raise AmapError("无法读取高德账号列表，请检查本地数据目录。") from None
        try:
            if len(raw) > 256 * 1024:
                raise ValueError
            value = json.loads(raw)
            if (not isinstance(value, dict) or value.get("version") != 1
                    or not isinstance(value.get("active_id"), str)
                    or not isinstance(value.get("account_ids"), list)
                    or any(not self._valid_id(item) for item in value["account_ids"])
                    or (value["active_id"] and not self._valid_id(value["active_id"]))):
                raise ValueError
            return {"version": 1, "active_id": value["active_id"],
                    "account_ids": list(dict.fromkeys(value["account_ids"]))}
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise AmapError("高德账号列表格式无效，请检查本地数据文件。") from None

    def _write_index(self, value):
        temp = None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                             dir=self.root, prefix=".amap-index-",
                                             suffix=".tmp", delete=False) as target:
                temp = Path(target.name)
                os.chmod(temp, 0o600)
                json.dump(value, target, ensure_ascii=True, separators=(",", ":"))
                target.flush()
                os.fsync(target.fileno())
            os.replace(temp, self.index_path)
        except (OSError, TypeError, ValueError):
            raise AmapError("无法保存高德账号列表，请检查本地数据目录。") from None
        finally:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass

    def _mark_migrated(self):
        temp = None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.root, prefix=".amap-migration-",
                                             suffix=".tmp", delete=False) as target:
                temp = Path(target.name)
                target.write(b"1\n")
                target.flush()
                os.fsync(target.fileno())
            os.replace(temp, self.migration_path)
        except OSError:
            raise AmapError("无法完成高德旧登录态迁移，请检查本地数据目录。") from None
        finally:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass

    def _migrate_legacy(self):
        if self.migration_path.exists() or not self.legacy_store.exists():
            return
        with self._lock:
            if self.migration_path.exists():
                return
            legacy = self.legacy_store.read()
            if legacy is None:
                return
            account_id = _account_id(legacy.get("uid"))
            account_store = self._store(account_id)
            if not account_store.exists():
                account_store.save(legacy)
            index = self._read_index()
            if account_id not in index["account_ids"]:
                index["account_ids"].append(account_id)
            if not index["active_id"]:
                index["active_id"] = account_id
            self._write_index(index)
            # The encrypted account copy, index and migration marker are
            # durable before removing the old single-session file.
            self._mark_migrated()
            self.legacy_store.clear()

    def _values(self):
        self._migrate_legacy()
        with self._lock:
            index = self._read_index()
            ids = list(index["account_ids"])
            if self.root.exists():
                try:
                    ids.extend(path.name for path in self.root.iterdir()
                               if path.is_dir() and self._valid_id(path.name))
                except OSError:
                    raise AmapError("无法读取高德账号目录，请检查本地数据目录。") from None
            ids = list(dict.fromkeys(ids))
            values = []
            for account_id in ids:
                value = self._store(account_id).read()
                if value is None:
                    continue
                if _account_id(value.get("uid")) != account_id:
                    raise AmapError("高德账号文件与账号列表不一致，请重新扫码登录。")
                values.append((account_id, value))
            found = {account_id for account_id, _ in values}
            ordered = [account_id for account_id in ids if account_id in found]
            active_id = index["active_id"] if index["active_id"] in found else ""
            if not active_id and ordered:
                active_id = ordered[0]
            if ordered != index["account_ids"] or active_id != index["active_id"]:
                self._write_index({"version": 1, "active_id": active_id,
                                   "account_ids": ordered})
            return active_id, {account_id: value for account_id, value in values}, ordered

    @staticmethod
    def _masked_uid(uid):
        return "****" + uid[-4:] if len(uid) > 4 else "****"

    @classmethod
    def _public(cls, account_id, value, active_id):
        profile = value.get("profile") or {}
        if not isinstance(profile, dict):
            profile = {}
        nickname = profile.get("nickname")
        mobile = profile.get("mobile")
        nickname = nickname.strip()[:100] if isinstance(nickname, str) else ""
        if nickname and not nickname.endswith("***"):
            nickname = nickname[:1] + "***"
        if isinstance(mobile, str) and re.fullmatch(r"1[0-9]{10}", mobile):
            mobile = mobile[:3] + "****" + mobile[-4:]
        elif isinstance(mobile, str) and re.fullmatch(r"1[0-9]{2}\*{4}[0-9]{4}", mobile):
            mobile = mobile
        else:
            mobile = ""
        nickname = nickname or "高德网页账号"
        return {"id": account_id, "masked_id": cls._masked_uid(str(value.get("uid") or "")),
                "name": nickname or "高德网页账号",
                "profile": {"nickname": nickname or "高德网页账号", "mobile": mobile},
                "active": account_id == active_id,
                "verified_at": str(value.get("verified_at") or "")[:40]}

    def list_accounts(self):
        active_id, values, ordered = self._values()
        return {"active_id": active_id,
                "accounts": [self._public(account_id, values[account_id], active_id)
                              for account_id in ordered]}

    def active_account_id(self):
        return self._values()[0]

    def read(self):
        active_id, values, _ordered = self._values()
        return values.get(active_id)

    def exists(self):
        active_id, _values, _ordered = self._values()
        return bool(active_id)

    def save(self, value):
        account_id = _account_id(value.get("uid") if isinstance(value, dict) else None)
        self._migrate_legacy()
        with self._lock:
            store = self._store(account_id)
            store.save(value)
            index = self._read_index()
            if account_id not in index["account_ids"]:
                index["account_ids"].append(account_id)
            index["active_id"] = account_id
            self._write_index(index)

    def activate(self, account_id):
        active_id, values, ordered = self._values()
        if account_id not in values:
            raise AmapError("找不到这个高德账号。")
        with self._lock:
            self._write_index({"version": 1, "active_id": account_id,
                               "account_ids": ordered})
        return self._public(account_id, values[account_id], account_id)

    def remove_account(self, account_id):
        active_id, values, ordered = self._values()
        if account_id not in values:
            raise AmapError("找不到这个高德账号。")
        removed_active = active_id == account_id
        with self._lock:
            store = self._store(account_id)
            store.clear()
            try:
                store.path.parent.rmdir()
            except OSError:
                pass
            remaining = [value for value in ordered if value != account_id]
            next_id = (remaining[0] if removed_active and remaining else
                       ("" if removed_active else active_id))
            self._write_index({"version": 1, "active_id": next_id,
                               "account_ids": remaining})
        return {"ok": True, "active_id": next_id,"removed_active": removed_active}

    def clear(self):
        active_id = self.active_account_id()
        if active_id:
            self.remove_account(active_id)


class BrowserSdkRuntime:
    """Run the unmodified official SDK in bundled Playwright Chromium.

    Each call owns its browser, so callers may use different worker threads.
    Only exact official account and web-session check endpoints are reachable.
    TLS verification and browser security defaults stay enabled.
    """
    def call(self, method, params=None, storage=None):
        is_web_session = method == _WEB_SESSION_METHOD
        if method not in _METHOD_PATHS and not is_web_session:
            raise AmapError("不支持该高德登录操作。")
        try:
            from playwright.sync_api import sync_playwright
            allowed = ({_WEB_SESSION_PATH} if is_web_session else
                       {"/ws/offplatform/pp/" + _METHOD_PATHS[method],
                        "/ws/offplatform/pp/account/profile/get"})
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                try:
                    context = browser.new_context(storage_state=_storage(storage) if storage else None,
                                                  locale="zh-CN")
                    page = context.new_page()
                    def route_request(route):
                        url = urlparse(route.request.url)
                        if route.request.is_navigation_request() and route.request.url == ORIGIN + "/":
                            route.fulfill(status=200, content_type="text/html",
                                          body="<!doctype html><html lang='zh-CN'><head></head><body></body></html>")
                        elif (url.scheme == "https" and url.netloc == "www.amap.com"
                              and url.path in allowed and route.request.method == "POST"):
                            route.continue_()
                        else:
                            route.abort()
                    page.route("**/*", route_request)
                    page.goto(ORIGIN + "/", wait_until="domcontentloaded", timeout=20000)
                    if is_web_session:
                        result = page.evaluate(_WEB_SESSION_SCRIPT)
                    else:
                        page.add_script_tag(path=str(SDK_PATH))
                        result = page.evaluate("""async ({method, params}) => {
                      const run = async () => {
                        const sdk = window.amapLogin || window.AmapLogin;
                        const client = new sdk.default({channel:'h5',dip:'20303',node:'',
                          env:'prod',serviceType:'amap',domain:'https://www.amap.com',lang:'zh-CN'});
                        await client.getSession();
                        try { return {ok:true, data:await client[method](params || {})}; }
                        catch(error) { return {ok:false, code:Number.isInteger(error?.code)?error.code:0}; }
                      };
                      return await Promise.race([run(),new Promise(resolve =>
                        setTimeout(() => resolve({ok:false,code:0}),70000))]);
                    }""", {"method": method, "params": params or {}})
                    state = _storage(context.storage_state())
                    return {"result": result, "storage": state}
                finally:
                    browser.close()
        except AmapError:
            raise
        except Exception:
            raise AmapError("官方登录连接失败，请检查网络与 Playwright 浏览器安装。") from None


@dataclass
class _Attempt:
    login_id: str
    qr_id: str = field(repr=False)
    expires_at: float
    generation: int
    storage: dict = field(repr=False)
    scanned: bool = False
    last_poll: float | None = None
    busy: bool = False


class LoginClient:
    def __init__(self, home=None, *, runtime=None, store=None, clock=None):
        account_home = Path(home if home is not None else DATA_ROOT / "amap")
        # ``store`` remains injectable for existing callers and tests. The
        # application default uses one encrypted SessionStore per verified UID.
        self.store = store if store is not None else AccountSessionStore(account_home)
        self.runtime = runtime or BrowserSdkRuntime()
        self.clock = clock or time.time
        self._lock = threading.RLock()
        self._attempt = None
        self._generation = 0
        self._verified_uid = None

    def _call(self, method, params=None, storage=None):
        try:
            response = self.runtime.call(method, params=params, storage=storage)
            result = response["result"]
            if not isinstance(result, dict):
                raise ValueError
            state = _storage(response["storage"])
            if result.get("ok") is not True:
                return {"code": result.get("code") if type(result.get("code")) is int else 0}, state
            data = result.get("data")
            if not isinstance(data, dict):
                raise ValueError
            return data, state
        except AmapError:
            raise
        except Exception:
            raise AmapError("官方登录响应无效，请稍后重试。") from None

    @staticmethod
    def _image(value):
        if not isinstance(value, str) or len(value) > MAX_IMAGE_BYTES * 2:
            raise AmapError("官方二维码图片格式无效。")
        if value.startswith("https://"):
            try:
                url = urlparse(value)
                valid = (url.hostname in ("www.amap.com", "passport.amap.com")
                         and not url.username and not url.password and url.port in (None, 443))
            except ValueError:
                valid = False
            if not valid:
                raise AmapError("官方二维码图片地址不受支持。")
            try:
                with httpx.Client(timeout=15, follow_redirects=False, trust_env=False) as client:
                    with client.stream("GET", value) as response:
                        if response.status_code != 200:
                            raise ValueError
                        raw = bytearray()
                        for chunk in response.iter_bytes():
                            raw.extend(chunk)
                            if len(raw) > MAX_IMAGE_BYTES:
                                raise ValueError
                raw = bytes(raw)
            except Exception:
                raise AmapError("无法读取官方二维码图片。") from None
        else:
            value = value.removeprefix("data:image/png;base64,")
            try:
                raw = base64.b64decode(value, validate=True)
            except (ValueError, binascii.Error):
                raise AmapError("官方二维码图片格式无效。") from None
        if not raw.startswith(b"\x89PNG\r\n\x1a\n") or len(raw) > MAX_IMAGE_BYTES:
            raise AmapError("官方二维码图片格式无效。")
        return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")

    def start(self):
        with self._lock:
            self._generation += 1
            generation = self._generation
            self._attempt = None
        data, state = self._call("getQrcode")
        qr = data.get("qrcode")
        if str(data.get("code")) != "1" or not isinstance(qr, dict) or not isinstance(qr.get("id"), str) or not qr["id"] or len(qr["id"]) > 1024:
            raise AmapError("官方二维码获取失败，请稍后重试。")
        image = self._image(qr.get("img"))
        timeout = qr.get("timeout", 300)
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 1 <= timeout <= 1800:
            timeout = 300
        attempt = _Attempt(secrets.token_hex(16), qr["id"], self.clock() + int(timeout), generation, state)
        with self._lock:
            if generation != self._generation:
                raise AmapError("二维码请求已取消，请重新开始登录。")
            self._attempt = attempt
            return {**self._view(attempt), "img": image, "poll_interval": POLL_INTERVAL}

    def _view(self, attempt, stage=None):
        return {"ok": True, "stage": stage or ("waiting_confirm" if attempt.scanned else "waiting_scan"),
                "login_id": attempt.login_id, "expires_in": max(0, math.ceil(attempt.expires_at - self.clock()))}

    def _current(self, attempt):
        return self._attempt is attempt and attempt.generation == self._generation

    def poll(self, login_id):
        with self._lock:
            attempt = self._attempt
            if not attempt or not isinstance(login_id, str) or not secrets.compare_digest(attempt.login_id, login_id):
                raise AmapError("二维码已取消或不属于当前登录，请重新开始。")
            if self.clock() >= attempt.expires_at:
                self._attempt = None
                return self._view(attempt, "expired")
            remaining = POLL_INTERVAL - (self.clock() - attempt.last_poll) if attempt.last_poll is not None else 0
            if attempt.busy or remaining > 0:
                return {**self._view(attempt), "retry_after": max(1, math.ceil(remaining))}
            attempt.last_poll = self.clock()
            attempt.busy = True
        try:
            if not attempt.scanned:
                data, state = self._call("qrcodeScan", {"qrcodeId": attempt.qr_id}, attempt.storage)
                if data.get("code") == 7:
                    stage = "expired"
                elif str(data.get("code")) != "1" or not isinstance(data.get("qrcode"), dict):
                    raise AmapError("官方扫码状态读取失败，请稍后重试。")
                else:
                    status = data["qrcode"].get("status")
                    stage = {0: "waiting_scan", 1: "waiting_confirm"}.get(status, "failed") if type(status) is int else "failed"
                with self._lock:
                    if not self._current(attempt):
                        raise AmapError("本次登录已取消，旧二维码不会保存账号。")
                    attempt.storage = state
                    attempt.scanned = stage == "waiting_confirm"
                    if stage in ("expired", "failed"):
                        self._attempt = None
                    if not attempt.scanned:
                        return self._view(attempt, stage)
            data, state = self._call("qrcodeLogin", {"qrcodeId": attempt.qr_id}, attempt.storage)
            if data.get("code") == 7:
                with self._lock:
                    if self._current(attempt):
                        self._attempt = None
                return self._view(attempt, "expired")
            if str(data.get("code")) != "1":
                return self._view(attempt, "waiting_confirm")
            profile = data.get("profile")
            uid = _identity(profile.get("uid")) if isinstance(profile, dict) else ""
            if not uid:
                raise AmapError("官方未返回完整登录身份，未保存会话。")
            value = self._verify(state, expected_uid=uid)
            if value is None:
                raise AmapError("官方登录状态校验失败，未保存会话。")
            with self._lock:
                if not self._current(attempt) or self.clock() >= attempt.expires_at:
                    raise AmapError("本次登录已取消或过期，旧二维码不会保存账号。")
                self.store.save(value)
                # Invalidate checks that started against the preceding account.
                self._generation += 1
                self._verified_uid = uid
                self._attempt = None
                return {**self._view(attempt, "connected"), **self._public(value)}
        finally:
            with self._lock:
                attempt.busy = False

    def _verify(self, storage, expected_uid=None):
        checked, storage = self._call("checkLogin", storage=storage)
        if checked.get("code") == 14:
            return None
        if str(checked.get("code")) != "1":
            raise AmapError("官方登录状态校验暂时失败，请稍后重试。")
        # These are the two response fields consumed by the official SDK. Its
        # fallback to old sessionInfo is deliberately not evidence of identity.
        checked_data = checked.get("data")
        raw_ids = [checked.get("uid"), checked_data.get("userId")
                   if isinstance(checked_data, dict) else None]
        checked_ids = {_identity(value) for value in raw_ids if value not in (None, "")}
        if "" in checked_ids or len(checked_ids) > 1:
            raise AmapError("官方账号身份校验不一致，未保存会话。")
        checked_uid = next(iter(checked_ids), "")
        bound_uid = _identity(expected_uid)
        if expected_uid is not None and not bound_uid:
            raise AmapError("官方账号身份校验不一致，未保存会话。")
        if (checked_uid and bound_uid and checked_uid != bound_uid) or not (checked_uid or bound_uid):
            raise AmapError("官方账号身份校验不一致，未保存会话。")
        required_uid = checked_uid or bound_uid
        # A successful check can omit identity. In that case require the UID
        # already bound to this QR/stored account and two fresh profile reads.
        for _ in range(1 if checked_uid else 2):
            data, storage = self._call("getUserProfile", storage=storage)
            if data.get("code") == 14:
                return None
            profile = data.get("profile") or data.get("data")
            uid = _identity(profile.get("uid")) if isinstance(profile, dict) else ""
            if str(data.get("code")) != "1" or not uid or uid != required_uid:
                raise AmapError("官方账号身份校验不一致，未保存会话。")
        try:
            web, storage = self._call(_WEB_SESSION_METHOD, storage=storage)
            info = web.get("info")
            web_ids = {_identity(info.get(key)) for key in ("uid", "id")
                       if isinstance(info, dict) and info.get(key) not in (None, "")}
            if str(web.get("status")) != "1" or web_ids != {uid}:
                raise ValueError
        except Exception:
            raise AmapError("高德网页会话未通过校验，请重新扫码登录。") from None
        return {"version": 1, "uid": uid, "storage": storage, "verified_at": now(),
                "profile": self._masked_profile(profile)}

    @staticmethod
    def _masked_profile(profile):
        name = profile.get("nickname") or profile.get("username")
        mobile = profile.get("mobile")
        return {"nickname": (name[:1] + "***") if isinstance(name, str) and name else "高德网页账号",
                "mobile": (mobile[:3] + "****" + mobile[-4:]) if isinstance(mobile, str) and re.fullmatch(r"1[0-9]{10}", mobile) else ""}

    @staticmethod
    def _public(value):
        return {"ok": True, "is_login": True, "profile": value.get("profile", {}),
                "verified_at": value["verified_at"], "ugc_verified": False}

    def accounts(self):
        if hasattr(self.store, "list_accounts"):
            return self.store.list_accounts()
        value = self.store.read()
        if value is None:
            return {"active_id": "", "accounts": []}
        account_id = _account_id(value.get("uid"))
        return {"active_id": account_id,
                "accounts": [AccountSessionStore._public(account_id, value, account_id)]}

    def activate_account(self, account_id):
        with self._lock:
            if hasattr(self.store, "activate"):
                self.store.activate(account_id)
            else:
                value = self.store.read()
                if value is None or _account_id(value.get("uid")) != account_id:
                    raise AmapError("找不到这个高德账号。")
            self._generation += 1
            self._attempt = None
            self._verified_uid = None
        return self.accounts()

    def remove_account(self, account_id):
        with self._lock:
            if hasattr(self.store, "remove_account"):
                result = self.store.remove_account(account_id)
            else:
                value = self.store.read()
                if value is None or _account_id(value.get("uid")) != account_id:
                    raise AmapError("找不到这个高德账号。")
                self.store.clear()
                result = {"ok": True, "active_id": "", "removed_active": True}
            if result.get("removed_active"):
                self._generation += 1
                self._attempt = None
                self._verified_uid = None
        return {**result, **self.accounts()}

    def has_session(self):
        """Local existence only. This never means the account is authenticated."""
        return self.store.exists()

    def check(self):
        with self._lock:
            generation = self._generation
            saved = self.store.read()
            self._verified_uid = None
        if saved is None:
            return {"ok": True, "is_login": False, "profile": {}, "ugc_verified": False}
        value = self._verify(saved["storage"], expected_uid=saved["uid"])
        with self._lock:
            if generation != self._generation:
                raise AmapError("账号状态已变化，请重新刷新登录状态。")
            if value is None:
                self.store.clear()
                self._verified_uid = None
                return {"ok": True, "is_login": False, "profile": {}, "ugc_verified": False}
            self.store.save(value)
            self._verified_uid = value["uid"]
            return self._public(value)

    def session_material(self):
        """Internal only: never return this result from an HTTP/UI route."""
        with self._lock:
            value = self.store.read()
            if value is None or self._verified_uid != value["uid"]:
                raise AmapError("请先校验高德网页登录状态。")
            return {"uid": value["uid"], "cookies": value["storage"]["cookies"],
                    "account_key": hashlib.sha256(("amap-account:" + value["uid"]).encode()).hexdigest(),
                    "verified_at": value["verified_at"]}

    def cancel(self, login_id):
        with self._lock:
            if self._attempt is not None and isinstance(login_id, str) and secrets.compare_digest(self._attempt.login_id, login_id):
                self._generation += 1
                self._attempt = None
            return {"ok": True, "stage": "cancelled"}

    def clear(self):
        with self._lock:
            self._generation += 1
            self._attempt = None
            self._verified_uid = None
            self.store.clear()
            return {"ok": True, "is_login": False}

    logout = clear


AmapLoginClient = LoginClient
