#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""酷狗音乐 · 每日领 VIP / 乐迷团

签名与参数拼装移植自 MakcRe/KuGouMusicApi（MIT）的 util/helper.js 与 util/request.js。
三套签名都在这里，别混用：

- android：md5(salt + 排序好的 k=v + body + salt)，salt = OIlwieks28dk2k092lksi2UIkp
  网关（gateway.kugou.com）绝大多数接口用这个。
- web：同上但 salt 换成 NVPh5oo715z5DIWAeQlhMDsWXXQV4hwt，乐迷团那组 /youth/v1/ut/*
  用这个，且 token 要先做一次 RSA 无填充加密再拼 "h5" 前缀。

实测口径（照 develop202/GeXyu 两个在跑的签到脚本对过）：
- /youth/v2/report/listen_song 返回 status=1 表示领到，error_code=130012 表示今天已领。
- /youth/v1/ad/play_report 返回 status=1 表示领到，error_code=30002 表示次数用光。
- 只要 Cookie 里有 token + userid 就能调通，dfid 用 "-" 也行，
  mid 由 calculateMid(guid) 自己算（十进制的大整数，不是 hex）。
"""
from __future__ import annotations

import hashlib
import json
import random
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from cryptography.hazmat.primitives.serialization import load_pem_public_key

from app.paths import DATA_ROOT

VERSION = "1.2.0"

HOME = DATA_ROOT / "kugou"
HOME.mkdir(parents=True, exist_ok=True)
CONFIG_PATH = HOME / "config.json"
STATE_PATH = HOME / "state.json"

BASE = "https://gateway.kugou.com"

SALT_ANDROID = "OIlwieks28dk2k092lksi2UIkp"
SALT_WEB = "NVPh5oo715z5DIWAeQlhMDsWXXQV4hwt"

APPID_STD, CLIENTVER_STD = 1005, 20489
APPID_LITE, CLIENTVER_LITE = 3116, 11440
# The early concept-version check-in API is bound to a separate app identity.
APPID_CONCEPT_SIGN, CLIENTVER_CONCEPT_SIGN = 3114, 11594
SRCAPPID = 2919

# 乐迷勋章（守护值）接口。和乐迷团 /youth/v1/ut/* 是两个系统：
# 勋章走 singerdiscussgo.kugou.com，appid 用账号自己的（标准版 1005），
# token 直传（不用 h5+RSA 包装），签名是 web 盐、clienttime 毫秒、body 参与签名。
MEDAL_HOST = "https://singerdiscussgo.kugou.com"
MEDAL_APPID_STD, MEDAL_APPID_LITE = 1005, 3116
MEDAL_CLIENTVER = "20000"

# 活动/小游戏接口走 gateway.kugou.com，但和勋章接口共用同一个标准版 App 身份：
# 实测 appid 1000 / 20929 + iOS TuiBiWeb 头会被网关判 20017 / 20018（等价于登录态失效）。
ACTIVITY_APPID_STD, ACTIVITY_CLIENTVER_STD = MEDAL_APPID_STD, MEDAL_CLIENTVER
SCRATCH_ACTIVITY_ID = 1

# 乐迷勋章 H5 小游戏的接口（都在 gateway.kugou.com/singerdiscussgo/v1/game/*）。
# 页面按“简单→普通→困难”的顺序生成关卡选项，每个难度对应一套翻牌布局；
# 最少步数 = 卡牌对数：16 张=8 步、20 张=10 步、30 张=15 步（均落在最高奖励档内）。
GAME_PUZZLE_TYPE = "puzzle"
GAME_FLIP_CARD_TYPE = "flip_card"
FLIP_CARD_MIN_STEPS = {1: 8, 2: 10, 3: 15}

UA = "Android15-1070-11083-46-0-DiscoveryDRADProtocol-wifi"
UA_LISTEN = "Android13-1070-10566-201-0-ReportPlaySongToServerProtocol-wifi"

KG_HEADERS = {"kg-rc": "1", "kg-thash": "5d816a0", "kg-rec": "1",
              "kg-rf": "B9EDA08A64250DEFFBCADDEE00F8F25F"}

# 乐迷团接口把 token 再包一层：明文 "moc.uoguk.59::" + token，补零到 128 字节，
# 用公钥做无填充 RSA（pow(m, e, n)）后转大写 hex，前面加 "h5"。
TOKEN_PREFIX = "moc.uoguk.59::"
# 账号接口（/v3/get_my_info）用标准版公钥，乐迷团 /youth/v1/ut/* 用概念版公钥。
# 两个公钥对应两套密钥，用混了会拿到 error_code 20006「参数错误」。
STD_PUBKEY = (
    "-----BEGIN PUBLIC KEY-----\n"
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDIAG7QOELSYoIJvTFJhMpe1s/g"
    "bjDJX51HBNnEl5HXqTW6lQ7LC8jr9fWZTwusknp+sVGzwd40MwP6U5yDE27M/X1+"
    "UR4tvOGOqp94TJtQ1EPnWGWXngpeIW5GxoQGao1rmYWAu6oi1z9XkChrsUdC6DJE"
    "5E221wf/4WLFxwAtRQIDAQAB\n"
    "-----END PUBLIC KEY-----"
)
LITE_PUBKEY = (
    "-----BEGIN PUBLIC KEY-----\n"
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDECi0Np2UR87scwrvTr72L6oO0"
    "1rBbbBPriSDFPxr3Z5syug0O24QyQO8bg27+0+4kBzTBTBOZ/WWU0WryL1JSXRTX"
    "LgFVxtzIY41Pe7lPOgsfTCn5kZcvKhYKJesKnnJDNr5/abvTGf+rHG3YRwsCHcQ0"
    "8/q6ifSioBszvb3QiwIDAQAB\n"
    "-----END PUBLIC KEY-----"
)

# 未登录类错误码（GeXyu/kgcheckin README 的已知错误码表）
LOGIN_CODES = {51002, 20018}

DEFAULT_CONFIG = {
    "cookie": "",
    "web_cookie": "",             # 网页登录态，勋章 H5 用这一份
    "userid": "",
    "token": "",
    "concept_sign_userid": "",
    "concept_sign_token": "",
    "concept_sign_thash": "",
    "mid": "",
    "dfid": "-",
    "platform": "standard",       # standard | lite
    "listen_enable": True,        # 听歌领 VIP
    "ad_enable": True,            # 看广告领 VIP
    "ad_times": 8,
    "ad_gap": 30,                 # 每次领 VIP 之间等多久（秒）
    "gap_min": 2.0,
    "gap_max": 4.0,
    "medal_enable": True,          # 乐迷勋章 · 每日守护
    "medal_tasks_enable": True,    # 勋章页任务（分享/日历/点赞）
    "medal_task_ids": None,        # 手动勾选要执行的勋章任务
    "auto_all_nonpaid": True,      # 自动执行已支持的免费任务，含活动抽奖/免费领奖，不执行付费任务
    "medal_singer_id": "188254",  # 守护的歌手 id（默认封茗囧菌）
    "concept_sign_enable": False,   # 酷狗概念版早期每日签到（需单独点击或执行任务）
}

class KugouError(Exception):
    def __init__(self, msg: str, code: int | None = None):
        super().__init__(msg)
        self.code = code

# ---------------------------------------------------------------- 签名

def md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()

def _pairs(params: dict) -> str:
    """按键名字典序拼接 k=v。"""
    return "".join(f"{key}={params[key]}" for key in sorted(params))

def sign_android(params: dict, data: str = "") -> str:
    return md5(f"{SALT_ANDROID}{_pairs(params)}{data}{SALT_ANDROID}")

def sign_web(params: dict, data: str = "") -> str:
    return md5(f"{SALT_WEB}{_pairs(params)}{data}{SALT_WEB}")

def calc_mid(guid: str) -> str:
    """mid 不是 hex，是 md5(guid) 当 16 进制大整数转成十进制。"""
    return str(int(md5(guid), 16))

def rsa_raw_hex(text: str, pem: str = "") -> str:
    """无填充 RSA：明文补零到密钥长度后直接 pow(m, e, n)。"""
    key = load_pem_public_key((pem or STD_PUBKEY).encode())
    nums = key.public_numbers()
    size = key.key_size // 8
    raw = text.encode("utf-8")
    if len(raw) > size:
        raise KugouError("token 太长，RSA 装不下")
    m = int.from_bytes(raw.ljust(size, b"\x00"), "big")
    return format(pow(m, nums.e, nums.n), "x").zfill(size * 2)

# ---------------------------------------------------------------- 配置

_cfg_lock = threading.Lock()

def _valid_concept_thash(value: str) -> bool:
    value = str(value or "").strip().upper()
    return len(value) == 16 and all(char in "0123456789ABCDEF" for char in value)

def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        if CONFIG_PATH.exists():
            saved = json.loads(CONFIG_PATH.read_text("utf-8"))
            if isinstance(saved, dict):
                cfg.update({k: v for k, v in saved.items() if k in cfg})
    except Exception:
        pass
    from modules.account_center import cookies as cookie_accounts
    credential_fields = (
        "cookie", "web_cookie", "userid", "token", "mid", "dfid",
        "concept_sign_userid", "concept_sign_token", "concept_sign_thash", "platform",
    )
    cookie_accounts.migrate_legacy(
        "kugou", {key: cfg.get(key, "") for key in credential_fields})
    account_id = cookie_accounts.active_account_id("kugou")
    if account_id or cookie_accounts.was_managed("kugou"):
        credentials = cookie_accounts.get_credentials("kugou", account_id)
        for key in credential_fields:
            if key in credentials:
                cfg[key] = credentials[key]
            elif key != "platform":
                cfg[key] = ""
    changed = False
    if not cfg.get("mid"):
        cfg["mid"] = calc_mid(str(uuid.uuid4()))
        changed = True
    # Older builds randomized kg-thash for every request. Keep a single valid
    # fingerprint for credentials already on disk so they can be retried safely.
    if (cfg.get("concept_sign_token")
            and not _valid_concept_thash(cfg.get("concept_sign_thash"))):
        cfg["concept_sign_thash"] = secrets.token_hex(8).upper()
        changed = True
    if changed:
        save_config(cfg)
    return cfg

def save_config(cfg: dict):
    from modules.account_center import cookies as cookie_accounts
    credential_fields = (
        "cookie", "web_cookie", "userid", "token", "mid", "dfid",
        "concept_sign_userid", "concept_sign_token", "concept_sign_thash", "platform",
    )
    account_id = cookie_accounts.active_account_id("kugou")
    credentials = {key: cfg.get(key, "") for key in credential_fields}
    if account_id or any(credentials.get(key) for key in
                         ("cookie", "web_cookie", "token", "concept_sign_token")):
        cookie_accounts.set_credentials("kugou", credentials, source="settings")
    with _cfg_lock:
        HOME.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")

def load_state() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def save_state(data: dict):
    try:
        STATE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    except OSError:
        pass

def parse_cookie(text: str) -> dict:
    out = {}
    for part in (text or "").replace("\r", ";").replace("\n", ";").split(";"):
        part = part.strip()
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip():
                out[k.strip()] = v.strip()
    return out

def kugoo_fields(cookie: str) -> dict:
    """网页登录后凭据塞在 KuGoo 这个 cookie 里，格式是 a=b&c=d，不是分号。

    KugooID 就是 userid，t 是网页 token。注意这个 token 调 App 接口会 20006，
    只在不方便扫码时用来兜底显示，真正能用的还是扫码拿的那个。
    """
    ck = parse_cookie(cookie)
    inner = {}
    for part in (ck.get("KuGoo") or "").split("&"):
        if "=" in part:
            k, v = part.split("=", 1)
            inner[k.strip()] = v.strip()
    return {
        "userid": inner.get("KugooID") or ck.get("KugooID") or "",
        "token": inner.get("t") or ck.get("t") or "",
        "mid": ck.get("mid") or inner.get("mid") or "",
        "dfid": ck.get("dfid") or inner.get("dfid") or "",
    }

def norm_cookie(text: str) -> str:
    text = (text or "").strip()
    if text.lower().startswith("cookie:"):
        text = text[7:]
    return "; ".join(f"{k}={v}" for k, v in parse_cookie(text).items())

def today_str() -> str:
    return time.strftime("%Y-%m-%d")

def _decode(raw: bytes) -> str:
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")

# ---------------------------------------------------------------- 客户端

class Client:
    def __init__(self, cookie: str, userid: str = "", token: str = "",
                 mid: str = "", dfid: str = "-", platform: str = "standard",
                 log=None):
        self.log = log or (lambda *_: None)
        ck = parse_cookie(cookie)
        kg = kugoo_fields(cookie)
        self.token = str(token or ck.get("token") or kg["token"] or "").strip()
        self.userid = str(userid or ck.get("userid") or kg["userid"] or "").strip()
        if not self.token:
            raise KugouError(
                "Cookie 里没有 token，这份不是登录态。"
                "请在浏览器登录 kugou.com 后重新复制整行 Cookie，或直接用快捷登录。")
        if not self.userid.isdigit():
            raise KugouError("读不到 userid，请在设置里手动填一下（纯数字）")
        self.cookie = norm_cookie(cookie)
        self.mid = str(mid or "").strip() or kg["mid"] or calc_mid(str(uuid.uuid4()))
        self.dfid = str(dfid or "-").strip() or kg["dfid"] or "-"
        lite = str(platform or "standard").lower() == "lite"
        self.appid = APPID_LITE if lite else APPID_STD
        self.clientver = CLIENTVER_LITE if lite else CLIENTVER_STD

    # ---- 底层
    def _send(self, path, params=None, data=None, method="GET", headers=None,
              sign="android", base=BASE):
        now = int(time.time())
        p = {
            "dfid": self.dfid, "mid": self.mid, "uuid": "-",
            "appid": self.appid, "clientver": self.clientver,
            "clienttime": now,
        }
        if self.token:
            p["token"] = self.token
        if self.userid:
            p["userid"] = self.userid
        p.update(params or {})

        body = None
        if data is not None:
            body = data if isinstance(data, str) else json.dumps(
                data, separators=(",", ":"), ensure_ascii=False)

        hdrs = {
            "User-Agent": UA,
            "dfid": str(p["dfid"]),
            "clienttime": str(p["clienttime"]),
            "mid": str(p["mid"]),
            "Cookie": self.cookie,
            **KG_HEADERS,
        }
        if body is not None:
            hdrs["Content-Type"] = "application/json; charset=utf-8"
        hdrs.update(headers or {})

        if sign == "android":
            p["signature"] = sign_android(p, body or "")
        elif sign == "web":
            p["signature"] = sign_web(p, body or "")

        url = base + path + "?" + urllib.parse.urlencode(p)
        req = urllib.request.Request(
            url, data=body.encode("utf-8") if body is not None else None,
            headers=hdrs, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            if not raw:
                raise KugouError(f"{path} 返回 HTTP {exc.code}")
        except Exception as exc:  # noqa: BLE001
            raise KugouError(f"请求失败：{exc}")
        try:
            payload = json.loads(_decode(raw))
        except Exception:
            raise KugouError(f"接口返回的不是 JSON：{_decode(raw)[:150]}")
        code = _int(payload.get("error_code"))
        if code in LOGIN_CODES:
            raise KugouError("登录态失效了，重新快捷登录一次", code)
        return payload

    # ---- 账号
    def my_info(self) -> dict:
        pk = rsa_raw_hex(json.dumps(
            {"token": self.token, "clienttime": int(time.time())},
            separators=(",", ":"))).upper()
        return self._send(
            "/v3/get_my_info", params={"plat": 1},
            data={"visit_time": int(time.time()), "usertype": 1,
                  "p": pk, "userid": int(self.userid)},
            method="POST", headers={"x-router": "usercenter.kugou.com"})

    # ---- 领 VIP
    def listen_song(self) -> dict:
        return self._send(
            "/youth/v2/report/listen_song",
            params={"clientver": 10566},
            data={"mixsongid": 666075191},
            method="POST", headers={"User-Agent": UA_LISTEN})

    def ad_vip(self) -> dict:
        now = int(time.time() * 1000)
        return self._send(
            "/youth/v1/ad/play_report",
            data={"ad_id": 12307537187,
                  "play_end": now, "play_start": now - 30000},
            method="POST")

    # ---- 乐迷团（web 签名 + h5 token）
    def _send_team(self, path: str, with_period: bool = False,
                   period_id: str = "") -> dict:
        now_ms = int(time.time() * 1000)
        p = {
            "srcappid": SRCAPPID, "clientver": self.clientver,
            "clienttime": now_ms, "mid": self.mid, "uuid": "-",
            "dfid": self.dfid, "appid": self.appid,
            "userid": int(self.userid),
            "token": "h5" + rsa_raw_hex(TOKEN_PREFIX + self.token, LITE_PUBKEY).upper(),
        }
        if with_period:
            p["period_id"] = period_id
        p["signature"] = sign_web(p)
        url = BASE + path + "?" + urllib.parse.urlencode(p)
        hdrs = {
            "User-Agent": UA,
            "Host": "gateway.kugou.com",
            "dfid": self.dfid,
            "clienttime": str(now_ms),
            "mid": self.mid,
            "Cookie": self.cookie,
            **KG_HEADERS,
        }
        req = urllib.request.Request(url, headers=hdrs, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            if not raw:
                raise KugouError(f"乐迷团接口返回 HTTP {exc.code}")
        except Exception as exc:  # noqa: BLE001
            raise KugouError(f"乐迷团接口请求失败：{exc}")
        try:
            return json.loads(_decode(raw))
        except Exception:
            raise KugouError(f"乐迷团接口返回的不是 JSON：{_decode(raw)[:150]}")

    def period_info(self) -> dict:
        return self._send_team("/youth/v1/ut/get_period_info")

    def team_info(self, period_id: str = "") -> dict:
        return self._send_team("/youth/v1/ut/get_my_team_info",
                               with_period=bool(period_id), period_id=period_id)

    def user_status(self, period_id: str = "") -> dict:
        return self._send_team("/youth/v1/ut/get_user_status",
                               with_period=bool(period_id), period_id=period_id)


def concept_token(token: str) -> str:
    """概念版 youth H5 接口使用 h5 + RSA 包装后的 token。"""
    token = str(token or "").strip()
    if not token:
        return ""
    if (token.lower().startswith("h5") and len(token) == 258
            and all(char in "0123456789abcdefABCDEF" for char in token[2:])):
        return token
    return "h5" + rsa_raw_hex(TOKEN_PREFIX + token, LITE_PUBKEY).upper()


class ConceptSignClient:
    """酷狗概念版早期每日签到接口。

    这套接口和现有 VIP/乐迷勋章接口的 appid、时间戳和路径都不同，
    因此单独维护，避免误把秒级请求参数带到签到接口。
    """

    APPID = 3114
    CLIENTVER = 11594
    SOURCE = "-"
    STATE_PATH = "/yutc/youth/v1/task/sign_state"
    RISK_PATH = "/yutc/youth/v1/task/check_risk"
    SIGN_PATH = "/yutc/youth/v1/task/signon"

    def __init__(self, cfg: dict, log=None):
        cfg = cfg or {}
        self.log = log or (lambda *_: None)
        self.userid = str(cfg.get("concept_sign_userid") or "").strip()
        self.raw_token = str(cfg.get("concept_sign_token") or "").strip()
        # The QR endpoint returns the app token accepted by the early task APIs.
        # H5/RSA wrapping is used by the separate /youth/v1/ut team endpoints.
        self.token = self.raw_token
        self.thash = str(cfg.get("concept_sign_thash") or "").strip().upper()
        if not _valid_concept_thash(self.thash):
            self.thash = secrets.token_hex(8).upper()
        self.mid = str(cfg.get("mid") or "").strip()
        self.dfid = str(cfg.get("dfid") or "-").strip() or "-"
        if not self.raw_token:
            raise KugouError("请先点击“概念版扫码登录”，获取签到专用登录态")
        if not self.userid.isdigit():
            raise KugouError("概念版签到专用登录态缺少 userid，请重新扫码登录")
        if not self.mid:
            self.mid = calc_mid(str(uuid.uuid4()))

    def _params(self, *, source: str | None = None,
                signature_data: str = "", **extra) -> dict:
        now_ms = int(time.time() * 1000)
        params = {
            "appid": self.APPID,
            "srcappid": SRCAPPID,
            "from": "client",
            "source": self.SOURCE if source is None else str(source),
            "clientver": self.CLIENTVER,
            "clienttime": now_ms,
            "mid": self.mid,
            "uuid": self.mid,
            "dfid": self.dfid,
            "userid": self.userid,
            "token": self.token,
        }
        params.update(extra)
        params["signature"] = sign_web(params, signature_data)
        return params

    def _request(self, path: str, *, params: dict, method: str = "GET",
                 body: dict | None = None) -> dict:
        payload = None
        if body is not None:
            payload = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
        # Authenticate with the QR-issued token in the query and kg-fake user
        # header. Do not copy it into a Cookie. kg-rf/kg-thash are request
        # fingerprints, rather than the unrelated fixed values used elsewhere.
        headers = {
            "Accept": "*/*",
            "Accept-Language": "zh-Hans-CN;q=1, en-CN;q=0.9",
            "User-Agent": "IPhone-11594-WebACKGetData",
            "UNI-UserAgent": "iOS18.2.1-Phone11594-1009-0-3gnet",
            "Host": "gateway.kugou.com",
            "Connection": "keep-alive",
            "kg-fake": self.userid,
            "kg-rc": "1",
            "kg-rec": "1",
            "kg-rf": secrets.token_hex(4),
            "kg-thash": self.thash.lower(),
        }
        if payload is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        url = BASE + path + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            url, data=payload.encode("utf-8") if payload is not None else None,
            headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            if not raw:
                raise KugouError(f"概念版签到接口返回 HTTP {exc.code}")
        except Exception as exc:  # noqa: BLE001
            # The request URL includes an auth token; keep transport exceptions out of UI/log text.
            raise KugouError("概念版签到请求失败，请检查网络后重试")
        try:
            result = json.loads(_decode(raw))
        except Exception:
            raise KugouError("概念版签到接口返回格式异常")
        if not isinstance(result, dict):
            raise KugouError("概念版签到接口返回格式异常")
        return result

    def sign_state(self) -> dict:
        result = self._request(self.STATE_PATH, params=self._params())
        if _int(result.get("status")) != 1:
            errcode = _int(result.get("errcode")) or None
            detail = result.get("error") or result.get("error_msg") or "未知错误"
            code_note = f" (errcode={errcode})" if errcode is not None else ""
            raise KugouError(
                f"读取概念版签到状态失败：{detail}{code_note}", errcode)
        data = result.get("data") or {}
        items = data.get("list") or []
        today = next((x for x in items if _int(x.get("today")) == 1), None)
        if not isinstance(today, dict):
            raise KugouError("签到接口没有返回当天条目")
        return {
            "signed": _int(today.get("state")) == 1,
            "today": today,
            "list": items,
            "profile": data.get("profile") or {},
            "award_coins": _int(today.get("award_coins")),
        }

    def check_risk(self) -> dict:
        params = self._params(taskid=100001)
        result = self._request(self.RISK_PATH, params=params)
        if _int(result.get("status")) != 1:
            raise KugouError(
                "概念版签到需要完成客户端风控验证，已停止提交",
                _int(result.get("errcode")) or None)
        return result

    def signon(self, code: str, source: str | None = None) -> dict:
        if not str(code or "").strip():
            raise KugouError("签到缺少当天 code")
        body = {
            "code": str(code),
            "source": self.SOURCE if source is None else str(source),
        }
        # Other Kugou POST APIs in this client sign the exact compact JSON
        # payload after the sorted query parameters. Keep the bytes identical
        # between signature generation and the transmitted request body.
        signature_data = json.dumps(
            body, separators=(",", ":"), ensure_ascii=False)
        params = self._params(source=source, signature_data=signature_data)
        result = self._request(
            self.SIGN_PATH, params=params, method="POST",
            body=body)
        return result

# ---------------------------------------------------------------- 乐迷勋章（守护值）
#
# 勋章系统和乐迷团（/youth/v1/ut/*）完全独立：
#   GET  /v1/task/progress_list   任务列表 + 等级/守护值/排名（classify_id = 歌手 id）
#   POST /v1/task/finish/sign_in  每日守护，body {"singer_id": <歌手id>}
#   POST /v1/task/finish/sign_in_additional  追加守护（App 里要"看视频"），
#        body {"singer_id": id, "auth_sign": md5(f"{userid}_{singer_id}_{clienttimems}")}
# 签名规则：web 盐、clienttime 用毫秒、uuid=mid、POST 时 JSON body 参与 md5。
# 20217 = token 不属于这个 appid（要换回 1005）；30008 = auth_sign 算法不对。

class MedalClient:
    def __init__(self, userid: str, token: str, mid: str = "",
                 dfid: str = "-", log=None):
        self.log = log or (lambda *_: None)
        self.userid = str(userid or "").strip()
        self.token = str(token or "").strip()
        if not self.token or not self.userid.isdigit():
            raise KugouError("勋章接口需要 userid + token（扫码登录拿的那种）")
        self.mid = str(mid or "").strip() or calc_mid(str(uuid.uuid4()))
        self.dfid = str(dfid or "-").strip() or "-"
        # 实测：勋章接口只认账号自己的 appid（标准版 1005），
        # 传 1058/1014 会报 20017 invalid signature，概念版 3116 没验证过。
        self.appid = MEDAL_APPID_STD
        self.clientver = MEDAL_CLIENTVER

    def _headers(self, *, has_body: bool) -> dict:
        headers = {
            "User-Agent": UA,
            "Content-Type": "application/json; charset=utf-8",
            "Cookie": f"token={self.token}; userid={self.userid}",
        }
        if not has_body:
            headers.pop("Content-Type", None)
        return headers

    def _timestamp(self) -> int:
        """clienttime 参数：勋章接口用毫秒，H5 小游戏接口用秒。"""
        return int(time.time() * 1000)

    def _call(self, path: str, params: dict | None = None,
              data: dict | None = None, host: str | None = None) -> dict:
        now_ms = self._timestamp()
        p = {
            "appid": self.appid, "clientver": self.clientver,
            "clienttime": now_ms, "mid": self.mid, "uuid": self.mid,
            "dfid": self.dfid, "srcappid": SRCAPPID,
            "userid": self.userid, "token": self.token,
        }
        p.update(params or {})
        body = ""
        if data is not None:
            body = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
        p["signature"] = sign_web(p, body)
        base = (host or MEDAL_HOST).rstrip("/")
        url = base + "/" + path.lstrip("/") + "?" + urllib.parse.urlencode(p)
        req = urllib.request.Request(
            url, data=body.encode("utf-8") if data is not None else None,
            method="POST" if data is not None else "GET",
            headers=self._headers(has_body=data is not None))
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            if exc.code == 404:
                raise KugouError(f"该任务没有可用接口（HTTP 404）：{path}", 404)
            if not raw:
                raise KugouError(f"勋章接口返回 HTTP {exc.code}", exc.code)
        except Exception as exc:  # noqa: BLE001
            raise KugouError(f"勋章接口请求失败：{exc}")
        try:
            payload = json.loads(_decode(raw))
        except Exception:
            raise KugouError(f"勋章接口返回的不是 JSON：{_decode(raw)[:150]}")
        code = _int(payload.get("errcode"))
        if code == 20017:
            raise KugouError("勋章接口认证失败（20017）：登录 token 可能与标准版接口不匹配或已失效。"
                             "请将接口版本设为标准版后，用“App 扫码登录”重新登录。", code)
        if code in LOGIN_CODES:
            raise KugouError("登录态失效了，重新快捷登录一次", code)
        return payload

    # ---- 只读
    def progress_list(self, classify_id: str) -> dict:
        return self._call("/v1/task/progress_list",
                          {"type": "singer_energy", "classify_id": str(classify_id)})

    # ---- 执行
    def sign_in(self, singer_id: int) -> dict:
        return self._call("/v1/task/finish/sign_in",
                          data={"singer_id": int(singer_id)})

    def sign_in_additional(self, singer_id: int) -> dict:
        now_ms = int(time.time() * 1000)
        auth = md5(f"{self.userid}_{int(singer_id)}_{now_ms}")
        return self._call("/v1/task/finish/sign_in_additional",
                          data={"singer_id": int(singer_id), "auth_sign": auth})

    # ---- 勋章页任务
    def task_finish(self, task_type: str, data: dict) -> dict:
        return self._call("/v1/task/finish/" + task_type, data=data)

    def fans_rank(self, singer_id: int) -> dict:
        return self._call("/v1/task/fans_integral_rank", params={
            "singer_id": int(singer_id), "classify_id": int(singer_id),
            "type": "singer_energy", "page": 1, "page_size": 20})

    def like_fan(self, singer_id: int, liked_user_id: int, user_id: int) -> dict:
        return self._call("/v1/task/finish/fans_like", data={
            "singer_id": int(singer_id), "liked_user_id": int(liked_user_id),
            "user_id": int(user_id), "like": 1})

    def outside_finish(self, task_id: str, singer_id: int,
                       event_id: str = "") -> dict:
        """通用任务上报（H5/App 外部动作）。实测每次 +1 次完成次数。"""
        body = {
            "task_id": str(task_id),
            "singer_id": int(singer_id),
            "classify_id": int(singer_id),
            "event_id": event_id or f"{int(time.time() * 1000)}_{task_id}_{self.userid}",
        }
        return self._call("/v2/task/outside_finish", data=body)


class KugouActivityClient(MedalClient):
    """乐迷福利盲盒、应援包与刮刮乐活动接口（gateway.kugou.com）。

    活动接口与勋章接口共用标准版身份（appid 1005 / clientver 20000 + Android
    UA、Cookie、毫秒 clienttime）。早期抓包里的 iOS TuiBiWeb 身份（1000/20929）
    调这些路由会被网关判 20017/20018，等价于登录态失效，因此不再使用。
    Only captured read/claim/draw routes are implemented; ad completion and
    welfare-box opening require genuine app callbacks not present in HTTP data.
    """

    def scratch_task_list(self, singer_id: int,
                          activity_id: int = SCRATCH_ACTIVITY_ID) -> dict:
        return self._call(
            "/singerdiscussgo/v1/scratch_card/task_list",
            data={"singer_id": int(singer_id),
                  "activity_id": int(activity_id)},
            host=BASE)

    def claim_scratch_chance(self, singer_id: int,
                             activity_id: int = SCRATCH_ACTIVITY_ID) -> dict:
        return self._call(
            "/singerdiscussgo/v1/scratch_card/finish_fans_task_chance",
            data={"singer_id": int(singer_id),
                  "activity_id": int(activity_id)},
            host=BASE)

    def scratch_off(self, singer_id: int,
                    activity_id: int = SCRATCH_ACTIVITY_ID) -> dict:
        return self._call(
            "/singerdiscussgo/v1/scratch_card/scratch_off",
            data={"singer_id": int(singer_id),
                  "activity_id": int(activity_id)},
            host=BASE)

    def welfare_box_task_list(self, singer_id: int) -> dict:
        return self._call(
            "/singerdiscussgo/v1/ad_mystery/task_list",
            params={"singer_id": int(singer_id)},
            host=BASE)

    def welfare_box_info(self, singer_id: int) -> dict:
        return self._call(
            "/singerdiscussgo/v1/ad_mystery/info",
            params={"singer_id": int(singer_id)},
            host=BASE)

    def welfare_box_lottery(self, singer_id: int) -> dict:
        return self._call(
            "/singerdiscussgo/v1/ad_mystery/lottery",
            data={"singer_id": int(singer_id)},
            host=BASE)

    def battlepass_info(self, singer_id: int, activity_id: str = "") -> dict:
        return self._call(
            "/singerdiscussgo/v1/battlepass/info",
            params={"singer_id": int(singer_id), "activity_id": str(activity_id)},
            host=BASE)

    def battlepass_task_list(self, singer_id: int, activity_id: str,
                             module: int = 2) -> dict:
        return self._call(
            "/singerdiscussgo/v1/battlepass/task_list",
            params={"singer_id": int(singer_id),
                    "activity_id": str(activity_id), "module": int(module)},
            host=BASE)

    def battlepass_receive(self, singer_id: int, activity_id: str,
                           user_id: int, privileges: list | None = None,
                           mode: int = 1) -> dict:
        return self._call(
            "/singerdiscussgo/v1/battlepass/receive",
            data={"singer_id": int(singer_id),
                  "activity_id": str(activity_id),
                  "user_id": int(user_id),
                  "privileges": list(privileges or []),
                  "mode": int(mode)},
            host=BASE)

class KugouGameClient(MedalClient):
    """乐迷勋章 H5 小游戏（拼图挑战 / 皮肤配对挑战）接口。

    H5 页面走 gateway.kugou.com：参数同样带 srcappid=2919 并用 web 盐签名，
    但 clienttime 用秒（毫秒会被网关判 20006 invalid signature）。身份和勋章
    接口相同：appid 1005 / clientver 20000 / Android UA + Cookie。
    """

    def _timestamp(self) -> int:
        return int(time.time())

    def game_config(self, union_game_id: str, singer_id: int) -> dict:
        return self._call(
            "/singerdiscussgo/v1/game/config",
            params={"union_game_id": str(union_game_id),
                    "singer_id": int(singer_id)},
            host=BASE)

    def game_start(self, union_game_id: str, singer_id: int) -> dict:
        return self._call(
            "/singerdiscussgo/v1/game/start",
            data={"union_game_id": str(union_game_id),
                  "singer_id": int(singer_id)},
            host=BASE)

    def game_complete_level(self, union_game_id: str, session_id: str,
                            singer_id: int, level_id: str,
                            flip_card: dict | None = None) -> dict:
        body = {"union_game_id": str(union_game_id),
                "session_id": str(session_id),
                "singer_id": int(singer_id),
                "level_id": str(level_id)}
        if flip_card:
            body["flip_card"] = {
                "difficulty_id": str(flip_card.get("difficulty_id") or ""),
                "completed_steps": max(0, _int(flip_card.get("completed_steps")) or 0),
            }
        return self._call(
            "/singerdiscussgo/v1/game/completed_level",
            data=body, host=BASE)

    def game_reward_bonus(self, union_game_id: str, session_id: str,
                          singer_id: int, level_id: str, reward_id: str) -> dict:
        return self._call(
            "/singerdiscussgo/v1/game/level_reward_bonus",
            data={"union_game_id": str(union_game_id),
                  "session_id": str(session_id),
                  "singer_id": int(singer_id),
                  "level_id": str(level_id),
                  "reward_id": str(reward_id)},
            host=BASE)

def medal_of(payload: dict) -> dict:
    """progress_list 的返回压成 UI 好用的形状。"""
    data = (payload or {}).get("data") or {}
    uls = data.get("user_level_status") or {}
    tasks = ((data.get("medal_task_data") or {}).get("task_list")) or []
    rows = [
        {"name": _str(t.get("name")), "task_id": _str(t.get("task_id")),
         "finish": _int(t.get("finish_times")) or 0,
         "need": _int(t.get("times")) or 1,
         "integral": _int(t.get("integral")) or 0,
         "url": _str((t.get("btn") or {}).get("url"))}
        for t in tasks
    ]
    done = sum(1 for t in rows if t["finish"] >= t["need"])
    return {
        "level": _int(uls.get("level")) or 0,
        "integral": _int(uls.get("cur_integral")) or 0,
        "today": _int(uls.get("today_integral")) or 0,
        "signed": _int(uls.get("has_singer_sign")) == 1,
        "follow_day": _int(uls.get("follow_day")) or 0,
        "rank": _str(uls.get("rank") or "—"),
        "task_done": done,
        "task_total": len(rows),
        "tasks": rows,
    }

def _activity_task_rows(rows) -> list[dict]:
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        return []
    result = []
    for task in rows:
        if not isinstance(task, dict):
            continue
        finish = max(0, _int(task.get("finish_times")) or 0)
        need = max(0, _int(task.get("times")) or 0)
        result.append({
            "task_id": _str(task.get("task_id")),
            "name": _str(task.get("name") or task.get("title")),
            "finish": finish,
            "need": need,
            "task_status": _int(task.get("task_status")) or 0,
            "tasks": _activity_task_rows(task.get("sec_tasks")),
        })
    return result

def _activity_response_data(payload: dict, label: str):
    if not isinstance(payload, dict):
        raise KugouError(f"{label}接口返回格式无效")
    code = _int(payload.get("errcode"))
    status = _int(payload.get("status"))
    if code != 0 or status != 1:
        message = _str(payload.get("errmsg") or payload.get("error") or "接口未确认成功")
        code_note = f" (errcode={code})" if code is not None else ""
        raise KugouError(f"{label}失败：{message}{code_note}", code)
    data = payload.get("data")
    return data if isinstance(data, (dict, list)) else {}

def _activity_data(payload: dict, label: str) -> dict:
    data = _activity_response_data(payload, label)
    return data if isinstance(data, dict) else {}

# ---------------------------------------------------------------- 小工具

def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None

def _str(v):
    return "" if v is None else str(v)

def profile_of(info: dict) -> dict:
    """/v3/get_my_info 的结构：data 里放昵称、头像、busi_vip 到期时间。"""
    data = info.get("data") or {}
    vip_end = ""
    for item in (data.get("busi_vip") or []):
        end = item.get("vip_end_time") or item.get("end_time") or ""
        if end and end > vip_end:
            vip_end = end
    return {
        "nickname": _str(data.get("nickname")),
        "userid": _str(data.get("userid") or data.get("kugouid")),
        "avatar": _str(data.get("pic") or data.get("avatar")),
        "vip_end": vip_end,
        "vip_type": _int(data.get("vip_type")),
    }

def claim_result(payload: dict) -> tuple[bool, str]:
    """把接口返回翻译成「领到了 / 今天已领 / 用光了 / 失败」。"""
    code = _int(payload.get("error_code"))
    if _int(payload.get("status")) == 1:
        return True, "领取成功"
    if code == 130012:
        return True, "今天已经领过了"
    if code == 30002:
        return False, "今天次数已经用光"
    return False, _str(payload.get("error_msg") or payload.get("msg")
                       or payload.get("error") or f"失败（error_code={code}）")

def progress_of(state: dict) -> dict:
    """当天进度。接口没有「查今天领没领」的读接口，所以只能自己记账。"""
    p = state.get("progress") or {}
    if p.get("date") != today_str():
        p = {"date": today_str(), "listen": False, "ad": 0}
    return p

# ---------------------------------------------------------------- 日志任务

class Task:
    def __init__(self):
        self.lock = threading.Lock()
        self.logs = []
        self.seq = 0
        self.running = False
        self.done = False
        self.summary = {}

    def log(self, level, msg):
        with self.lock:
            self.seq += 1
            self.logs.append({"id": self.seq, "l": level, "m": msg,
                              "t": time.strftime("%H:%M:%S")})

    def start(self, cfg):
        with self.lock:
            if self.running:
                return False
            self.running = True
            self.done = False
            self.logs = []
            self.seq = 0
            self.summary = {}
        threading.Thread(target=self._run, args=(cfg,), daemon=True).start()
        return True

    def _run(self, cfg):
        result = {}
        try:
            result = KugouDaily(cfg, self.log).run()
        except KugouError as exc:
            self.log("error", str(exc))
            result = {"error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            self.log("error", f"出了点意外：{exc}")
            result = {"error": str(exc)}
        finally:
            with self.lock:
                self.summary = result
                self.running = False
                self.done = True
            self.log("finish", "已结束（有错误）" if result.get("error") else "已结束")

TASK = Task()

# ---------------------------------------------------------------- 主流程

AUTO_MEDAL_TASKS = ("fans_medal_share", "calendar_reminder", "fans_like")
# 这三个走 /v1/task/finish/*；其余非付费任务走 /v2/task/outside_finish
TASK_FINISH_TYPES = ("fans_medal_share", "calendar_reminder")

# 涉及真实花钱/货币兑换的任务，永远不自动执行
PAID_TASK_ID_MARKERS = ("purchase", "pay_", "buy_", "coin_",
                        "battle_pass", "svip", "vip")
PAID_TASK_NAME_MARKERS = ("购买", "付费", "开通", "金币", "超会", "会员")

def is_paid_task(task: dict) -> bool:
    """购买/付费/金币兑换类任务 → 不自动勾选、不自动执行。"""
    tid = str(task.get("task_id") or "").lower()
    name = str(task.get("name") or "")
    return (any(m in tid for m in PAID_TASK_ID_MARKERS)
            or any(m in name for m in PAID_TASK_NAME_MARKERS))

def _game_task_target(task: dict) -> tuple[str, str]:
    """从任务按钮链接解析小游戏目标：(union_game_id, game_type)。

    勋章任务列表里 play_game:* 任务的 btn.url 指向对应活动页，例如
    https://activity.kugou.com/puzzle/v-af504f36/index.html?...&union_game_id=g_1_sft393
    https://activity.kugou.com/game/v-882a5502/index.html?...&union_game_id=g_2_sft399
    """
    url = _str((task.get("btn") or {}).get("url") or task.get("url"))
    if not url:
        return "", ""
    split = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qs(split.query)
    union_game_id = _str((query.get("union_game_id") or [""])[0]).strip()
    path = (split.path or "").lower()
    if "/puzzle/" in path:
        return union_game_id, GAME_PUZZLE_TYPE
    if "/game/" in path:
        return union_game_id, GAME_FLIP_CARD_TYPE
    return union_game_id, ""

def _puzzle_level_cleared(level: dict) -> bool:
    """拼图关卡是否已通关：该关全部奖励都已是已发放状态。"""
    rewards = [_int(r.get("status")) for r in (level.get("rewards") or [])
               if isinstance(r, dict)]
    return bool(rewards) and all(status == 1 for status in rewards)

class KugouDaily:
    def __init__(self, cfg, log):
        self.cfg = cfg or {}
        self.log = log

    def _client(self) -> Client:
        c = self.cfg
        return Client(norm_cookie(c.get("cookie", "")), c.get("userid", ""),
                      c.get("token", ""), c.get("mid", ""), c.get("dfid", "-"),
                      c.get("platform", "standard"), self.log)

    def _medal_client(self) -> MedalClient:
        c = self.cfg
        return MedalClient(c.get("userid", ""), c.get("token", ""),
                           c.get("mid", ""), c.get("dfid", "-"), self.log)

    def _activity_client(self) -> KugouActivityClient:
        c = self.cfg
        return KugouActivityClient(c.get("userid", ""), c.get("token", ""),
                                  c.get("mid", ""), c.get("dfid", "-"), self.log)

    def _game_client(self) -> KugouGameClient:
        c = self.cfg
        return KugouGameClient(c.get("userid", ""), c.get("token", ""),
                               c.get("mid", ""), c.get("dfid", "-"), self.log)

    def _run_puzzle_game(self, client: KugouGameClient, union_game_id: str,
                         sid: int) -> int:
        """拼图挑战：按解锁顺序逐关提交通关；每关后回读配置确认下一关解锁。"""
        cleared = 0
        for _ in range(len(FLIP_CARD_MIN_STEPS) + 4):
            data = _activity_data(
                client.game_config(union_game_id, sid), "拼图挑战配置")
            if _int(data.get("is_completed")) == 1:
                break
            session_id = _str(data.get("session_id"))
            if not session_id:
                raise KugouError("拼图挑战没有返回会话 ID，未提交关卡")
            levels = [lv for lv in (data.get("levels") or [])
                      if isinstance(lv, dict)]
            levels.sort(key=lambda lv: _int(lv.get("index")) or 0)
            todo = [lv for lv in levels
                    if _int(lv.get("is_unlock")) == 1
                    and not _puzzle_level_cleared(lv)]
            if not todo:
                break
            level = todo[0]
            level_id = _str(level.get("level_id"))
            result = _activity_data(client.game_complete_level(
                union_game_id, session_id, sid, level_id), "拼图挑战")
            if _int(result.get("is_success")) != 1:
                raise KugouError(
                    f"拼图挑战第 {level.get('index') or level_id} 关未被服务器受理")
            cleared += 1
            self.log("success",
                     f"拼图挑战：{level.get('name') or ('第 ' + str(level.get('index') or '?') + ' 关')}"
                     " 已通关")
            time.sleep(random.uniform(0.8, 1.5))
        return cleared

    def _run_flip_card_game(self, client: KugouGameClient, union_game_id: str,
                            sid: int) -> tuple[int, int]:
        """勋章皮肤配对挑战：每次开局按 简单→普通→困难 依次通关并领取 3 倍奖励。

        页面里一局（start 返回的 session）可以连续提交多个难度；只开一局就
        提交单难度的话服务端不会记为“通关”。每次开局消耗 1 次剩余次数。
        """
        plays = 0
        bonuses = 0
        for _ in range(10):
            data = _activity_data(
                client.game_config(union_game_id, sid), "配对挑战配置")
            if _int(data.get("is_completed")) == 1:
                break
            if (_int(data.get("remain_play_count")) or 0) <= 0:
                break
            levels = [lv for lv in (data.get("levels") or [])
                      if isinstance(lv, dict) and _int(lv.get("is_unlock")) == 1]
            levels.sort(key=lambda lv: _int(lv.get("index")) or 0)
            if not levels:
                break
            started = _activity_data(
                client.game_start(union_game_id, sid), "配对挑战开局")
            session_id = _str(started.get("session_id"))
            if not session_id:
                raise KugouError("配对挑战没有返回会话 ID，未提交成绩")
            for level in levels:
                level_id = _str(level.get("level_id"))
                difficulties = [d for d in (level.get("difficulties") or [])
                                if isinstance(d, dict)]
                for order, diff in enumerate(difficulties, start=1):
                    difficulty_id = _str(diff.get("difficulty_id"))
                    steps = FLIP_CARD_MIN_STEPS.get(order)
                    if not difficulty_id or not steps:
                        continue
                    title = _str(diff.get("title") or difficulty_id)
                    result = _activity_data(client.game_complete_level(
                        union_game_id, session_id, sid, level_id,
                        flip_card={"difficulty_id": difficulty_id,
                                   "completed_steps": steps}), "配对挑战结算")
                    if _int(result.get("is_success")) != 1:
                        self.log("warn", f"配对挑战：{title} 未被服务器受理")
                        continue
                    amount = 0
                    for bonus in (result.get("reward_bonus") or []):
                        if not isinstance(bonus, dict):
                            continue
                        amount += (_int(bonus.get("amount"))
                                   or _int(bonus.get("get_amount")) or 0)
                        reward_id = _str(bonus.get("reward_id"))
                        rate = _int(bonus.get("rate")) or 0
                        if not reward_id or rate <= 100:
                            continue
                        try:
                            extra = _activity_data(client.game_reward_bonus(
                                union_game_id, session_id, sid, level_id,
                                reward_id), "配对挑战奖励翻倍")
                        except KugouError as exc:
                            self.log("warn", f"配对挑战：{title} 奖励翻倍未成功（{exc}）")
                            continue
                        if _int(extra.get("is_success")) == 1:
                            bonuses += 1
                    self.log("success", f"配对挑战：{title} 通关"
                                        + (f"，守护值 +{amount}" if amount else ""))
                    time.sleep(random.uniform(0.8, 1.5))
            plays += 1
            time.sleep(random.uniform(1.0, 2.0))
        return plays, bonuses

    def _read_scratch_card(self, client: KugouActivityClient, sid: int) -> dict:
        data = _activity_data(client.scratch_task_list(sid), "刮刮乐任务")
        return {
            "chance_num": max(0, _int(data.get("chance_num")) or 0),
            "tasks": _activity_task_rows(data.get("task_list")),
        }

    def _read_welfare_box(self, client: KugouActivityClient, sid: int) -> dict:
        data = _activity_data(client.welfare_box_task_list(sid), "福利盲盒任务")
        rows = data.get("list") or data.get("task_list") or []
        state = {
            "tasks": _activity_task_rows(rows),
            "timestamp": _int(data.get("timestamp")),
        }
        try:
            info = _activity_data(client.welfare_box_info(sid), "福利盲盒状态")
            user = info.get("user") or {}
            lottery_key = f"{self.cfg.get('userid', '')}:{today_str()}"
            saved_state = load_state()
            attempts = (saved_state.get("welfare_lottery_attempts")
                        or saved_state.get("welfare_lottery_uncertain") or {})
            saved_attempt = attempts.get(lottery_key)
            lottery_status = (
                _str(saved_attempt.get("status")) if isinstance(saved_attempt, dict)
                else ("uncertain" if saved_attempt else ""))
            state.update({
                "lottery_remain_count": _int(user.get("lottery_remain_count")),
                "lottery_total_count": _int(user.get("lottery_total_count")),
                "lottery_status": lottery_status,
                "info_timestamp": _int(info.get("timestamp")),
            })
        except KugouError as exc:
            state["lottery_error"] = str(exc)
        return state

    def _read_battlepass(self, client: KugouActivityClient, sid: int) -> dict:
        info = _activity_data(client.battlepass_info(sid), "应援包状态")
        package = info.get("package") or {}
        user = info.get("user") or {}
        activity_id = _str(package.get("activity_id"))
        valid = _int(info.get("has_valid_activity")) == 1 and bool(activity_id)
        tasks = []
        if valid:
            response = _activity_response_data(
                client.battlepass_task_list(sid, activity_id, module=2),
                "应援包任务")
            if isinstance(response, dict):
                response = response.get("list") or response.get("task_list") or []
            tasks = _activity_task_rows(response)
        receive_attempts = load_state().get("battlepass_receive_attempts") or {}
        attempt_key = f"{self.cfg.get('userid', '')}:{activity_id}"
        attempt = receive_attempts.get(attempt_key) or {}
        return {
            "valid": valid,
            "activity_id": activity_id,
            "name": _str(package.get("name")),
            "score": _int(user.get("score")),
            "level": _int(user.get("level")),
            "account_matches": str(user.get("userid") or "") == str(self.cfg.get("userid") or ""),
            "tasks": tasks,
            "tasks_complete": bool(tasks) and all(
                row.get("finish", 0) >= row.get("need", 0) for row in tasks),
            "receive_status": _str(attempt.get("status")),
            "timestamp": _int(info.get("server_time")),
        }

    def _fetch_activities(self, client: KugouActivityClient | None = None,
                          client_error: KugouError | None = None) -> dict:
        previous = load_state().get("activities") or {}

        def failed_state(key: str, exc: Exception) -> dict:
            cached = previous.get(key)
            state = dict(cached) if isinstance(cached, dict) else {}
            state["error"] = str(exc)
            return state

        if client is None and client_error is None:
            try:
                client = self._activity_client()
            except KugouError as exc:
                client_error = exc
        if client_error is not None:
            for label in ("刮刮乐任务", "福利盲盒任务", "应援包任务"):
                self.log("info", f"{label}状态读取失败：{client_error}")
            return {key: failed_state(key, client_error)
                    for key in ("scratch_card", "welfare_box", "battlepass")}
        sid = self._medal_singer()
        result = {}
        for key, reader, label in (
                ("scratch_card", self._read_scratch_card, "刮刮乐任务"),
                ("welfare_box", self._read_welfare_box, "福利盲盒任务"),
                ("battlepass", self._read_battlepass, "应援包任务")):
            try:
                result[key] = reader(client, sid)
            except KugouError as exc:
                result[key] = failed_state(key, exc)
                self.log("info", f"{label}状态读取失败：{exc}")
        return result

    def _run_welfare_box(self, client: KugouActivityClient, sid: int,
                         state: dict | None = None) -> tuple[dict, int]:
        """Draw one free blind box only when a fresh server balance confirms a ticket."""
        state = state if isinstance(state, dict) else {}
        if state.get("error"):
            self.log("info", "福利盲盒：任务进度读取失败，跳过抽取")
            return state, 0
        if state.get("lottery_error") or state.get("lottery_remain_count") is None:
            self.log("info", "福利盲盒：读不到实时剩余次数，跳过抽取")
            return state, 0
        if state.get("lottery_remain_count", 0) <= 0:
            self.log("info", "福利盲盒：当前没有免费抽取次数")
            return state, 0

        uncertain_key = f"{self.cfg.get('userid', '')}:{today_str()}"
        saved_state = load_state()
        attempts = (saved_state.get("welfare_lottery_attempts")
                    or saved_state.get("welfare_lottery_uncertain") or {})
        previous_attempt = attempts.get(uncertain_key)
        previous_status = (_str(previous_attempt.get("status"))
                           if isinstance(previous_attempt, dict)
                           else ("uncertain" if previous_attempt else ""))
        if previous_status in {"pending", "uncertain"}:
            self.log("info", "福利盲盒：今天有一次抽取结果待核验，避免重复提交")
            state["lottery_status"] = previous_status
            return state, 0

        saved = load_state()
        attempts = dict(saved.get("welfare_lottery_attempts")
                        or saved.get("welfare_lottery_uncertain") or {})
        attempts[uncertain_key] = {"status": "pending", "timestamp": int(time.time())}
        saved["welfare_lottery_attempts"] = attempts
        saved.pop("welfare_lottery_uncertain", None)
        save_state(saved)
        state["lottery_status"] = "pending"
        try:
            payload = client.welfare_box_lottery(sid)
        except KugouError:
            # The request may have reached Kugou even if the response was lost.
            saved = load_state()
            attempts = dict(saved.get("welfare_lottery_attempts")
                            or saved.get("welfare_lottery_uncertain") or {})
            attempts[uncertain_key] = {"status": "uncertain", "timestamp": int(time.time())}
            saved["welfare_lottery_attempts"] = attempts
            saved.pop("welfare_lottery_uncertain", None)
            save_state(saved)
            state["lottery_status"] = "uncertain"
            raise
        try:
            data = _activity_response_data(payload, "福利盲盒抽取")
        except KugouError:
            saved = load_state()
            attempts = dict(saved.get("welfare_lottery_attempts")
                            or saved.get("welfare_lottery_uncertain") or {})
            attempts[uncertain_key] = {"status": "rejected", "timestamp": int(time.time())}
            saved["welfare_lottery_attempts"] = attempts
            saved.pop("welfare_lottery_uncertain", None)
            save_state(saved)
            state["lottery_status"] = "rejected"
            raise
        saved = load_state()
        attempts = dict(saved.get("welfare_lottery_attempts")
                        or saved.get("welfare_lottery_uncertain") or {})
        attempts[uncertain_key] = {"status": "confirmed", "timestamp": int(time.time())}
        saved["welfare_lottery_attempts"] = attempts
        saved.pop("welfare_lottery_uncertain", None)
        save_state(saved)
        prize = data.get("prize") if isinstance(data, dict) else {}
        prize = prize if isinstance(prize, dict) else {}
        name = _str(prize.get("name") or "奖励")
        self.log("success", f"福利盲盒：抽取 1 次，获得{name}")
        try:
            state = self._read_welfare_box(client, sid)
        except KugouError as exc:
            state = {**state, "error": f"抽取后状态回读失败：{exc}"}
            self.log("warn", state["error"])
        state["lottery_status"] = "confirmed"
        return state, 1

    def _run_battlepass_receive(self, client: KugouActivityClient, sid: int,
                                state: dict | None = None) -> tuple[dict, int]:
        """Claim the captured free task reward once per account and live activity."""
        state = state if isinstance(state, dict) else {}
        if state.get("error"):
            self.log("info", "应援包：状态读取失败，跳过免费奖励领取")
            return state, 0
        activity_id = _str(state.get("activity_id"))
        if not state.get("valid") or not activity_id:
            self.log("info", "应援包：当前没有有效活动，跳过免费奖励领取")
            return state, 0
        if not state.get("account_matches"):
            self.log("warn", "应援包：返回账号与当前登录账号不一致，停止领取")
            return state, 0
        if not state.get("tasks_complete"):
            self.log("info", "应援包：免费任务尚未全部完成，暂不领取")
            return state, 0

        attempt_key = f"{self.cfg.get('userid', '')}:{activity_id}"
        attempts = load_state().get("battlepass_receive_attempts") or {}
        previous = attempts.get(attempt_key) or {}
        if previous:
            state["receive_status"] = _str(previous.get("status"))
            self.log("info", "应援包：本活动已尝试领取过，跳过重复提交")
            return state, 0

        # Persist before the POST: an interrupted response must not trigger a retry.
        saved = load_state()
        attempts = dict(saved.get("battlepass_receive_attempts") or {})
        attempts[attempt_key] = {"status": "pending", "timestamp": int(time.time())}
        saved["battlepass_receive_attempts"] = attempts
        save_state(saved)
        state["receive_status"] = "pending"
        try:
            payload = client.battlepass_receive(
                sid, activity_id, int(str(self.cfg.get("userid") or "0")),
                privileges=[], mode=1)
            data = _activity_response_data(payload, "应援包免费奖励")
        except (KugouError, ValueError, TypeError):
            attempts[attempt_key] = {"status": "uncertain", "timestamp": int(time.time())}
            saved["battlepass_receive_attempts"] = attempts
            save_state(saved)
            state["receive_status"] = "uncertain"
            raise

        attempts[attempt_key] = {"status": "confirmed", "timestamp": int(time.time())}
        saved["battlepass_receive_attempts"] = attempts
        save_state(saved)
        state["receive_status"] = "confirmed"
        rewards = data.get("list") if isinstance(data, dict) else []
        reward_text = "、".join(
            f"{_str(row.get('privilege_type') or '奖励')} +{_int(row.get('amount')) or 0}"
            for row in rewards if isinstance(row, dict))
        self.log("success", "应援包：已领取免费奖励" + (f"（{reward_text}）" if reward_text else ""))
        try:
            state = self._read_battlepass(client, sid)
        except KugouError as exc:
            state["read_error"] = f"领取后状态回读失败：{exc}"
            self.log("warn", state["read_error"])
        return state, 1

    def _run_scratch_card(self, client: KugouActivityClient, sid: int,
                          state: dict | None = None) -> tuple[dict, int]:
        """Claim a server-marked free task chance, then consume at most one ticket."""
        state = state if isinstance(state, dict) else {}
        if state.get("error"):
            state = self._read_scratch_card(client, sid)
        claims = 0
        task = next((row for row in state.get("tasks", [])
                     if row.get("task_id") == "fans_task_finish"), None)
        if (task and task.get("task_status") == 2
                and task.get("finish", 0) >= task.get("need", 0)):
            payload = client.claim_scratch_chance(sid)
            _activity_data(payload, "领取刮刮乐次数")
            claims += 1
            self.log("success", "刮刮乐：已领取完成乐迷任务的免费次数")
            # Confirm the updated ticket balance before performing the draw.
            state = self._read_scratch_card(client, sid)
        elif task and task.get("task_status") == 2:
            self.log("warn", "刮刮乐：任务进度未达到领取条件，未提交领取")

        chances = max(0, _int(state.get("chance_num")) or 0)
        if chances <= 0:
            self.log("info", "刮刮乐：当前没有可用免费次数")
            return state, claims

        # A draw consumes a random-reward chance; bound each task run to one
        # draw and never retry a request whose outcome is ambiguous.
        payload = client.scratch_off(sid)
        data = _activity_response_data(payload, "刮刮乐")
        if isinstance(data, list):
            award_data = next((row for row in data if isinstance(row, dict)), {})
        elif isinstance(data, dict):
            award_data = data
        else:
            award_data = {}
        award = _str(award_data.get("award_name") or "奖励")
        amount = _int(award_data.get("award_num"))
        amount_text = f" +{amount}" if amount is not None and amount > 0 else ""
        self.log("success", f"刮刮乐：已刮 1 次，获得{award}{amount_text}")
        claims += 1
        try:
            state = self._read_scratch_card(client, sid)
        except KugouError as exc:
            state = {**state, "error": f"刮奖后状态回读失败：{exc}"}
            self.log("warn", state["error"])
        return state, claims

    def _concept_client(self) -> ConceptSignClient:
        return ConceptSignClient(self.cfg, self.log)

    def _fetch_concept_sign(self) -> dict:
        """只读概念版签到状态；失败时保留可展示的错误，不影响其他任务。"""
        try:
            state = self._concept_client().sign_state()
            return {
                "signed": bool(state.get("signed")),
                "today": state.get("today") or {},
                "award_coins": _int(state.get("award_coins")),
                "list": state.get("list") or [],
            }
        except KugouError as exc:
            return {"error": str(exc), "signed": False}

    def concept_sign(self) -> dict:
        """执行一次概念版每日签到，提交前强制通过风控检查。"""
        client = self._concept_client()
        state = client.sign_state()
        if state.get("signed"):
            self.log("info", "概念版每日签到今天已经完成，跳过提交")
            return {"ok": True, "already": True, "state": state}

        today = state.get("today") or {}
        code = str(today.get("code") or "").strip()
        if not code:
            raise KugouError("概念版签到没有当天 code，已停止提交")

        # 风控接口失败时不得继续调用 signon；客户端挑战需要用户在酷狗页面完成。
        client.check_risk()
        result = client.signon(code)
        if _int(result.get("status")) != 1:
            errcode = _int(result.get("errcode")) or None
            detail = result.get("error") or "未知错误"
            code_note = f" (errcode={errcode})" if errcode is not None else ""
            raise KugouError(
                f"概念版签到失败：{detail}{code_note}", errcode)
        awards = (result.get("data") or {}).get("awards") or {}
        self.log("success",
                 f"概念版每日签到成功：+{awards.get('coins', today.get('award_coins', '?'))} 概念币")
        return {"ok": True, "already": False, "result": result,
                "state": state}

    def _medal_singer(self) -> int:
        return _int(self.cfg.get("medal_singer_id")) or 188254

    def _fetch_medal(self) -> dict:
        """只读勋章状态。读不到就返回 error 字符串，不拖垮整个 refresh。"""
        try:
            mc = self._medal_client()
            payload = mc.progress_list(self._medal_singer())
            if _int(payload.get("errcode")) != 0:
                return {"error": f"勋章接口 errcode {payload.get('errcode')}：{payload.get('errmsg')}"}
            return medal_of(payload)
        except KugouError as exc:
            return {"error": str(exc)}

    def _selected_medal_tasks(self, tasks: dict | None = None) -> set[str] | None:
        if self.cfg.get("auto_all_nonpaid", True) and tasks is not None:
            return {tid for tid, t in tasks.items()
                    if tid != "sign_in" and not is_paid_task(t)}
        raw = self.cfg.get("medal_task_ids")
        if not isinstance(raw, (list, tuple, set)):
            return set(AUTO_MEDAL_TASKS)
        return {str(x) for x in raw if str(x or "").strip()}

    def _run_medal_tasks(self, mc, sid: int) -> tuple[dict, int, int, int]:
        """遍历账号当前的全部勋章任务，只执行设置里勾选了的那几项。"""
        info = self._fetch_medal()
        if info.get("error"):
            raise KugouError(info["error"])
        tasks = {t["task_id"]: t for t in info.get("tasks", [])}
        auto_all = bool(self.cfg.get("auto_all_nonpaid", True))
        selected = self._selected_medal_tasks(tasks)
        done = fail = skipped = 0
        if auto_all:
            paid = [t for tid, t in tasks.items()
                    if tid != "sign_in" and is_paid_task(t)]
            self.log("info", "勋章任务：自动尝试全部非付费任务"
                             f"（{len(selected)} 项；购买/付费/金币兑换 {len(paid)} 项已排除）")

        missing = sorted(t for t in selected
                         if t != "sign_in" and t not in tasks)
        if missing:
            self.log("info", "已选任务不在当前列表（可能已下线/换期）："
                     + "、".join(missing[:6])
                     + (" 等" if len(missing) > 6 else ""))
        if not selected:
            self.log("info", "勋章页任务：没有可自动尝试的非付费任务，跳过"
                     if auto_all else "勋章页任务：没有勾选任何任务，跳过")
            return info, 0, 0, skipped
        selected_pending = [t for tid, t in tasks.items()
                            if tid != "sign_in" and tid in selected
                            and (t.get("finish") or 0) < (t.get("need") or 1)]
        if not selected_pending:
            self.log("info", "勋章页任务：已选任务今天都已完成，无需重复执行")
            unselected = [x for tid, x in tasks.items()
                          if tid != "sign_in"
                          and x["finish"] < x["need"] and tid not in selected]
            skipped += len(unselected)
            return info, 0, 0, skipped

        for tid, t in tasks.items():
            if tid == "sign_in":
                continue
            if tid not in selected:
                continue
            need = max(0, (t.get("need") or 1) - (t.get("finish") or 0))
            if need <= 0:
                continue
            label = t.get("name") or tid
            # 游戏类任务必须走活动页的 H5 小游戏接口：先开局/取会话，再逐关
            # 提交 completed_level；直接调 outside_finish 没有 session/level 数据，
            # 服务端会返回“update affected row is 0”（errcode 20001），不再伪上报。
            if tid.startswith("play_game:"):
                union_game_id, game_type = _game_task_target(t)
                if not union_game_id or game_type not in (GAME_PUZZLE_TYPE,
                                                          GAME_FLIP_CARD_TYPE):
                    self.log("info", f"{label}：没有识别到可自动完成的游戏入口，跳过")
                    skipped += 1
                    continue
                try:
                    game_client = self._game_client()
                    if game_type == GAME_PUZZLE_TYPE:
                        cleared = self._run_puzzle_game(game_client, union_game_id, int(sid))
                        if cleared:
                            self.log("success", f"{label}：本次通关 {cleared} 关")
                            done += 1
                        else:
                            self.log("info", f"{label}：今天已经全部通关，跳过")
                            skipped += 1
                    else:
                        plays, bonuses = self._run_flip_card_game(
                            game_client, union_game_id, int(sid))
                        if plays:
                            self.log("success", f"{label}：完成 {plays} 局，奖励翻倍 {bonuses} 次")
                            done += 1
                        else:
                            self.log("info", f"{label}：今日次数已用完或已通关，跳过")
                            skipped += 1
                except KugouError as exc:
                    if self._log_task_error(label, exc):
                        skipped += 1
                    else:
                        fail += 1
                continue
            if tid == "fans_like":
                try:
                    rank = mc.fans_rank(int(sid))
                    users = (rank.get("data") or {}).get("list") or []
                    uid = _int(self.cfg.get("userid")) or 0
                    got = 0
                    for u in users:
                        if got >= need:
                            break
                        if u.get("liked_today"):
                            continue
                        r = mc.like_fan(int(sid), u.get("user_id"), uid)
                        if _int(r.get("errcode")) == 0:
                            got += 1
                            self.log("success", f"点赞乐迷 {u.get('nickname') or u.get('user_id')}：{got}/{need}")
                        else:
                            self.log("warn", f"点赞乐迷失败：{r.get('errmsg')}（errcode {r.get('errcode')}）")
                            fail += 1
                            break
                        time.sleep(random.uniform(1.2, 2.0))
                    done += got
                    if got < need:
                        skipped += 1
                        self.log("info", f"{label}还差 {need - got} 次，可用乐迷不足或接口限制")
                except KugouError as exc:
                    if self._log_task_error(label, exc):
                        skipped += 1
                    else:
                        fail += 1
            elif tid in TASK_FINISH_TYPES:
                try:
                    r = mc.task_finish(tid, {"singer_id": int(sid)})
                except KugouError as exc:
                    if self._log_task_error(label, exc):
                        skipped += 1
                    else:
                        fail += 1
                    continue
                if _int(r.get("errcode")) == 0:
                    self.log("success", f"{label}：已完成")
                    done += 1
                elif _int(r.get("errcode")) == 20010:
                    self.log("info", f"{label}：需要在酷狗 App 内完成，跳过")
                    skipped += 1
                else:
                    self.log("warn", f"{label}：{r.get('errmsg')}（errcode {r.get('errcode')}）")
                    fail += 1
                time.sleep(random.uniform(1.2, 2.0))
            else:
                # 其余任务统一走 H5/App 外部动作上报接口，每调一次完成次数 +1
                got = 0
                try:
                    for n in range(need):
                        r = mc.outside_finish(
                            tid, int(sid),
                            event_id=f"{int(time.time() * 1000)}_{tid}_"
                                     f"{self.cfg.get('userid', '')}_{n}")
                        if (_int(r.get("errcode")) == 0
                                and _int(r.get("status")) == 1):
                            got += 1
                        else:
                            self.log("warn",
                                     f"{label}：{r.get('errmsg') or '上报失败'}"
                                     f"（errcode {r.get('errcode')}）")
                            break
                        if n < need - 1:
                            time.sleep(random.uniform(0.5, 1.0))
                except KugouError as exc:
                    if self._log_task_error(label, exc):
                        skipped += 1
                    else:
                        fail += 1
                    continue
                if got >= need:
                    self.log("success", f"{label}：已完成 {got}/{need}")
                    done += 1
                elif got:
                    self.log("info", f"{label}：完成 {got}/{need}，剩余下次继续")
                    skipped += 1
                else:
                    self.log("warn", f"{label}：本次没有完成")
                    fail += 1

        after = self._fetch_medal()
        if after.get("error"):
            return info, done, fail, skipped
        after_tasks = {x["task_id"]: x for x in after.get("tasks", [])}
        selected_left = [x.get("name") or tid for tid, x in after_tasks.items()
                         if tid != "sign_in" and x["finish"] < x["need"] and tid in selected]
        unselected = [tid for tid, x in after_tasks.items()
                      if tid != "sign_in" and x["finish"] < x["need"] and tid not in selected]
        skipped += len(unselected)
        self.log("info",
                 f"勋章任务：{after.get('task_done')}/{after.get('task_total')} 已完成"
                 f"（本次执行 {done} 项，已选未完成 {len(selected_left)} 项，"
                 f"未勾选/付费排除 {len(unselected)} 项）")
        if selected_left:
            self.log("info", "已选任务未完成：" + "、".join(selected_left[:8])
                     + (" 等" if len(selected_left) > 8 else ""))
        return after, done, fail, skipped

    def _log_task_error(self, label: str, exc: KugouError) -> bool:
        """任务接口报错：404 = 平台没有该任务接口（跳过），其余算失败。"""
        if getattr(exc, "code", None) == 404:
            self.log("info", f"{label}：平台没有对应接口，跳过")
            return True
        self.log("warn", f"{label}：{exc}")
        return False

    def _sleep(self):
        a = float(self.cfg.get("gap_min") or 2)
        b = float(self.cfg.get("gap_max") or 4)
        time.sleep(random.uniform(min(a, b), max(a, b)))

    # ---- 只读
    def refresh(self) -> dict:
        client = self._client()
        payload = client.my_info()
        prof = profile_of(payload)
        if not prof["nickname"]:
            if _int(payload.get("error_code")) == 20006:
                raise KugouError(
                    "这份 token 调不了接口（error_code 20006）。"
                    "网页登录拿到的 t 只能在网页上用，请点「扫码登录」拿一个真 token。")
            raise KugouError("账号接口没返回昵称，这个 token 可能已经过期")

        prev = load_state()
        prog = progress_of(prev)
        team = {}
        try:
            period = client.period_info()
            if _int(period.get("status")) == 1:
                team = {"period": period.get("data") or {}}
                current = (team["period"] or {}).get("current_period_info") or {}
                pid = _str(current.get("id")
                           or (team["period"] or {}).get("period_id")
                           or (team["period"] or {}).get("id"))
                if pid:
                    st = client.user_status(pid)
                    if _int(st.get("status")) == 1:
                        team["status"] = st.get("data") or {}
                    elif _int(st.get("error_code")) == 51002:
                        team["error"] = "乐迷团接口返回 51002：当前 token 不被概念版乐迷团认可，需要概念版登录"
                    tm = client.team_info(pid)
                    if _int(tm.get("status")) == 1:
                        team["team"] = tm.get("data") or {}
                    team["period_id"] = pid
        except KugouError as exc:
            team = {"error": str(exc)}

        medal = self._fetch_medal()
        concept_sign = self._fetch_concept_sign()
        activities = self._fetch_activities()

        info = {
            **prof,
            "listen_done": bool(prog.get("listen")),
            "ad_done": _int(prog.get("ad")) or 0,
            "ad_max": _int(self.cfg.get("ad_times")) or 8,
            "team": team,
            "medal": medal,
            "activities": activities,
            "medal_singer_id": self._medal_singer(),
            "concept_sign": concept_sign,
            "fetched_at": int(time.time()),
            "progress": prog,
        }
        # These guards are deliberately kept outside the rendered activity
        # snapshot. Rebuilding the snapshot during a manual refresh must not
        # make an already submitted reward request eligible for replay.
        for key in ("battlepass_receive_attempts",
                    "welfare_lottery_attempts", "welfare_lottery_uncertain"):
            if key in prev:
                info[key] = prev[key]
        save_state(info)
        return info

    # ---- 执行
    def run(self) -> dict:
        client = self._client()
        prev = load_state()
        prog = progress_of(prev)
        done = fail = skipped = 0

        # 概念版签到默认关闭，打开后才会在“执行任务”中提交；页面也提供单独按钮。
        if self.cfg.get("concept_sign_enable", False):
            try:
                sign_result = self.concept_sign()
                if sign_result.get("already"):
                    skipped += 1
                else:
                    done += 1
            except KugouError as exc:
                self.log("warn", f"概念版每日签到：{exc}")
                fail += 1
        else:
            self.log("info", "概念版每日签到开关关闭，跳过")

        prof = profile_of(client.my_info())
        if prof["nickname"]:
            self.log("info", f"账号：{prof['nickname']}")

        # 1) 乐迷勋章：每日守护 + 追加守护（实测每次各 +10 守护值）
        medal = {}
        if not self.cfg.get("medal_enable", True):
            self.log("info", "乐迷勋章关着，跳过")
        else:
            try:
                mc = self._medal_client()
                sid = self._medal_singer()
                info = self._fetch_medal()
                if info.get("error"):
                    self.log("error", f"乐迷勋章读不到状态：{info['error']}")
                    fail += 1
                else:
                    medal = info
                    tasks = {t["task_id"]: t for t in info.get("tasks", [])}
                    sign = tasks.get("sign_in") or {}
                    if sign.get("finish", 0) >= (sign.get("need") or 1):
                        self.log("info", "每日守护今天已经做过了")
                        skipped += 1
                    else:
                        r = mc.sign_in(sid)
                        d = r.get("data") or {}
                        if _int(r.get("errcode")) == 0:
                            self.log("success", f"每日守护：守护值 +{d.get('incr_score', '?')}，"
                                                f"累计 {d.get('total_score', '?')}，排名 {d.get('rank_num', '?')}")
                            done += 1
                        else:
                            self.log("warn", f"每日守护：{r.get('errmsg')}（errcode {r.get('errcode')}）")
                            fail += 1
                        self._sleep()
                    # 追加守护：App 里要求先看视频，接口只校验 auth_sign = md5(userid_singerid_clienttime)
                    # today 里包含签到给的分数，追加一次后再查一次判断有没有用
                    before = info.get("today") or 0
                    r2 = mc.sign_in_additional(sid)
                    if _int(r2.get("errcode")) == 0:
                        time.sleep(1)
                        after_info = self._fetch_medal()
                        gained = (after_info.get("today") or 0) - before
                        if gained > 0:
                            self.log("success", f"追加守护：守护值 +{gained}，今日合计 +{after_info.get('today')}")
                            done += 1
                            medal = after_info
                        else:
                            self.log("info", "追加守护接口说成功，但今天追加次数已用完")
                            skipped += 1
                    else:
                        # 30001 = 当天追加次数已用完，不算失败
                        if _int(r2.get("errcode")) == 30001:
                            self.log("info", "追加守护：今天已经追加过了，跳过")
                            skipped += 1
                        else:
                            self.log("warn", f"追加守护：{r2.get('errmsg')}（errcode {r2.get('errcode')}）")
                            fail += 1
                    if self.cfg.get("medal_tasks_enable", True):
                        after_medal, td, tf, ts = self._run_medal_tasks(mc, sid)
                        medal = after_medal
                        done += td
                        fail += tf
                        skipped += ts
                    else:
                        self.log("info", "勋章页任务关着，跳过")
            except KugouError as exc:
                self.log("error", f"乐迷勋章失败：{exc}")
                fail += 1

        # Ad progress must come from the genuine Kugou client/H5 ad callback.
        # Reward draws and the free battlepass task reward are separate actions
        # and are gated by fresh server state below.
        activity_client = None
        activity_client_error = None
        try:
            activity_client = self._activity_client()
        except KugouError as exc:
            activity_client_error = exc
            self.log("info", f"酷狗活动状态暂不可用：{exc}")
        activities = self._fetch_activities(activity_client, activity_client_error)
        welfare = activities.get("welfare_box") or {}
        if welfare.get("error"):
            self.log("info", f"福利盲盒：暂时读不到广告任务进度（{welfare['error']}）")
        elif welfare.get("tasks"):
            for task in welfare["tasks"]:
                self.log("info", f"福利盲盒：{task.get('name') or '广告任务'} "
                         f"{task.get('finish', 0)}/{task.get('need', 0)}；"
                         "广告必须由酷狗客户端真实播放并回调完成，自动化不会伪造观看")
        else:
            self.log("info", "福利盲盒：当前接口未返回广告任务；仍根据服务器剩余次数判断免费抽取")

        if self.cfg.get("auto_all_nonpaid", True):
            if activity_client is None:
                self.log("warn", "酷狗免费活动接口不可用，未尝试领奖或抽取")
                fail += 1
            else:
                try:
                    battlepass_state, battlepass_done = self._run_battlepass_receive(
                        activity_client, self._medal_singer(),
                        activities.get("battlepass"))
                    activities["battlepass"] = battlepass_state
                    done += battlepass_done
                except KugouError as exc:
                    current = activities.get("battlepass") or {}
                    activities["battlepass"] = {
                        **(current if isinstance(current, dict) else {}),
                        "receive_status": "uncertain",
                        "error": str(exc),
                    }
                    self.log("warn", f"应援包免费奖励：{exc}；本活动不会自动重试")
                    fail += 1
                try:
                    welfare_state, welfare_done = self._run_welfare_box(
                        activity_client, self._medal_singer(), welfare)
                    activities["welfare_box"] = welfare_state
                    done += welfare_done
                except KugouError as exc:
                    current = activities.get("welfare_box") or {}
                    activities["welfare_box"] = {
                        **(current if isinstance(current, dict) else {}),
                        "lottery_error": str(exc),
                    }
                    self.log("warn", f"福利盲盒抽取：{exc}；不会自动重试本次操作")
                    fail += 1
                try:
                    scratch_state, scratch_done = self._run_scratch_card(
                        activity_client, self._medal_singer(),
                        activities.get("scratch_card"))
                    activities["scratch_card"] = scratch_state
                    done += scratch_done
                except KugouError as exc:
                    current = activities.get("scratch_card") or {}
                    activities["scratch_card"] = {
                        **(current if isinstance(current, dict) else {}),
                        "error": str(exc),
                    }
                    self.log("warn", f"刮刮乐：{exc}；不会自动重试本次操作")
                    fail += 1
        else:
            self.log("info", "自动执行全部免费任务未启用，跳过刮刮乐、盲盒抽取和应援包领奖")

        # 3) 先处理广告领 VIP。
        if not self.cfg.get("ad_enable", True):
            self.log("info", "广告领 VIP 关着，跳过")
        else:
            times = _int(self.cfg.get("ad_times")) or 8
            gap = max(1, _int(self.cfg.get("ad_gap")) or 30)
            got = _int(prog.get("ad")) or 0
            if got >= times:
                self.log("info", f"广告领 VIP 今天已经领满 {times} 次，跳过")
                skipped += 1
            else:
                for i in range(got + 1, times + 1):
                    try:
                        ok, msg = claim_result(client.ad_vip())
                    except KugouError as exc:
                        self.log("error", f"第 {i} 次领 VIP 失败：{exc}")
                        fail += 1
                        break
                    if ok:
                        self.log("success", f"第 {i} 次领 VIP：{msg}")
                        got = i
                        prog["ad"] = got
                        done += 1
                        self._save_prog(prog)
                    else:
                        self.log("warn", f"第 {i} 次领 VIP：{msg}")
                        fail += 1
                        break
                    if i < times:
                        self.log("info", f"等 {gap} 秒再领下一次")
                        time.sleep(gap)

        # 3) 听歌领 VIP 放在本次流程最后。
        if not self.cfg.get("listen_enable", True):
            self.log("info", "听歌领 VIP 关着，跳过")
        elif prog.get("listen"):
            self.log("info", "听歌领 VIP 今天已经领过，跳过")
            skipped += 1
        else:
            try:
                ok, msg = claim_result(client.listen_song())
                self.log("success" if ok else "warn", f"听歌领 VIP：{msg}")
                prog["listen"] = True if ok else False
                done += 1 if ok else 0
                fail += 0 if ok else 1
            except KugouError as exc:
                self.log("error", f"听歌领 VIP 失败：{exc}")
                fail += 1
            self._save_prog(prog)
            self._sleep()

        after = load_state()
        after.update({"listen_done": bool(prog.get("listen")),
                      "ad_done": _int(prog.get("ad")) or 0,
                      "progress": prog,
                      "fetched_at": int(time.time())})
        if medal:
            after["medal"] = medal
        after["activities"] = activities
        try:
            prof2 = profile_of(client.my_info())
            if prof2["nickname"]:
                after.update(prof2)
        except KugouError:
            pass
        save_state(after)
        self.log("info", f"完成 {done} · 失败 {fail} · 跳过 {skipped}"
                         "（跳过含今天已完成、次数用尽和未勾选的任务）")
        return {"ok": done, "fail": fail, "skipped": skipped}

    def _save_prog(self, prog: dict):
        state = load_state()
        state["progress"] = prog
        save_state(state)

# ---------------------------------------------------------------- 扫码登录
#
# 酷狗网页版登录后 cookie 里的 t / KuGoo 只够网页自己用，调 /v3、/youth 这些
# App 接口会直接返回 20006/20018。真正能用的 token 只能从扫码登录拿：
#   /v2/qrcode               拿 key + 二维码图片（base64 直接给前端显示）
#   /v2/get_userinfo_qrcode  轮询，data.status: 0 过期 / 1 待扫 / 2 待确认 / 4 成功
# status=4 时返回 token + userid，这才是能调接口的那一对。

LOGIN_HOST = "https://login-user.kugou.com"
QR_TEXT = f"https://h5.kugou.com/apps/loginQRCode/html/index.html?appid={APPID_STD}&"

def _platform_ids(platform: str) -> tuple[int, int]:
    if str(platform or "").lower() in {"concept_sign", "concept"}:
        return APPID_CONCEPT_SIGN, CLIENTVER_CONCEPT_SIGN
    if str(platform or "").lower() == "lite":
        return APPID_LITE, CLIENTVER_LITE
    return APPID_STD, CLIENTVER_STD

def _login_get(path: str, extra: dict, mid: str, platform: str = "standard") -> dict:
    now = int(time.time())
    appid, clientver = _platform_ids(platform)
    p = {"dfid": "-", "mid": mid, "uuid": "-", "appid": appid,
         "clientver": clientver, "clienttime": now, **extra}
    p["signature"] = sign_web(p)
    url = LOGIN_HOST + path + "?" + urllib.parse.urlencode(p)
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "dfid": "-", "mid": mid,
        "clienttime": str(now), "Cookie": f"kg_mid={mid}", **KG_HEADERS})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
    except Exception as exc:  # noqa: BLE001
        raise KugouError(f"登录接口请求失败：{exc}")
    try:
        return json.loads(_decode(raw))
    except Exception:
        raise KugouError(f"登录接口返回的不是 JSON：{_decode(raw)[:150]}")

def qr_start(platform: str = "standard") -> dict:
    """取二维码。图是接口直接给的 base64，不用自己画。"""
    cfg = load_config()
    appid, _ = _platform_ids(platform)
    data = _login_get("/v2/qrcode", {
        "appid": 1001, "type": 1, "plat": 4,       # 拿 key 用 1001，校验时才用目标 appid
        "qrcode_txt": f"https://h5.kugou.com/apps/loginQRCode/html/index.html?appid={appid}&",
        "srcappid": SRCAPPID}, cfg["mid"], platform)
    body = data.get("data") or {}
    if not body.get("qrcode"):
        raise KugouError(f"没拿到二维码（error_code={data.get('error_code')}）")
    return {"key": body["qrcode"], "img": body.get("qrcode_img") or ""}

def qr_poll(key: str, platform: str = "standard") -> dict:
    cfg = load_config()
    appid, clientver = _platform_ids(platform)
    data = _login_get("/v2/get_userinfo_qrcode", {
        "plat": 4, "appid": appid, "clientver": clientver, "srcappid": SRCAPPID,
        "qrcode": key, "dev": "-"}, cfg["mid"], platform)
    body = data.get("data") or {}
    state = _int(body.get("status"))
    if state == 4:
        token = str(body.get("token") or "")
        userid = str(body.get("userid") or "")
        if not token or not userid:
            return {"stage": "error", "msg": "扫码通过了但没拿到 token，再扫一次试试"}
        if str(platform).lower() in {"concept_sign", "concept"}:
            # Store each completed login under its own selectable identity.
            credentials = {
                "concept_sign_token": token,
                "concept_sign_userid": userid,
                "concept_sign_thash": cfg.get("concept_sign_thash") or secrets.token_hex(8).upper(),
                "platform": "concept_sign",
            }
            from modules.account_center import cookies as cookie_accounts
            cookie_accounts.save_login_account(
                "kugou", credentials, name=f"酷狗账号 {userid}",
                identity=f"kugou:{userid}", source="qr_login")
            cfg = load_config()
            cfg.update(credentials)
            save_config(cfg)
            try:
                ConceptSignClient(cfg).sign_state()
            except KugouError as exc:
                return {"stage": "stored_unverified",
                        "msg": f"扫码已确认，专用登录态已保存；但签到接口验证失败：{exc}"}
            return {"stage": "success",
                    "msg": "概念版签到接口验证通过，专用登录态已保存",
                    "userid": userid}
        login_platform = "lite" if str(platform).lower() == "lite" else "standard"
        cfg["token"] = token
        cfg["userid"] = userid
        cfg["platform"] = login_platform
        cfg["cookie"] = f"token={token}; userid={userid}; kg_mid={cfg['mid']}"
        from modules.account_center import cookies as cookie_accounts
        cookie_accounts.save_login_account(
            "kugou", {"cookie": cfg["cookie"], "token": token,
                         "userid": userid, "mid": cfg["mid"],
                         "dfid": cfg.get("dfid", "-"),
                         "platform": login_platform},
            name=f"酷狗账号 {userid}", identity=f"kugou:{userid}",
            source="qr_login")
        save_config(cfg)
        return {"stage": "success", "msg": "登录成功，token 已保存", "userid": userid}
    if state == 2:
        return {"stage": "confirm", "msg": "已扫码，在手机上点一下确认"}
    if state == 0:
        return {"stage": "expired", "msg": "二维码过期了，点「换一张」刷新"}
    return {"stage": "waiting", "msg": "用手机酷狗 App 扫码"}

# ---------------------------------------------------------------- 快捷登录

def _verify_kugou(cookie: str) -> tuple[bool, str]:
    """网页登录的 token 只给勋章 / H5 用，调不了 App 接口（20006/20018）。

    以前这里硬要用 my_info 校验，结果网页登录永远被判失败、逼着用户去扫码，
    而扫码拿到的 App token 又调不了勋章接口——两边互相堵死。现在只要有
    token + userid 就收下，存进 web_cookie，徽章接口用它。
    """
    fields = kugoo_fields(cookie)
    if not fields["token"] or not fields["userid"].isdigit():
        return False, ""
    nickname = ""
    cfg = load_config()
    try:
        info = Client(norm_cookie(cookie), fields["userid"], fields["token"],
                      fields["mid"] or cfg.get("mid", ""),
                      fields["dfid"] or cfg.get("dfid", "-"),
                      cfg.get("platform", "standard")).my_info()
        nickname = profile_of(info)["nickname"]
    except Exception:  # noqa: BLE001
        pass
    return True, nickname or fields["userid"]

def _save_login_cookie(cookie: str, who: str):
    """Save a web login as its own selectable account record."""
    cfg = load_config()
    field = kugou_fields(cookie)
    userid = str(field["userid"] or who or "").strip()
    credentials = {"web_cookie": cookie,
                   "platform": cfg.get("platform", "standard")}
    for key in ("userid", "token", "mid", "dfid"):
        if field.get(key):
            credentials[key] = field[key]
    from modules.account_center import cookies as cookie_accounts
    cookie_accounts.save_login_account(
        "kugou", credentials,
        name=(f"酷狗账号 {userid}" if userid else "酷狗账号"),
        identity=(f"kugou:{userid}" if userid else ""),
        source="web_login")

def _bind_login():
    from app import quick_login
    spec = quick_login.PLATFORMS.get("kugou")
    if spec is not None:
        spec["verify"] = _verify_kugou
        spec["save"] = _save_login_cookie

def login_start() -> bool:
    _bind_login()
    from app import quick_login
    return quick_login.get("kugou").start()

def login_grab() -> dict:
    _bind_login()
    from app import quick_login
    return quick_login.get("kugou").grab()

def login_snapshot() -> dict:
    from app import quick_login
    return quick_login.get("kugou").snapshot()

_bind_login()

def code_mtime() -> float:
    try:
        return Path(__file__).stat().st_mtime
    except OSError:
        return 0.0
