"""Official Weibo mobile QR login over HTTP, without a browser or client control."""
from __future__ import annotations

import base64
import gzip
import html
from http.cookiejar import CookieJar, DefaultCookiePolicy
import json
import re
import threading
import time
from urllib.parse import unquote, urlencode, urljoin, urlparse
import urllib.error
import urllib.request

PASSPORT = "https://passport.weibo.com"
MOBILE = "https://m.weibo.cn/"
LOGIN_PAGE = PASSPORT + "/sso/signin?" + urlencode({
    "entry": "wapsso", "source": "wapsso", "url": MOBILE})
LOGIN_HOSTS = frozenset({"passport.weibo.com", "login.sina.com.cn",
                         "passport.weibo.cn", "passport.sina.cn",
                         "m.weibo.cn", "weibo.cn", "weibo.com"})
IMAGE_HOSTS = frozenset({"v2.qr.weibo.cn", "passport.weibo.com"})
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
BUSY = {"launching", "waiting", "confirm", "verifying"}


class MobileLoginError(RuntimeError):
    """A safe, credential-free message that may be displayed to the user."""


def official_url(url, *, image=False):
    hosts = IMAGE_HOSTS if image else LOGIN_HOSTS
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        port = parsed.port
        valid = (isinstance(url, str) and not re.search(r"[\x00-\x20\x7f\\]", url)
                 and parsed.scheme in {"http", "https"} and host in hosts
                 and parsed.username is None and parsed.password is None
                 and port in (None, 80 if parsed.scheme == "http" else 443))
    except (ValueError, TypeError, AttributeError):
        valid, host, parsed = False, "", None
    if not valid:
        # The origin is useful for compatibility reports, but paths, query
        # strings and credentials can contain login tickets and must stay private.
        safe_host = host if re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", host) else "unknown"
        scheme = parsed.scheme if parsed and parsed.scheme in {"http", "https"} else "other"
        raise MobileLoginError(f"登录跳转地址未获准（{scheme}://{safe_host}），已停止；未发送登录票据")
    # Some official SSO responses still contain an HTTP URL. Upgrade it before
    # making any request; never transmit a ticket or Cookie over cleartext HTTP.
    return parsed._replace(scheme="https", netloc=host).geturl()


class _Redirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, *, image=False):
        self.image = image
        super().__init__()

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        newurl = official_url(newurl, image=self.image)
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected:
            # CookieJar applies destination-scoped cookies. Never forward an
            # explicit Cookie/CSRF header from the preceding request.
            redirected.remove_header("Cookie")
            redirected.remove_header("X-csrf-token")
        return redirected


class LoginSession:
    def __init__(self):
        self.jar = CookieJar(policy=DefaultCookiePolicy(
            strict_ns_domain=DefaultCookiePolicy.DomainStrictNonDomain))
        self.opener = urllib.request.build_opener(
            _Redirects(), urllib.request.HTTPCookieProcessor(self.jar))
        # QR images need no login cookies, even though they are official.
        self.image_opener = urllib.request.build_opener(_Redirects(image=True))

    def request(self, url, *, data=None, ajax=False, image=False):
        url = official_url(url, image=image)
        headers = {"User-Agent": UA, "Referer": LOGIN_PAGE,
                   "Accept": "application/json, text/plain, */*" if ajax else "*/*"}
        if ajax:
            headers["X-Requested-With"] = "XMLHttpRequest"
            if urlparse(url).hostname == "passport.weibo.com":
                probe = urllib.request.Request(PASSPORT + "/sso/v2/")
                self.jar.add_cookie_header(probe)
                for part in (probe.get_header("Cookie") or "").split(";"):
                    name, sep, value = part.strip().partition("=")
                    if sep and name == "X-CSRF-TOKEN":
                        headers["X-CSRF-TOKEN"] = unquote(value)
        body = None
        if data is not None:
            body = urlencode(data).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=body, headers=headers)
        try:
            with (self.image_opener if image else self.opener).open(req, timeout=20) as response:
                raw = response.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024:
                    raise MobileLoginError("登录响应过大，已停止")
                if "gzip" in response.headers.get("Content-Encoding", "").lower():
                    raw = gzip.decompress(raw)
                    if len(raw) > 2 * 1024 * 1024:
                        raise MobileLoginError("登录响应过大，已停止")
                return response.geturl(), response.headers.get("Content-Type", ""), raw
        except MobileLoginError:
            raise
        except urllib.error.HTTPError as exc:
            raise MobileLoginError(f"微博登录接口 HTTP {exc.code}，请稍后重试") from None
        except Exception as exc:
            raise MobileLoginError(f"微博登录网络异常（{type(exc).__name__}），请重试") from None

    def api(self, path, params=None, *, post=False):
        url = PASSPORT + path
        if not post and params:
            url += "?" + urlencode({k: v for k, v in params.items() if v is not None and v != ""})
        _, _, raw = self.request(url, data=params if post else None, ajax=True)
        try:
            value = json.loads(raw)
        except (ValueError, UnicodeError):
            raise MobileLoginError("微博登录接口未返回有效 JSON，可能需要额外验证") from None
        if not isinstance(value, dict):
            raise MobileLoginError("微博登录接口返回格式异常")
        return value

    def qr_image(self, value):
        if not isinstance(value, str):
            raise MobileLoginError("官方未返回二维码图像")
        if value.startswith("data:image/png;base64,"):
            try:
                raw = base64.b64decode(value.split(",", 1)[1], validate=True)
            except ValueError:
                raise MobileLoginError("二维码图像格式异常") from None
        else:
            _, _, raw = self.request(urljoin(PASSPORT, value), image=True)
        if not raw.startswith(b"\x89PNG\r\n\x1a\n") or len(raw) > 1024 * 1024:
            raise MobileLoginError("官方二维码不是受支持的 PNG 图像")
        return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")

    @staticmethod
    def _navigation(raw, base):
        """Read literal SSO redirects only; never evaluate downloaded JavaScript."""
        text = raw.decode("utf-8", "replace")
        links = []
        for pattern in (
            r'(?:window\.)?location(?:\.href)?\s*=\s*["\']([^"\']+)["\']',
            r'(?:window\.)?location\.(?:replace|assign)\(\s*["\']([^"\']+)["\']',
            r'<meta\b[^>]*content=["\'][^"\']*url=([^"\'>]+)',
        ):
            links.extend(re.findall(pattern, text, flags=re.I))
        for match in re.finditer(r'["\']?crossDomainUrlList["\']?\s*[:=]\s*(\[[^;]+?\])', text):
            try:
                links.extend(json.loads(match.group(1)))
            except ValueError:
                raise MobileLoginError("官方 SSO 跨域列表格式异常") from None
        for link in links:
            if not isinstance(link, str):
                raise MobileLoginError("官方 SSO 跳转格式异常")
            yield official_url(urljoin(base, html.unescape(link.replace(r"\/", "/"))))

    def finish(self, url, check_cancel=lambda: None):
        # data.url is consumed by location.replace() in the official page. It
        # may therefore be relative or protocol-relative, just like HTML links.
        pending, seen = [official_url(urljoin(LOGIN_PAGE, url))], set()
        while pending:
            check_cancel()
            current = pending.pop(0)
            if current in seen:
                continue
            if len(seen) >= 12:
                raise MobileLoginError("官方 SSO 跳转次数过多，请重新扫码")
            seen.add(current)
            final, _, raw = self.request(current)
            # A final landing page can also contain native-app deep links or
            # unrelated navigation. Once the independent mobile identity probe
            # succeeds, the login is complete and these links are unnecessary.
            if any(part.strip().startswith("SUB=") for part in self.mobile_cookie().split(";")):
                try:
                    self.verify()
                except MobileLoginError:
                    pass
                else:
                    check_cancel()
                    return
            pending.extend(self._navigation(raw, final))
        check_cancel()

    def verify(self):
        _, _, raw = self.request(MOBILE + "api/config", ajax=True)
        try:
            value = json.loads(raw)
            data = value.get("data") or {}
            uid = str(data.get("uid") or "")
            valid = (str(value.get("ok")) == "1" and data.get("login") in (True, 1)
                     and re.fullmatch(r"\d+", uid) and data.get("st"))
        except (ValueError, AttributeError, TypeError):
            valid = False
        cookie = self.mobile_cookie()
        if not valid or not any(p.strip().startswith("SUB=") for p in cookie.split(";")):
            raise MobileLoginError("扫码已确认，但手机版登录态未通过核验；未保存 Cookie，可能需要官方额外验证")
        return uid, cookie

    def mobile_cookie(self):
        req = urllib.request.Request(MOBILE + "api/config")
        self.jar.add_cookie_header(req)
        return req.get_header("Cookie") or ""


class _Cancelled(Exception):
    pass


def login_context():
    from modules.account_center import cookies as accounts
    from modules.signin import core
    cfg = core.load_config()
    with accounts._LOCK:
        account_id = accounts.active_account_id("signin_weibo")
        credentials = accounts.get_credentials("signin_weibo", account_id)
    return {"account_id": account_id, "credentials": credentials,
            "expected_uid": str(cfg["weibo"].get("fans_fans_uid") or "").strip()}


def identify_context(context):
    from modules.signin import core
    credentials = context["credentials"]
    desktop = credentials.get("cookie")
    if desktop:
        uid, _ = core.current_weibo_user(desktop)
        if uid:
            context["expected_uid"] = str(uid)
    return context


def save_mobile_login(uid, cookie, context):
    from modules.account_center import cookies as accounts
    from modules.signin import core
    expected = context.get("expected_uid")
    if expected and uid != expected:
        raise MobileLoginError("扫码账号与当前所选账号 UID 不一致，未保存；请用当前账号重新扫码")
    if any(context["credentials"].values()) and not expected:
        raise MobileLoginError("无法核验当前所选账号的 UID，未覆盖已有凭据；请先在配置中核对你的 UID")
    # Guard selection, deletion and credential edits atomically with the save.
    with accounts._LOCK:
        account_id = context["account_id"]
        if (accounts.active_account_id("signin_weibo") != account_id
                or accounts.get_credentials("signin_weibo", account_id) != context["credentials"]):
            raise MobileLoginError("扫码期间账号或凭据已变更，未保存；请在当前账号重新扫码")
        if account_id:
            accounts.update_account("signin_weibo", account_id,
                                    credentials={"mtask_cookie": cookie}, source="login")
        else:
            accounts.save_login_account("signin_weibo", {"mtask_cookie": cookie},
                                        identity=f"weibo:{uid}", name=f"微博 UID {uid}")
        cfg = core.load_config()
        cfg["weibo"]["fans_fans_uid"] = uid
        core.save_config(cfg, mirror_credentials=False)


class MobileQrLogin:
    def __init__(self, *, session_factory=LoginSession, context_factory=login_context,
                 identify=identify_context, saver=save_mobile_login, timeout=180, interval=4):
        self.lock = threading.RLock()
        self.session_factory, self.context_factory = session_factory, context_factory
        self.identify, self.saver = identify, saver
        self.timeout, self.interval = timeout, interval
        self.generation = 0
        self.cancel_event = threading.Event()
        self.state = {"stage": "idle", "msg": "", "qr": ""}

    def snapshot(self):
        with self.lock:
            return dict(self.state)

    def _set(self, generation, **values):
        with self.lock:
            if generation == self.generation and not self.cancel_event.is_set():
                self.state.update(values)

    def start(self):
        with self.lock:
            if self.state["stage"] in BUSY:
                return False
            context = self.context_factory()
            self.generation += 1
            generation = self.generation
            self.cancel_event = event = threading.Event()
            self.state = {"stage": "launching", "msg": "正在获取微博官方任务中心二维码…", "qr": ""}
            threading.Thread(target=self._run, args=(generation, event, context),
                             name="weibo-mobile-qr", daemon=True).start()
            return True

    def cancel(self):
        with self.lock:
            if self.state["stage"] not in BUSY:
                return False
            self.cancel_event.set()
            self.generation += 1
            self.state = {"stage": "cancelled", "msg": "已取消任务中心扫码登录", "qr": ""}
            return True

    def _run(self, generation, event, context):
        def check():
            if event.is_set() or generation != self.generation:
                raise _Cancelled()

        try:
            session = self.session_factory()
            deadline = time.monotonic() + self.timeout
            session.request(LOGIN_PAGE)
            check()
            config = session.api("/sso/v2/web/config", {"entry": "wapsso", "source": "wapsso"}, post=True)
            if str(config.get("retcode")) != "20000000" or not (config.get("data") or {}).get("show_qr"):
                raise MobileLoginError("微博官方当前未开放扫码登录，可能需要额外验证")
            value = session.api("/sso/v2/qrcode/image", {"entry": "wapsso", "size": 180})
            data = value.get("data") or {}
            if str(value.get("retcode")) != "20000000" or not data.get("qrid"):
                raise MobileLoginError("获取微博官方二维码失败，请稍后重试")
            qr = session.qr_image(data.get("image"))
            self._set(generation, stage="waiting", msg="请用当前微博账号扫码，并在手机上确认登录", qr=qr)
            # Identification uses only the previously saved session, never the QR ticket.
            context = self.identify(context)
            while time.monotonic() < deadline:
                if event.wait(self.interval):
                    raise _Cancelled()
                check()
                result = session.api("/sso/v2/qrcode/check", {
                    "entry": "wapsso", "source": "wapsso", "url": MOBILE,
                    "qrid": data["qrid"], "rid": "norid", "ver": "20250520"})
                check()
                code = str(result.get("retcode"))
                if code == "50114001":
                    continue
                if code == "50114002":
                    self._set(generation, stage="confirm", msg="已扫码，请在微博 App 中确认登录")
                    continue
                if code in {"50114003", "50114004", "50114015"}:
                    raise MobileLoginError(f"二维码已失效或登录被取消（{code}），请重新扫码")
                if code != "20000000":
                    safe_code = code if re.fullmatch(r"\d{1,10}", code) else "unknown"
                    raise MobileLoginError(f"微博拒绝扫码登录（{safe_code}），可能需要官方额外验证")
                url = (result.get("data") or {}).get("url")
                if not isinstance(url, str) or not url:
                    raise MobileLoginError("扫码确认回包缺少官方登录地址，未保存")
                self._set(generation, stage="verifying", msg="手机已确认，正在核验手机版会话…", qr="")
                session.finish(url, check)
                uid, cookie = session.verify()
                with self.lock:
                    check()
                    self.saver(uid, cookie, context)
                    self._set(generation, stage="success", msg="任务中心登录成功，每日任务 Cookie 已自动保存", qr="", uid=uid)
                return
            raise MobileLoginError("二维码等待超时，请重新获取并扫码")
        except _Cancelled:
            return
        except MobileLoginError as exc:
            self._set(generation, stage="error", msg=str(exc), qr="")
        except Exception as exc:
            # HTTP exceptions can contain tickets and URLs. Do not expose them.
            self._set(generation, stage="error", msg=f"任务中心扫码未完成（{type(exc).__name__}），请重试", qr="")


MOBILE_QR = MobileQrLogin()
