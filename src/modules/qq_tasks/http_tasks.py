"""HTTP-only page visits with domain-scoped credentials and checked redirects."""
from __future__ import annotations

from http.cookiejar import Cookie, CookieJar
import urllib.error
import urllib.parse
import urllib.request


class TaskHTTPError(Exception):
    pass


def _allowed(url):
    try:
        if any(ord(c) < 32 or ord(c) == 127 for c in url):
            return False
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
        return (parsed.scheme == "https" and parsed.port in (None, 443)
                and not parsed.username and not parsed.password
                and any(host == d or host.endswith("." + d)
                        for d in ("qq.com", "weibo.com", "weibo.cn")))
    except (TypeError, ValueError):
        return False


class _OfficialRedirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def __init__(self, url_validator=None):
        self.url_validator = url_validator

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _accepted(newurl, self.url_validator):
            raise TaskHTTPError("任务跳转到未支持地址，HTTP 访问已停止")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _accepted(url, validator):
    try:
        return _allowed(url) and (validator is None or validator(url) is True)
    except Exception:
        return False


def visit_task_url(url, cookies, user_agent, *, url_validator=None):
    """Request the actual page; never start a browser, app, or local bridge."""
    if not _accepted(url, url_validator):
        raise TaskHTTPError("任务没有有效的官方 HTTP 入口")
    jar = CookieJar()
    for name, value in cookies.items():
        jar.set_cookie(Cookie(0, name, value, None, False, ".y.qq.com", True, True,
                              "/", True, True, None, True, None, None, {}, False))
    opener = urllib.request.build_opener(
        _OfficialRedirects(url_validator), urllib.request.HTTPCookieProcessor(jar))
    request = urllib.request.Request(url, headers={
        "User-Agent": user_agent, "Referer": "https://y.qq.com/",
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8"})
    try:
        with opener.open(request, timeout=20) as response:
            status = response.status
            if (status != 200 or not _accepted(response.geturl(), url_validator)
                    or not response.read(65536)):
                raise TaskHTTPError("任务页面 HTTP 访问未成功，未上报完成")
    except TaskHTTPError:
        raise
    except Exception:
        # Exceptions may embed the URL and task proof. Never log the raw error.
        raise TaskHTTPError("任务页面 HTTP 访问失败，未上报完成") from None
    return {"ok": True, "status": status, "transport": "http"}
