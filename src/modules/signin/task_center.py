"""Weibo task-center HTTP runner. No browser or native-client fallback.

Run with ``python -m modules.signin.task_center --run`` (PYTHONPATH=src).
Without --run, only the login and task-list read APIs are requested.
"""
from __future__ import annotations

import argparse
import contextlib
from decimal import Decimal
from datetime import timedelta, timezone
from email.utils import parsedate_to_datetime
import gzip
from http.cookiejar import Cookie, CookieJar
import json
import os
from pathlib import Path
import re
from urllib.parse import parse_qs, urlencode, urlparse
import urllib.error
import urllib.request

BASE = "https://m.weibo.cn"
DEVICE = "iPhone13,3__weibo__16.12.3__iphone__os18.2.1"
CHANNEL = "10GC393010"
ENTRY = BASE + "/c/checkin?" + urlencode({
    "ua": DEVICE, "from": CHANNEL, "hash": "sign",
    "luicode": "20000301", "lfid": "task_mine2_signend",
})
PLAIN_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_2_1 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Mobile/15E148 Safari/604.1")
APP_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_2_1 like Mac OS X) "
          "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Weibo (" + DEVICE + ")")
NATIVE = {"shortplay", "liveshow", "daka", "daily_answer", "minigame",
          "widget", "watch_ads", "push", "mobile", "birthday", "fishery",
          "like", "act_like", "act_like_hot", "repost", "comment", "share"}
EXTERNAL_DOMAINS = frozenset({
    "10086.cn", "alipay.com", "miguvideo.com", "baidu.com", "jd.com",
    "dianping.com", "sf-express.com", "ximalaya.com", "pipix.com",
    "taobao.com", "qq.com", "soulapp.cn", "autohome.com.cn",
    "wps.cn", "toutiao.com", "dingtalk.com", "youku.com", "kuwo.cn", "cainiao.com",
    "yitao.com", "amap.com", "10010.com", "suning.com", "tmall.com",
    "1688.com", "qimao.com", "huya.com", "ly.com", "meituan.com",
    "yy.com", "shuqi.com", "fliggy.com",
})
# Exact landing hosts supplied by the authenticated task list.
EXTERNAL_HOSTS = frozenset({
    "render-web.shuqireader.com", "m.ctrip.com", "h5.m.goofish.com",
    "spread.wtzw.com", "m.lrts.me",
})
BLOCKERS = {
    "daily_answer": "官方网页为 App 小程序唤起页，尚未取得后台题目及答题接口",
    "fishery_visit": "官方网页为 App 小程序唤起页，尚未取得渔场后台签到接口",
    "daka": "发博打卡要求 App 小程序及实际发布内容，未额外自动发博",
    "act_repost": "需要实际对外转发；现有已配置自动转发仍由原一键流程处理，任务中心不另发内容",
    "push": "需要设备实际开启 App 通知，后台请求不能代替系统设置",
    "widget": "需要设备实际添加桌面组件，后台请求不能代替安装",
    "shortplay": "需要真实观看至少 30 秒及原生播放证据，未伪造观看事件",
    "liveshow": "需要真实观看至少 30 秒及原生播放证据，未伪造观看事件",
    "watch_ads": "缺少真实广告播放和完成凭据，未伪造回调",
}


class TaskCenterError(RuntimeError):
    pass


class TaskCenterRejected(TaskCenterError):
    """服务端明确返回业务拒绝（ok 非 1），本次操作没有生效。"""


class _LocalRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlparse(newurl)
        if parsed.scheme != "https" or parsed.netloc != "m.weibo.cn":
            raise TaskCenterError("微博请求跳转到其他域名，已停止且未转发 Cookie")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def external_allowed(url):
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        return (parsed.scheme == "https" and parsed.port in (None, 443)
                and not parsed.username and not parsed.password
                and (host in EXTERNAL_HOSTS
                     or any(host == d or host.endswith("." + d) for d in EXTERNAL_DOMAINS)))
    except ValueError:
        return False


class _ExternalRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not external_allowed(newurl):
            raise TaskCenterError("外部活动跳转要求原生 App 或离开已核实的活动域名，已停止")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected:
            for key in list(redirected.headers):
                if key.lower() in ("cookie", "authorization", "x-xsrf-token"):
                    redirected.remove_header(key)
        return redirected


def external_visit_request(url):
    """One partner visit, with no Weibo cookie jar or authenticated headers."""
    if not external_allowed(url):
        raise TaskCenterError("外部活动入口不是已核实的官方 HTTPS 域名")
    return http_request(url, headers={"User-Agent": PLAIN_UA,
                                    "Accept": "text/html,application/xhtml+xml,*/*"},
                        opener=urllib.request.build_opener(_ExternalRedirects()), html_only=True)


def http_request(url, method="GET", headers=None, data=None, timeout=30, *, opener=None, html_only=False):
    body = urlencode(data).encode("utf-8") if isinstance(data, dict) else data
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        response = (opener or urllib.request.build_opener(_LocalRedirects())).open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        if html_only:
            content_type = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if content_type not in ("text/html", "application/xhtml+xml"):
                raise TaskCenterError("外部入口不是活动网页，未下载文件或媒体")
        raw = response.read(1_000_000) if html_only else response.read()
        if "gzip" in response.headers.get("Content-Encoding", "").lower():
            raw = gzip.decompress(raw)
        return response.code, dict(response.headers), raw.decode("utf-8", "replace")


class MobileSession:
    """Keep server-issued cookies within this HTTP run and their own domains."""

    def __init__(self, cookies):
        self.jar = CookieJar()
        for name, value in cookies.items():
            self.jar.set_cookie(Cookie(
                version=0, name=name, value=value, port=None, port_specified=False,
                domain=".weibo.cn", domain_specified=True, domain_initial_dot=True,
                path="/", path_specified=True, secure=True, expires=None, discard=True,
                comment=None, comment_url=None, rest={}))
        self.opener = urllib.request.build_opener(
            _LocalRedirects(), urllib.request.HTTPCookieProcessor(self.jar))

    def __call__(self, url, *, method="GET", headers=None, data=None, timeout=30):
        # Explicit Cookie headers prevent CookieJar from applying refreshed cookies.
        scoped_headers = {k: v for k, v in (headers or {}).items() if k.lower() != "cookie"}
        return http_request(url, method=method, headers=scoped_headers, data=data,
                            timeout=timeout, opener=self.opener)


def number(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def flat(data):
    """Include external and unknown groups; deduplicate server task IDs."""
    seen = set()
    for group, rows in (data.get("actions") or {}).items():
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = str(row.get("id") or (group, row.get("ename"), row.get("name")))
            if key in seen:
                continue
            seen.add(key)
            yield group, row


def state(row):
    status = str(row.get("status", ""))
    if status == "3":
        return "claimed"
    if status == "2":
        return "claimable"
    if number(row.get("num")) > 0 and number(row.get("num_done")) >= number(row.get("num")):
        return "completed"
    return "pending"


class TaskCenter:
    def __init__(self, cfg, log=None, *, transport=None, pending_path=None, external_transport=None):
        from modules.signin import core
        self.cfg = dict(cfg)
        self.log = log or (lambda *args: None)
        dedicated = core.norm_cookie(cfg.get("mtask_cookie", ""))
        self.cookie_source = "mobile" if dedicated else "desktop"
        ck = core.parse_cookie(dedicated or core.norm_cookie(cfg.get("cookie", "")))
        if not ck.get("SUB"):
            raise TaskCenterError("缺少含 SUB 的微博 Cookie：请在账号管理中保存电脑 Cookie 或每日任务 Cookie")
        ck["WEIBOCN_FROM"] = CHANNEL
        self.cookie = "; ".join(k + "=" + v for k, v in ck.items())
        self.transport = transport or MobileSession(ck)
        self.external_transport = external_transport or external_visit_request
        self.secrets = [v for v in ck.values() if len(v) > 3]
        self.pending_path = Path(pending_path or core.BASE_DIR / "data" / "mtask-pending.json")
        self.tasks = {}
        self.observed = {}
        self._uncertain_tasks = set()
        self._writes_allowed = True
        self.uid = self.st = self.plain_st = self.day = self.server_day = ""
        self.pending = {}
        self.report = {"mode": "inspect", "cookie_source": self.cookie_source,
                       "login_verified": False, "task_day": "",
                       "signin": {"state": "not_checked"}, "items": [],
                       "verified_claims": [], "actions": [], "errors": [],
                       "readback_ok": False, "assets_before": {}, "assets_after": {}}
        self.notes = {}

    def clean(self, value):
        text = re.sub(r"https?://[^\s<>]+", "[URL omitted]", str(value))
        for secret in self.secrets:
            text = text.replace(secret, "[redacted]")
        return text[:180]

    def _request(self, url, *, plain=False, document=False, method="GET", data=None):
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.netloc != "m.weibo.cn":
            raise TaskCenterError("任务地址不是获准的微博手机版 HTTPS 地址")
        headers = {"Cookie": self.cookie, "User-Agent": PLAIN_UA if plain else APP_UA,
                   "Referer": BASE + "/" if plain else ENTRY,
                   "X-Requested-With": "XMLHttpRequest",
                   "Accept": "application/json, text/plain, */*"}
        if method == "POST":
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        if document:
            headers["Accept"] = "text/html,application/xhtml+xml,*/*"
            headers.pop("X-Requested-With", None)
        try:
            status, response_headers, text = self.transport(
                url, method=method, headers=headers, data=data, timeout=30)
        except TaskCenterError:
            raise
        except Exception as exc:
            raise TaskCenterError(f"HTTP 请求未确认（{type(exc).__name__}），未自动重试") from None
        if isinstance(self.transport, MobileSession):
            self.secrets.extend(c.value for c in self.transport.jar if c.value and len(c.value) > 3)
        date = next((v for k, v in response_headers.items() if k.lower() == "date"), None)
        if date:
            try:
                self.server_day = parsedate_to_datetime(date).astimezone(
                    timezone(timedelta(hours=8))).date().isoformat()
            except (TypeError, ValueError, OverflowError):
                pass
        if status != 200:
            raise TaskCenterError(f"任务中心 HTTP {status}，未自动重试")
        return text

    def _json(self, url, **kwargs):
        try:
            data = json.loads(self._request(url, **kwargs))
        except (ValueError, TypeError):
            raise TaskCenterError("任务中心未返回 JSON 对象，登录态可能失效") from None
        if not isinstance(data, dict):
            raise TaskCenterError("任务中心未返回 JSON 对象")
        if data.get("st") and isinstance(data["st"], str):
            self.secrets.append(data["st"])
            if kwargs.get("plain"):
                self.plain_st = data["st"]
            else:
                self.st = data["st"]
        if str(data.get("ok")) != "1":
            code = self.clean(data.get("errno") or data.get("error_code") or data.get("ok"))
            message = self.clean(data.get("msg") or data.get("message") or "服务端拒绝")
            raise TaskCenterRejected(f"任务中心拒绝（{code}）：{message}")
        result = data.get("data")
        if not isinstance(result, dict):
            raise TaskCenterError("任务中心 data 字段格式异常")
        return result

    def connect(self):
        data = self._json(BASE + "/api/config", plain=True)
        if data.get("login") not in (True, 1) or not data.get("uid") or not data.get("st"):
            source = "当前电脑 Cookie" if self.cookie_source == "desktop" else "当前每日任务 Cookie"
            raise TaskCenterError(source + " 未被 m.weibo.cn 识别为登录态，未执行任务；请补充或刷新手机版会话")
        self.uid, self.st = str(data["uid"]), str(data["st"])
        self.plain_st = self.st
        self.secrets.append(self.st)
        expected = str(self.cfg.get("fans_fans_uid") or "").strip()
        if expected and expected != self.uid:
            raise TaskCenterError("手机版会话与当前账号 UID 不一致，未执行任何任务")
        self.report["login_verified"] = True
        self.log("info", ("电脑 Cookie 已通过手机版登录核验" if self.cookie_source == "desktop"
                          else "每日任务 Cookie 已通过手机版登录核验"))

    def refresh(self):
        data = self._json(BASE + "/c/checkin/getTask?" + urlencode({
            "v3revision": "1", "st": self.st}))
        if not isinstance(data.get("actions"), dict):
            raise TaskCenterError("任务清单缺少 actions，未将空响应视为完成")
        day = str(data.get("task_date") or data.get("date") or "")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            pass
        elif re.fullmatch(r"\d{8}", day):
            day = day[:4] + "-" + day[4:6] + "-" + day[6:]
        else:
            day = self.server_day or self.day
        if self.tasks and self.day != day:
            raise TaskCenterError("服务端任务日已变化，保留上一任务日已确认结果并停止本轮写入")
        self.day = day
        self.tasks = data
        for group, row in flat(data):
            self.observed[str(row.get("id") or (group, row.get("ename")))] = (group, row)
        self.report["task_day"] = self.day
        self.report["readback_ok"] = not self._uncertain_tasks
        return data

    def find(self, tid):
        return next((row for _, row in flat(self.tasks) if str(row.get("id")) == tid), None)

    def _readback(self, tid, day):
        fetched = False
        try:
            self.refresh()
            fetched = True
            if self.day != day:
                raise TaskCenterError("服务端任务日已变化，停止本轮写入")
            row = self.find(tid)
            if not row:
                raise TaskCenterError("原任务已不在清单中，结果待确认")
            self._uncertain_tasks.discard(tid)
            self.report["readback_ok"] = not self._uncertain_tasks
            return row
        except TaskCenterError as exc:
            self._uncertain_tasks.add(tid)
            if not fetched:
                self._writes_allowed = False
            self.report["readback_ok"] = False
            self.report["errors"].append(str(exc))
            self.notes[tid] = "动作后回读失败，保留上次确认进度；结果待确认"
            return None

    @contextlib.contextmanager
    def _lock(self):
        self.pending_path.parent.mkdir(parents=True, exist_ok=True)
        with self.pending_path.with_suffix(".lock").open("a+b") as handle:
            handle.seek(0, 2)
            if handle.tell() == 0:
                handle.write(b"0"); handle.flush()
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise TaskCenterError("已有任务中心脚本在运行，未重复执行") from None
            try:
                if self.pending_path.exists():
                    try:
                        self.pending = json.loads(self.pending_path.read_text("utf-8"))
                        if not isinstance(self.pending, dict):
                            raise ValueError()
                    except (ValueError, OSError):
                        raise TaskCenterError("待确认动作记录无法读取，停止写入以避免重复操作") from None
                yield
            finally:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _pending_key(self, tid, action):
        # An unknown task day deliberately keeps ambiguous writes blocked.
        return "|".join((self.uid, self.day or "unknown-day", tid, action))

    def _blocked(self, key, tid, action):
        return key in self.pending or "|".join((self.uid, "unknown-day", tid, action)) in self.pending

    def reconcile(self):
        # Resolve prior ambiguous writes only against the same server task day.
        for key, entry in list(self.pending.items()):
            parts = key.split("|")
            if len(parts) != 4 or not isinstance(entry, dict):
                raise TaskCenterError("待确认动作记录格式异常，停止写入")
            uid, day, tid, action = parts
            if uid != self.uid or day != self.day or not self.day:
                continue
            row = self.find(tid)
            before = entry.get("before")
            if not row or not isinstance(before, dict):
                continue
            progressed = state(row) == "claimed" if action == "claim" else (
                number(row.get("num_done")) > number(before.get("num_done"))
                or state(row) in ("claimable", "completed", "claimed"))
            if progressed:
                self._remember(key, None)
                self.notes[tid] = "已通过同一任务日清单确认此前动作结果"

    def _remember(self, key, value):
        if value is None:
            self.pending.pop(key, None)
        else:
            self.pending[key] = value
        temp = self.pending_path.with_suffix(".tmp")
        try:
            temp.write_text(json.dumps(self.pending, ensure_ascii=False, indent=2), "utf-8")
            os.replace(temp, self.pending_path)
        except OSError:
            raise TaskCenterError("无法保存待确认动作记录，停止后续写入") from None

    def _mutate(self, row, action, url, **kwargs):
        return self._perform(row, action, lambda: self._json(url, **kwargs))

    def _perform(self, row, action, operation):
        tid = str(row.get("id") or "")
        if not tid:
            self.notes[tid] = "缺少任务 ID，未执行"
            return None
        key = self._pending_key(tid, action)
        if self._blocked(key, tid, action):
            self.notes[tid] = "此前动作结果待确认，本轮只读核验，未重放"
            return None
        self._remember(key, {"before": {k: row.get(k) for k in ("status", "num_done", "num")}})
        day = self.day
        error = ""
        rejected = False
        try:
            operation()
        except TaskCenterRejected as exc:
            error = str(exc)
            rejected = True
            self.report["errors"].append(error)
        except TaskCenterError as exc:
            error = str(exc)
            self.report["errors"].append(error)
        after = self._readback(tid, day)
        progressed = after and (state(after) == "claimed" or (
            action != "claim" and (number(after.get("num_done")) > number(row.get("num_done"))
                                    or state(after) in ("claimable", "completed"))))
        if progressed:
            try:
                self._remember(key, None)
            except TaskCenterError as exc:
                self.report["errors"].append(str(exc))
                self.report["readback_ok"] = False
            self.notes[tid] = "服务端已独立回读确认进度"
            return after
        if rejected and after is not None:
            # 服务端明确拒绝且同一任务日回读确认进度未变：结果已知，不是待确认写入。
            # 解除待确认记录，后续运行可按实时状态重试，不再被当天永久挡住。
            try:
                self._remember(key, None)
            except TaskCenterError as exc:
                self.report["errors"].append(str(exc))
                self.report["readback_ok"] = False
            self.notes[tid] = error + "；服务端明确拒绝，回读确认进度未变化"
            return None
        self.notes[tid] = (error + "；" if error else "") + "未确认服务端进度变化，保留待确认记录"
        return None

    def _signin_data(self):
        return self._json(BASE + "/c/checkin/ug/v2/signin/signin?" + urlencode({
            "v3revision": "1", "new_version": "202502", "ua": DEVICE,
            "from": CHANNEL, "st": self.st}))

    def _signin_state(self, data):
        si = data.get("sign_in") or {}
        if not isinstance(si, dict):
            raise TaskCenterError("签到状态结构异常，未判为签到成功")
        unsigned = False
        for key in ("is_signed", "signed_today"):
            if si.get(key) in (True, 1, "1"):
                return "confirmed"
            unsigned = unsigned or (key in si and si[key] in (False, 0, "0"))
        for key, campaign in si.items():
            if not re.fullmatch(r"signin_\d+", key) or not isinstance(campaign, dict):
                continue
            for row in campaign.get("list") or []:
                if not isinstance(row, dict):
                    continue
                date = str(row.get("date") or "").replace(".", "-").replace("/", "-")
                today = row.get("is_today") in (True, 1, "1") or row.get("today") in (True, 1, "1")
                today = today or bool(self.day and date in (self.day, self.day[5:], self.day.replace("-", "")))
                if today and row.get("is_signed") in (True, 1, "1"):
                    return "confirmed"
                unsigned = unsigned or (today and "is_signed" in row and row["is_signed"] in (False, 0, "0"))
        return "unsigned" if unsigned else "unconfirmed"

    def signin(self):
        # Read before opening the entry: loading that document can sign in.
        before = self._signin_data()
        self.report["assets_before"] = self._assets(before)
        before_state = self._signin_state(before)
        result = {"state": "unconfirmed", "reward_confirmed": False,
                  "entry_attempted": False, "state_changed": False}
        self.report["signin"] = result
        key = self._pending_key("__signin__", "signin")
        if before_state == "confirmed":
            if key in self.pending:
                self._remember(key, None)
            result.update(state="confirmed", reason="今日此前已签到，未重复访问签到入口")
            return
        if not self.day:
            result["reason"] = "缺少服务端任务日，未访问可能触发签到的入口"
            return
        if self._blocked(key, "__signin__", "signin"):
            result["reason"] = "此前签到结果待确认，本轮只读核验，未重复访问签到入口"
            return
        self.refresh()
        self._remember(key, {"before": {"signin_state": before_state}})
        result["entry_attempted"] = True
        try:
            page = self._request(ENTRY, document=True)
            session = re.search(r"\bst\s*:\s*['\"]([^'\"]+)", page)
            if session:
                self.st = session.group(1)
                self.secrets.append(self.st)
        except TaskCenterError as exc:
            self.report["errors"].append(str(exc))
        after = self._signin_data()
        self.refresh()
        confirmed = self._signin_state(after) == "confirmed"
        if confirmed:
            self._remember(key, None)
        result.update(state="confirmed" if confirmed else "unconfirmed",
                      state_changed=confirmed and before_state == "unsigned",
                      reason="已独立回读确认今日签到" if confirmed else
                      "未确认今日签到，已保留待确认记录，不重复访问入口")

    @staticmethod
    def _assets(data):
        result = {}
        header = data.get("header") or {}
        if not isinstance(header, dict):
            return result
        for key in ("points", "money"):
            item = header.get(key) or {}
            value = item.get("value") if isinstance(item, dict) else None
            if value is not None and re.fullmatch(r"\d+(?:\.\d+)?", str(value)):
                result[key] = str(value)
        return result

    def read_assets(self):
        data = self._signin_data()
        self.report["assets_after"] = self._assets(data)
        changes = {}
        for key, value in self.report["assets_after"].items():
            if key in self.report["assets_before"]:
                changes[key] = str(Decimal(value) - Decimal(self.report["assets_before"][key]))
        self.report["asset_changes"] = changes

    @staticmethod
    def _rows(value):
        if isinstance(value, dict):
            yield value
            for key in ("cards", "card_group"):
                yield from TaskCenter._rows(value.get(key))
        elif isinstance(value, list):
            for item in value:
                yield from TaskCenter._rows(item)

    @staticmethod
    def _browse_url(scheme, inherited=None):
        parsed = urlparse(str(scheme or ""))
        params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        if inherited:
            params.setdefault("extparam", inherited)
        if parsed.scheme == "https" and parsed.netloc == "m.weibo.cn" and parsed.path in (
                "/p/index", "/search", "/api/container/getIndex"):
            return BASE + parsed.path + "?" + urlencode(params)
        if parsed.scheme == "sinaweibo" and parsed.netloc in ("cardlist", "pageinfo", "searchall", "search"):
            if params.get("containerid"):
                return BASE + "/api/container/getIndex?" + urlencode(params)
            if params.get("q"):
                return BASE + "/search?" + urlencode(params)
        return ""

    def hot_search(self, row):
        tid = str(row.get("id") or "")
        scheme = str(row.get("scheme") or "")
        url = self._browse_url(scheme)
        if not url:
            self.notes[tid] = "热搜入口缺少受支持的真实 HTTP 路径"
            return
        try:
            payload = self._json(url, plain=True) if "/api/" in url else None
            if payload is None:
                self._request(url, plain=True)
            extparam = (parse_qs(urlparse(scheme).query).get("extparam") or [""])[0]
            for candidate in self._rows(payload or {}):
                target = self._browse_url(candidate.get("scheme"), extparam)
                if target and urlparse(target).path == "/search":
                    def browse():
                        self._request(target, plain=True, document=True)
                        query = parse_qs(urlparse(target).query)
                        if query.get("containerid"):
                            self._json(BASE + "/api/container/getIndex?" + urlencode(
                                {k: v[0] for k, v in query.items()}), plain=True)
                    after = self._perform(row, "browse", browse)
                    if after:
                        self.notes[tid] = "已读取热搜词条及搜索结果，服务端回读确认进度"
                    break
            else:
                self.notes[tid] = "热搜列表没有可用的搜索词条，保留待办"
        except TaskCenterError as exc:
            self.report["errors"].append(str(exc))
            self._readback(tid, self.day)
            self.notes[tid] = "热搜 HTTP 尝试失败：" + str(exc)

    def recommended_like(self, row):
        tid = str(row.get("id") or "")
        if self._blocked(self._pending_key(tid, "like"), tid, "like"):
            self.notes[tid] = "此前点赞未确认计入任务，本轮只读核验，未继续点赞"
            return
        parsed = urlparse(str(row.get("scheme") or ""))
        query = parse_qs(parsed.query)
        cid = (query.get("groupid") or query.get("containerid") or [""])[0]
        if parsed.scheme != "sinaweibo" or parsed.netloc not in ("changegroup", "cardlist", "pageinfo") or not cid:
            self.notes[tid] = "点赞任务未提供可核实的推荐列表入口"
            return
        feed = self._json(BASE + "/api/container/getIndex?" + urlencode({"containerid": cid}), plain=True)
        candidates = []
        seen = set()
        for card in self._rows(feed):
            post = card.get("mblog")
            if not isinstance(post, dict):
                continue
            mid = str(post.get("id") or "")
            user = post.get("user") or {}
            if (not mid.isdigit() or mid in seen or post.get("liked")
                    or post.get("is_paid") or post.get("ad_marked")
                    or str(user.get("id")) == self.uid):
                continue
            seen.add(mid)
            candidates.append(mid)
        needed = max(0, number(row.get("num"), 1) - number(row.get("num_done")))
        if not needed:
            return
        done = 0
        for mid in candidates:
            detail_url = BASE + "/statuses/show?" + urlencode({"id": mid})
            before = self._json(detail_url, plain=True)
            if before.get("liked") in (True, 1, "1"):
                continue
            after = self._mutate(row, "like", BASE + "/api/attitudes/create", plain=True,
                                 method="POST", data={"id": mid, "attitude": "heart", "st": self.plain_st})
            evidence = {"id": tid, "action": "like", "action_confirmed": False,
                        "task_progress_confirmed": bool(after)}
            try:
                evidence["action_confirmed"] = self._json(detail_url, plain=True).get("liked") in (True, 1, "1")
            except TaskCenterError as exc:
                self.report["errors"].append(str(exc))
            self.report["actions"].append(evidence)
            if not after:
                if tid in self._uncertain_tasks:
                    self.notes[tid] = "点赞动作后未能回读原任务，计入结果待确认；已停止继续点赞"
                elif evidence["action_confirmed"]:
                    self.notes[tid] = "博文已回读确认点赞，但未计入任务；已停止，不继续批量点赞"
                break
            row = after
            done += 1
            if done >= needed or state(row) != "pending" or not self.report["readback_ok"]:
                break
        if not candidates:
            self.notes[tid] = "推荐列表中没有可用且未点赞的博文"

    def external_visit(self, row):
        tid = str(row.get("id") or "")
        if self._blocked(self._pending_key(tid, "external_visit"), tid, "external_visit"):
            self.notes[tid] = "此前外部访问未确认计入，本轮只读核验，未重复访问"
            return
        url = ""
        for value in (row.get("noAppUrl"), row.get("scheme")):
            value = str(value or "")
            parsed = urlparse(value)
            if (parsed.scheme, parsed.netloc, parsed.path) in {
                ("sinaweibo", "browser", ""), ("sinaweibo", "browser", "/"),
                ("baidumap", "map", "/cost_share"), ("qqmap", "map", "/h5detail"),
            }:
                value = (parse_qs(parsed.query).get("url") or [""])[0]
            if external_allowed(value):
                url = value
                break
        if not url:
            self.notes[tid] = "外部任务仅有原生深链或尚未核实的活动域名，未发送微博凭据"
            return
        evidence = {"id": tid, "action": "external_visit",
                    "action_confirmed": False, "task_progress_confirmed": False}
        failure = []
        def visit():
            try:
                status, _, _ = self.external_transport(url)
            except TaskCenterError as exc:
                failure.append(str(exc))
                raise
            except Exception as exc:
                reason = getattr(exc, "reason", exc)
                evidence["error_type"] = type(reason).__name__
                message = f"外部活动访问未确认（{type(reason).__name__}），未自动重试"
                failure.append(message)
                raise TaskCenterError(message) from None
            evidence["http_status"] = status
            evidence["action_confirmed"] = status == 200
            if status != 200:
                raise TaskCenterError(f"外部活动 HTTP {status}，未认定任务完成")
        after = self._perform(row, "external_visit", visit)
        evidence["task_progress_confirmed"] = bool(after)
        self.report["actions"].append(evidence)
        if not after:
            if tid in self._uncertain_tasks:
                self.notes[tid] = "外部访问后未能回读原任务，结果待确认；已保留记录，不重复访问"
            else:
                self.notes[tid] = ("已访问外部活动入口，微博任务进度未变化；仍需对方账号或真实 App 操作"
                                   if evidence["action_confirmed"] else ("；".join(failure) or "外部活动访问未完成"))

    def run_external_tasks(self):
        # Offers rotate on every getTask. Process newly visible IDs, rather than
        # reusing stale partner tickets from an earlier response.
        seen = set()
        idle_reads = 0
        while self._writes_allowed:
            candidate = next((row for group, row in flat(self.tasks)
                              if (group == "external" or str(row.get("ename", "")).startswith("exchange_"))
                              and str(row.get("id") or "") not in seen and state(row) == "pending"), None)
            if candidate is None:
                if seen and idle_reads < 2:
                    idle_reads += 1
                    try:
                        self.refresh()
                    except TaskCenterError as exc:
                        self.report["errors"].append(str(exc))
                        self.report["readback_ok"] = False
                        self._writes_allowed = False
                    continue
                break
            tid = str(candidate.get("id") or "")
            idle_reads = 0
            seen.add(tid)
            self.external_visit(candidate)
            if len(seen) >= 100:
                self.report["errors"].append("外部任务单轮已检查 100 项，剩余轮换入口保留待后续核验")
                break

    def click_complete(self, row):
        tid = str(row.get("id") or "")
        group = next((g for g, item in flat(self.tasks) if str(item.get("id")) == tid), "")
        # Only use a token explicitly issued for an official one-click task.
        if (not row.get("token") or group == "external"
                or (group != "business" and number(row.get("click_completion")) != 1)):
            self.notes[tid] = "任务未提供官方单击完成标识和凭据，未直接上报完成"
            return
        self.secrets.append(str(row["token"]))
        after = self._mutate(row, "click_complete", BASE + "/c/checkin/ug/external/task/complete",
                             method="POST", data={"task": row["ename"], "token": row["token"], "st": self.st})
        self.report["actions"].append({"id": tid, "action": "click_complete",
                                        "task_progress_confirmed": bool(after)})

    def follow(self, row):
        tid = str(row.get("id") or "")
        try:
            payload = self._json(BASE + "/api/container/getIndex?containerid=231093_-_selfrecomm", plain=True)
        except TaskCenterError as exc:
            self.report["errors"].append(str(exc))
            self._readback(tid, self.day)
            self.notes[tid] = "推荐关注列表读取失败：" + str(exc)
            return
        candidates = []
        for card in self._rows(payload):
            user = card.get("user") or {}
            if not isinstance(user, dict):
                continue
            uid = str(user.get("id") or "")
            if uid.isdigit() and uid != self.uid and uid not in candidates and not user.get("following"):
                candidates.append(uid)
        needed = max(0, number(row.get("num"), 1) - number(row.get("num_done")))
        for uid in candidates[:min(needed, 10)]:
            after = self._mutate(row, "follow", BASE + "/api/friendships/create", plain=True,
                                 method="POST", data={"uid": uid, "st": self.plain_st})
            if not after:
                break
            row = after
            if state(row) != "pending" or not self.report["readback_ok"]:
                break
        if not candidates:
            self.notes[tid] = "未获取到尚未关注的推荐博主，未执行关注"

    def claim(self):
        for _, initial in list(flat(self.tasks)):
            if not self._writes_allowed:
                break
            tid = str(initial.get("id") or "")
            row = self.find(tid)
            if not row or state(row) != "claimable" or not tid:
                continue
            if "已领取" in str(row.get("button_name") or ""):
                self.notes[tid] = "按钮显示已领取但任务状态不一致，未重复领取"
                continue
            after = self._mutate(row, "claim", BASE + "/c/checkin/ug/score/claim?" + urlencode({
                "action_id": tid, "is_android": "0", "st": self.st}))
            if after and state(after) == "claimed":
                self.report["verified_claims"].append(tid)
                self.log("success", "任务「" + self.clean(row.get("name") or tid) + "」已回读确认领取状态")

    def finish(self):
        items = []
        for group, row in self.observed.values():
            tid, ename = str(row.get("id") or ""), str(row.get("ename") or "")
            current = state(row)
            reason = self.notes.get(tid, "")
            if not reason and current == "pending":
                if ename == "follow" and not self.cfg.get("mtask_follow_enable"):
                    reason = "自动关注已关闭，保留用户选择"
                elif ename == "hot_search" and not self.cfg.get("mtask_hot_search_enable", True):
                    reason = "自动热搜已关闭"
                elif ename in ("act_like_hot", "act_like", "like") and not self.cfg.get(
                        "mtask_like_enable", self.cfg.get("like_enable", True)):
                    reason = "任务中心自动点赞已关闭，保留用户选择"
                elif ename.startswith("exchange_") and not self.cfg.get("mtask_external_enable", True):
                    reason = "外部任务访问已关闭"
                elif ename in ("act_like_hot", "act_like", "like"):
                    reason = "待执行推荐博文点赞并核验任务进度"
                elif ename == "hot_search":
                    reason = "待执行热搜浏览并核验任务进度"
                elif ename == "follow":
                    reason = "待按已开启的关注设置执行并核验任务进度"
                elif ename.startswith("exchange_"):
                    reason = "待访问官方活动入口；对方账号及 App 操作条件仍需实际满足"
                elif ename in BLOCKERS:
                    reason = BLOCKERS[ename]
                elif ename in NATIVE:
                    reason = "尚无已验证的纯 HTTP 执行器，需要 App 原生动作或真实播放证据"
                else:
                    reason = "尚未接入的免费待办，需核实入口和条件"
            if not reason and current == "claimable":
                reason = "任务已完成，奖励待领取或待确认"
            if not reason and current == "completed":
                reason = "已回读完成进度，奖励尚不可领取"
            items.append({"id": tid, "group": group, "ename": ename,
                          "name": self.clean(row.get("name") or ename or "未知任务"),
                          "state": current, "done": number(row.get("num_done")),
                          "total": number(row.get("num"), 1), "reason": reason,
                          "visible": self.find(tid) is not None})
        unavailable = [row for row in items if not row["visible"]
                       and row["id"] not in self.notes and row["id"] not in self.report["verified_claims"]]
        for row in unavailable:
            row["reason"] = "任务入口轮换后暂未出现，本轮未操作，待后续清单重新核验"
        items = [row for row in items if row not in unavailable]
        self.report["unavailable_items"] = unavailable
        self.report["observed_count"] = len(self.observed)
        self.report["items"] = items
        self.report["counts"] = {s: sum(row["state"] == s for row in items)
                                 for s in ("pending", "completed", "claimable", "claimed")}
        self.report["visible_counts"] = {s: sum(row["visible"] and row["state"] == s for row in items)
                                         for s in ("pending", "completed", "claimable", "claimed")}
        self.report["complete"] = bool(items) and self.report["readback_ok"] and all(
            row["state"] == "claimed" for row in items + unavailable)
        return self.report

    def run(self, *, execute=False):
        self.report["mode"] = "run" if execute else "inspect"
        self.connect()
        if not execute:
            self.refresh()
            return self.finish()
        with self._lock():
            self.refresh()
            self.reconcile()
            try:
                self.signin()
            except TaskCenterError as exc:
                self.report["signin"].update(state="unconfirmed", reason=str(exc), reward_confirmed=False)
                self.report["errors"].append(str(exc))
            # Refresh before each phase; a failed read prevents later mutations.
            for names, enabled, action in (
                ({"hot_search"}, self.cfg.get("mtask_hot_search_enable", True), self.hot_search),
                ({"act_like_hot", "act_like", "like"},
                 self.cfg.get("mtask_like_enable", self.cfg.get("like_enable", True)), self.recommended_like),
                ({"follow"}, self.cfg.get("mtask_follow_enable", False), self.follow),
                ({"__click__"}, True, self.click_complete),
            ):
                if not enabled or not self._writes_allowed:
                    continue
                try:
                    self.refresh()
                    for group, initial in list(flat(self.tasks)):
                        row = self.find(str(initial.get("id") or ""))
                        if not row:
                            continue
                        ename = str(row.get("ename") or "")
                        matches = (ename in names
                                   or ("__click__" in names and group != "external" and ename not in BLOCKERS
                                       and (group == "business" or number(row.get("click_completion")) == 1)))
                        if matches and state(row) == "pending":
                            try:
                                action(row)
                            except TaskCenterError as exc:
                                self.report["errors"].append(str(exc))
                                self.notes[str(row.get("id") or "")] = str(exc)
                                self._readback(str(row.get("id") or ""), self.day)
                            if not self._writes_allowed:
                                break
                except TaskCenterError as exc:
                    self.report["errors"].append(str(exc))
                    self.report["readback_ok"] = False
                    self._writes_allowed = False
            if self.cfg.get("mtask_external_enable", True) and self._writes_allowed:
                self.run_external_tasks()
            if self._writes_allowed:
                try:
                    self.refresh()
                    self.claim()
                except TaskCenterError as exc:
                    self.report["errors"].append(str(exc))
                    self.report["readback_ok"] = False
                    self._writes_allowed = False
            if self._writes_allowed and self.report["assets_before"]:
                try:
                    self.read_assets()
                except TaskCenterError as exc:
                    self.report["errors"].append("奖励资产复核失败：" + str(exc))
            return self.finish()


def main(argv=None):
    parser = argparse.ArgumentParser(description="微博任务中心纯 HTTP 脚本；默认只读查询")
    parser.add_argument("--run", action="store_true", help="执行签到、已开启的任务和免费领奖")
    parser.add_argument("--output", type=Path, help="保存不含 Cookie、会话参数或跳转链接的 JSON 报告")
    args = parser.parse_args(argv)
    from modules.signin import core
    client = None
    try:
        client = TaskCenter(core.load_config()["weibo"])
        report = client.run(execute=args.run)
        code = 0 if not report["errors"] else 2
    except (TaskCenterError, OSError) as exc:
        if client is not None:
            report = client.finish()
            report["error"] = client.clean(exc)
        else:
            report = {"mode": "run" if args.run else "inspect", "error": str(exc), "verified_claims": []}
        code = 2
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
