"""电信 AI 奇遇：HTTP 会话、活动查询与已有中奖话费领取。

协议来自用户提供的活动脚本；不导入脚本、不携带邀请关系，也不自动购买套餐。
所有写入先落盘保护，结果未知时只回读，不重放。
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import string
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import requests
from Crypto.Cipher import AES, DES3, PKCS1_v1_5
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import pad, unpad

NAME = "电信AI奇遇"
GROUP = "福利"
DESCRIPTION = "电信爱音乐 AI奇遇活动：会话续期、积分/免费额度查询与已有中奖话费领取。"
ADS_REMOVED: list[str] = []
NOTES = [
    "本模块对应附件中的爱音乐 AI奇遇活动，不是电信营业厅全部日常任务。活动资格和期限以服务端返回为准。",
    "支持手机号账密和真实 AndroidID，或导入已有会话 JSON；会话自动续期仅刷新登录，不开通或续订付费套餐。",
    "创作默认关闭。附件模板没有可核验的静音输出设置，启用后会保留为待办，不自动生成含音乐的视频。",
    "积分抽奖与话费兑换默认关闭；附件缺少实时成本和积分免费来源协议，启用核验后保留待办，不消耗现有积分。",
    "写入后回读进度和资产；网络中断时保留待确认操作，后续先核验，未确认不会重复提交。",
]
FIELDS = [
    {"key": "accounts", "label": "账号（每行：手机号#密码[#真实AndroidID]）", "type": "textarea", "secret": True, "default": "",
     "help": "也兼容以 & 分隔的账号；AndroidID 可选，应填写账号实际设备的16位十六进制值。"},
    {"key": "sessions", "label": "已有会话 JSON（可选）", "type": "textarea", "secret": True, "default": "",
     "help": 'JSON 数组，例如 [{"phone":"手机号","ticket":"已有Ticket","token":"已有Token","cookie":"已有Cookie"}]。同手机号会与账密配置合并。'},
    {"key": "session_renew_enable", "label": "自动刷新登录会话（不订购套餐）", "type": "bool", "default": True},
    {"key": "make_enable", "label": "核验活动免费创作（当前缺少静音输出协议）", "type": "bool", "default": False},
    {"key": "claim_enable", "label": "领取已有中奖话费", "type": "bool", "default": True},
    {"key": "redeem_enable", "label": "核验积分兑换10元话费（缺少实时成本协议）", "type": "bool", "default": False},
    {"key": "draw_enable", "label": "核验积分抽奖（缺少实时成本协议）", "type": "bool", "default": False},
]
DEFAULTS = {f["key"]: f.get("default", "") for f in FIELDS}
BASE_URL = "https://ai.imusic.cn"
ACTIVITY = "ai119"
CHANNEL = "156000008410"
CST = timezone(timedelta(hours=8))
PHONE_AWARDS = {"16320105", "16320205", "16320305"}
REDEEM_AWARD = "16330101"
LOGIN_RSA = ("-----BEGIN PUBLIC KEY-----\n"
             "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDBkLT15ThVgz6/NOl6s8GNPofdWzWbCkWnkaAm7O2LjkM1H7dMvzkiqdxU02jamGRHLX/ZNMCXHnPcW/sDhiFCBN18qFvy8g6VYb9QtroI09e176s+ZCtiv7hbin2cCTj99iUpnEloZm19lwHyo69u5UMiPMpq0/XKBO8lYhN/gwIDAQAB\n"
             "-----END PUBLIC KEY-----")
_ACCOUNT_LOCKS = {}
_ACCOUNT_LOCKS_GUARD = threading.Lock()


class TelecomError(RuntimeError):
    pass


class ApiError(TelecomError):
    def __init__(self, code, api=""):
        self.code = str(code) if re.fullmatch(r"[0-9]{1,8}", str(code)) else "unknown"
        super().__init__(f"{api} 返回业务码 {self.code}")


def _integer(value, fallback=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _mask(phone):
    return phone[:3] + "****" + phone[-4:]


def parse_accounts(config):
    accounts = {}
    for line in re.split(r"[&\r\n]+", str(config.get("accounts") or "")):
        if not line.strip():
            continue
        parts = line.strip().split("#", 2)
        if len(parts) < 2 or not re.fullmatch(r"1[3-9][0-9]{9}", parts[0]) or not parts[1]:
            raise TelecomError("账号格式错误，应为 手机号#密码[#AndroidID]")
        device = parts[2].strip() if len(parts) == 3 else ""
        if device and not re.fullmatch(r"[0-9a-fA-F]{16}", device):
            raise TelecomError("AndroidID 应为真实设备的16位十六进制值")
        accounts[parts[0]] = {"phone": parts[0], "password": parts[1], "android_id": device}
    raw = config.get("sessions")
    if raw:
        try:
            rows = json.loads(raw) if isinstance(raw, str) else raw
        except (ValueError, TypeError):
            raise TelecomError("已有会话 JSON 格式错误") from None
        if not isinstance(rows, list):
            raise TelecomError("已有会话应为 JSON 数组")
        for row in rows:
            if not isinstance(row, dict) or not re.fullmatch(r"1[3-9][0-9]{9}", str(row.get("phone", ""))):
                raise TelecomError("会话缺少有效手机号")
            phone = str(row["phone"])
            account = accounts.setdefault(phone, {"phone": phone})
            account.update({k: row[k] for k in ("ticket", "token", "cookie") if row.get(k)})
    return list(accounts.values())


def _store_path(phone):
    from .core import HOME
    return HOME / ("telecom_" + hashlib.sha256(phone.encode()).hexdigest()[:16] + ".json")


def _read_store(phone):
    from .core import _read_json
    return _read_json(_store_path(phone))


def _save_store(phone, data):
    from .core import _write_json
    _write_json(_store_path(phone), data)


def _account_lock(phone):
    with _ACCOUNT_LOCKS_GUARD:
        return _ACCOUNT_LOCKS.setdefault(phone, threading.RLock())


def _md(value):
    return hashlib.md5(value.encode()).hexdigest()


def _b64(value):
    return base64.b64encode(value.encode()).decode()


def encryption_context():
    stamp = str(time.time_ns() // 1000000)
    nonce = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(16))
    return {"imencrypt": "1", "imtimestamp": stamp, "imrandomnum": nonce,
            "imencryptkey": _md(_b64(_md(stamp) + nonce) + nonce)}


def _cipher(headers, response=False):
    stamp, nonce, key = (headers[k] for k in ("imtimestamp", "imrandomnum", "imencryptkey"))
    if response:
        key, iv = _md(_b64(stamp) + key + _md(nonce)), _md(_b64(nonce) + key + _md(stamp))
    else:
        key, iv = _md(_b64(nonce) + _md(stamp) + key), _md(_b64(stamp) + _md(nonce) + key)
    return AES.new(key[:16].encode(), AES.MODE_CBC, iv[:16].encode())


def encrypt_payload(payload, headers):
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    return base64.b64encode(_cipher(headers).encrypt(pad(raw, 16))).decode()


def decrypt_payload(payload, headers):
    return json.loads(unpad(_cipher(headers, True).decrypt(base64.b64decode(payload, validate=True)), 16).decode())


def _des3(value, decrypt=False):
    cipher = DES3.new(b"1234567`90koiuyhgtfrdews", DES3.MODE_CBC, bytes(8))
    if decrypt:
        return unpad(cipher.decrypt(bytes.fromhex(value)), 8).decode()
    return cipher.encrypt(pad(value.encode(), 8)).hex()


def _telecom_ticket(session, phone, cache):
    root = ET.Element("Request")
    header = ET.SubElement(root, "HeaderInfos")
    fields = {"Code": "getSingle", "Timestamp": datetime.now(CST).strftime("%Y%m%d%H%M%S"),
              "BroadAccount": "", "BroadToken": "", "ClientType": "#9.6.1#channel50#iPhone 14 Pro Max#",
              "ShopId": "20002", "Source": "110003", "SourcePassword": "Sid98s",
              "Token": cache["token"], "UserLoginName": phone}
    for key, value in fields.items():
        ET.SubElement(header, key).text = str(value)
    content = ET.SubElement(root, "Content")
    ET.SubElement(content, "Attach").text = "test"
    body = ET.SubElement(content, "FieldData")
    ET.SubElement(body, "TargetId").text = _des3(str(cache["userId"]))
    ET.SubElement(body, "Url").text = "4a6862274835b451"
    response = session.post("https://appgologin.189.cn:9031/map/clientXML", data=ET.tostring(root, encoding="utf-8"),
                            headers={"Content-Type": "application/xml; charset=UTF-8"}, timeout=20)
    response.raise_for_status()
    match = re.search(r"<Ticket>(.*?)</Ticket>", response.text)
    if not match:
        raise TelecomError("电信未返回 Ticket，请更新登录凭据")
    return _des3(match.group(1), True)


def telecom_login(account, store):
    phone = account["phone"]
    with requests.Session() as session:
        cache = store.get("telecom_login") or {}
        if cache.get("token") and cache.get("userId"):
            try:
                return _telecom_ticket(session, phone, cache)
            except (TelecomError, requests.RequestException, ValueError):
                pass
        if not account.get("password"):
            raise TelecomError("会话已失效，缺少账密，无法自动续期")
        stamp = datetime.now(CST).strftime("%Y%m%d%H%M%S")
        device = account.get("android_id", "")
        # 没有真实 AndroidID 时使用原协议 iOS 分支，不制造 AndroidID 绕过风控。
        device_uid = "" if device else secrets.token_hex(8)
        head = f"Xiaomi 20 8.0.0.{device[:12]}" if device else f"iPhone 14 15.4.{device_uid[:12]}"
        cipher = PKCS1_v1_5.new(RSA.import_key(LOGIN_RSA))
        encrypted = base64.b64encode(cipher.encrypt(f"{head}{phone}{stamp}{account['password']}0$$$0.".encode())).decode()
        encode = lambda value: "".join(chr(ord(c) + 2) for c in value)
        body = {"loginType": "4", "accountType": "", "loginAuthCipherAsymmertric": encrypted,
                "deviceUid": device_uid, "phoneNum": encode(phone), "isChinatelecom": "" if device else "0",
                "systemVersion": "8.0.0" if device else "15.4.0", "authentication": encode(account["password"])}
        if device:
            body.update(androidId=encode(device), loginAuthCipher="")
        headers = {"code": "userLoginNormal", "timestamp": stamp, "broadAccount": "", "broadToken": "",
                   "clientType": "#11.0.0#channel8#Xiaomi 20#" if device else "#10.5.0#channel50#iPhone 14 Pro Max#",
                   "shopId": "20002", "source": "110003", "sourcePassword": "Sid98s", "token": "", "userLoginName": encode(phone)}
        response = session.post("https://appgologin.189.cn:9031/login/client/userLoginNormal",
                                json={"headerInfos": headers, "content": {"attach": "test", "fieldData": body}}, timeout=20)
        response.raise_for_status()
        data = response.json().get("responseData", {}).get("data", {}).get("loginSuccessResult") or {}
        if not data.get("token") or not data.get("userId"):
            raise TelecomError("电信账密登录未成功，请核对凭据或在官方渠道处理验证")
        store["telecom_login"] = {"token": data["token"], "userId": data["userId"]}
        _save_store(phone, store)
        return _telecom_ticket(session, phone, data)


def checked(response, api=""):
    if not isinstance(response, dict):
        raise TelecomError(f"{api} 响应格式异常，操作结果待确认")
    code = response.get("code")
    if isinstance(code, bool) or not re.fullmatch(r"[0-9]{1,8}", str(code)) or str(code) == "0":
        raise TelecomError(f"{api} 响应缺少明确业务结果，操作结果待确认")
    if str(code) != "0000":
        raise ApiError(code, api)
    return response.get("data")


class Client:
    def __init__(self, account, config, store):
        self.account, self.config, self.store = account, config, store
        self.phone = account["phone"]
        saved = store.get("session") or {}
        self.imported_session = {key: account[key] for key in ("ticket", "token", "cookie") if account.get(key)}
        self.import_fingerprint = (hashlib.sha256(json.dumps(
            self.imported_session, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
            if self.imported_session else "")
        # A matching import is static configuration; the cache may contain a
        # newer rotated ticket/token. A changed import replaces that source.
        legacy_cache = bool(saved) and "import_fingerprint" not in saved
        changed_import = (bool(self.imported_session) and not legacy_cache
                          and saved.get("import_fingerprint") != self.import_fingerprint)
        initial = self.imported_session if changed_import or not saved else saved
        self.retry_imported_session = legacy_cache and bool(self.imported_session)
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "CtClient;13.3.0;Android;14;V2203A;" + _b64(self.phone[-6:]).rstrip("=") + "!#!" + _b64(self.phone[:5]).rstrip("="),
                                     "Accept": "application/json, text/plain, */*", "Origin": BASE_URL,
                                     "Referer": BASE_URL + "/h5v/fusion/ai-luck-winnew?cc=" + CHANNEL, "X-Requested-With": "com.ct.client"})
        self.verified = False
        self._use_session(initial)

    def _use_session(self, values):
        self.token = str(values.get("token") or "")
        self.ticket = str(values.get("ticket") or "")
        cookie = values.get("cookie") or {}
        if isinstance(cookie, str):
            cookie = dict(p.strip().split("=", 1) for p in cookie.split(";") if "=" in p)
        if not isinstance(cookie, dict):
            raise TelecomError("已有会话 Cookie 格式错误")
        self.session.cookies.clear()
        for name, value in cookie.items():
            self.session.cookies.set(str(name), str(value), domain="ai.imusic.cn", path="/")
        self.verified = False

    def close(self):
        self.session.close()

    def _save_session(self):
        self.store["session"] = {"token": self.token, "ticket": self.ticket,
                                 "import_fingerprint": self.import_fingerprint,
                                 "cookie": {c.name: c.value for c in self.session.cookies if c.domain.lstrip(".") == "ai.imusic.cn"}}
        _save_store(self.phone, self.store)

    def post(self, path, payload, encrypted=True):
        headers = {}
        if self.token:
            headers["Authorization"] = self.token if self.token.lower().startswith("bearer ") else "Bearer " + self.token
        if encrypted:
            headers.update(encryption_context())
            kwargs = {"params": {"formData": encrypt_payload(payload, headers)}}
        else:
            kwargs = {"json": payload}
        try:
            response = self.session.post(BASE_URL + path, headers=headers, timeout=25, allow_redirects=False, **kwargs)
            response.raise_for_status()
            try:
                data = response.json()
            except ValueError:
                data = response.text.strip()
            if isinstance(data, str) and encrypted:
                data = decrypt_payload(data, headers)
            if not isinstance(data, dict):
                raise TelecomError("爱音乐响应格式异常")
        except requests.RequestException:
            raise TelecomError("爱音乐请求失败或超时") from None
        except (ValueError, KeyError):
            raise TelecomError("爱音乐响应无法解析") from None
        token = response.headers.get("Authorization")
        if token:
            self.token = token
            if self.verified:
                self._save_session()
        return data

    def login(self):
        def attempt():
            payload = {"portal": "45", "channelId": CHANNEL}
            payload.update({"ticket": self.ticket} if self.ticket else {"user118100cn": "user118100cn"})
            result = self.post("/vapi/vue_login/sso_login_v2", payload, False)
            if str(result.get("returnCode")) != "0000" or not result.get("token"):
                return False
            if str(result.get("mobile", "")) != self.phone:
                self.token = ""
                self.session.cookies.clear()
                raise TelecomError("爱音乐登录身份与配置手机号不一致")
            self.token, self.verified = str(result["token"]), True
            self._save_session()
            return True
        if attempt():
            return
        if self.retry_imported_session:
            self.retry_imported_session = False
            self._use_session(self.imported_session)
            if attempt():
                return
        if not self.config.get("session_renew_enable", True):
            raise TelecomError("登录会话无效，自动续期已关闭")
        self.ticket = telecom_login(self.account, self.store)
        if not attempt():
            raise TelecomError("Ticket 换取爱音乐会话失败")

    def api(self, name, params=None, plain=False):
        if not self.verified:
            raise TelecomError("账号身份未经核对")
        payload = {"channelId": CHANNEL, "portal": "45", "mobile": self.phone, **(params or {}), "apiName": name}
        if plain:
            # 该模板查询在附件协议中使用 query string，而非 JSON body。
            headers = {"Authorization": self.token if self.token.lower().startswith("bearer ") else "Bearer " + self.token}
            try:
                response = self.session.post(BASE_URL + "/hapi/de/api", params=payload, headers=headers, timeout=25, allow_redirects=False)
                response.raise_for_status()
                return checked(response.json(), name)
            except requests.RequestException:
                raise TelecomError("爱音乐模板查询失败") from None
        return checked(self.post("/hapi/en/api", payload), name)

    def activity(self, name, **params):
        return self.api("act/LaborApi/" + name, {"activityId": ACTIVITY, **params})

    def records(self, name):
        rows = []
        for page in range(1, 11):
            data = self.activity(name, pageNo=page, pageSize=50)
            if not isinstance(data, dict) or not isinstance(data.get("list"), list):
                raise TelecomError("活动记录格式异常")
            rows.extend(r for r in data["list"] if isinstance(r, dict))
            if len(data["list"]) < 50:
                return rows
        raise TelecomError("活动记录超过查询范围，停止依赖不完整记录的写入")

    def score(self):
        data = self.activity("getOperationTotalScoreOrRemainingScore")
        try:
            return {"total": int(data["totalScore"]), "remaining": int(data["remainingScore"])}
        except (KeyError, ValueError, TypeError):
            raise TelecomError("活动积分格式异常") from None

    def quota(self):
        data = self.api("ismp/IsmpApi/queryAiMakePkgInfo", {"aid": ACTIVITY})
        return max(0, _integer((data or {}).get("privilegeVrbtAIVideoLeftNum")))


def _date(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp.replace(tzinfo=CST) if stamp.tzinfo is None else stamp.astimezone(CST)
    except ValueError:
        raise TelecomError("服务端活动日期格式异常") from None


def creation_points(records, issue):
    start, end = _date(issue["startTime"]), _date(issue["endTime"])
    return sum(max(0, _integer(r.get("score"))) for r in records
               if ("制作" in str(r.get("scoreDesc", "")) or "创作" in str(r.get("scoreDesc", "")))
               and str(r.get("scoreType")) not in {"-1", "-2"} and start <= _date(r.get("createDate")) <= end)


def _claim_confirmed(rows, award_id):
    return any(str(row.get("awardId")) == str(award_id) and str(row.get("status")) == "1" for row in rows)


class Activity:
    def __init__(self, client, config, store, log):
        self.client, self.config, self.store, self.log = client, config, store, log
        self.errors, self.pending = [], []
        self.completed = {"makes": 0, "draws": 0, "redeemed": 0, "bill_claimed": 0}

    def _save(self):
        _save_store(self.client.phone, self.store)

    def _read_for_guard(self, guard):
        kind = guard.get("kind")
        if kind == "make":
            return creation_points(self.client.records("getOperationRecordList"), guard["issue"]) > guard["before"]
        rows = self.client.records("getOperationPrizeRecordList")
        if kind == "claim":
            return _claim_confirmed(rows, guard["award_id"])
        previous = set(guard.get("ids", []))
        if kind == "redeem":
            return any(str(r.get("awardId")) not in previous and str(r.get("awardIndex")) == REDEEM_AWARD for r in rows)
        if kind == "draw":
            return any(r.get("awardId") and str(r["awardId"]) not in previous for r in rows)
        return False

    def reconcile(self):
        guard = self.store.get("pending")
        if not guard:
            return True
        try:
            confirmed = self._read_for_guard(guard)
        except (TelecomError, requests.RequestException, ValueError, KeyError):
            self.pending.append("上次操作回读失败，保留待确认状态并阻止重复写入")
            return False
        if confirmed:
            self.store.pop("pending", None)
            self._save()
            self.log("上次待确认操作已由活动记录回读确认")
            return True
        self.pending.append("上次操作结果尚未确认，已阻止重复写入；请在官方活动中核对")
        return False

    def mutate(self, guard, call, counter):
        if self.store.get("pending"):
            return False
        self.store["pending"] = guard
        self._save()
        try:
            call()
        except ApiError as exc:
            # 明确失败也先核验；本轮不重放，后续仅对明确拒绝解除保护。
            self.errors.append(str(exc))
            if self._read_for_guard(guard):
                self.store.pop("pending", None)
                self._save()
                self.completed[counter] += 1
                return True
            self.store.pop("pending", None)
            self._save()
            return False
        except (TelecomError, requests.RequestException):
            self.log("写入响应不明确，正在只读核验")
        try:
            if self._read_for_guard(guard):
                self.store.pop("pending", None)
                self._save()
                self.completed[counter] += 1
                return True
        except (TelecomError, requests.RequestException, ValueError, KeyError):
            pass
        self.pending.append(f"{guard['kind']} 已提交但回读未确认，已停止后续写入")
        return False

    def claim(self):
        if not self.config.get("claim_enable", True):
            return
        for row in self.client.records("getOperationPrizeRecordList"):
            if str(row.get("awardIndex")) in PHONE_AWARDS and str(row.get("status")) == "0" and row.get("awardId"):
                guard = {"kind": "claim", "award_id": str(row["awardId"])}
                if not self.mutate(guard, lambda: self.client.activity("extractPhoneBill", awardId=row["awardId"]), "bill_claimed"):
                    break

    def make(self, issue):
        if not self.config.get("make_enable", False):
            return
        quota = self.client.quota()
        if not quota:
            self.log("当前没有可用的活动创作额度")
            return
        # 活动视频模板可能自带音乐，附件未提供静音输出的可核验协议。
        # 不因素材或配乐字段留空就假定输出没有音乐，也不自动发起生成。
        self.pending.append("免费创作额度可用，但尚无可核验的静音输出协议，创作保留待办")

    def spend(self):
        if self.store.get("pending"):
            return
        if not self.config.get("redeem_enable", False) and not self.config.get("draw_enable", False):
            return
        # 附件把兑换成本/面额、抽奖成本写成常量，且积分查询不区分付费来源。
        # 在实时规则与免费来源都能核对前，不消耗账号现有积分。
        self.client.score()
        if self.config.get("redeem_enable", False):
            self.pending.append("积分兑换待核验：缺少实时话费面额、消耗成本和积分免费来源信息")
        if self.config.get("draw_enable", False):
            self.pending.append("积分抽奖待核验：缺少实时抽奖成本和积分免费来源信息")

    def run(self):
        before = self.client.score()
        issue = self.client.activity("getOperationCurrentIssueInfo")
        if not isinstance(issue, dict) or not issue.get("startTime") or not issue.get("endTime"):
            raise TelecomError("服务端未提供有效活动期")
        if not _date(issue["startTime"]) <= datetime.now(CST) <= _date(issue["endTime"]):
            return {"ok": True, "summary": "当前不在活动期，未执行写入", "phone": _mask(self.client.phone), "points": before}
        if self.reconcile():
            for action in (self.claim, lambda: self.make(issue), self.spend, self.claim):
                if self.store.get("pending"):
                    break
                try:
                    action()
                except (TelecomError, requests.RequestException, ValueError, KeyError) as exc:
                    self.errors.append(str(exc) if isinstance(exc, TelecomError) else "活动查询失败")
        after = before
        try:
            after = self.client.score()
        except (TelecomError, requests.RequestException):
            self.pending.append("最终积分回读失败，保留最近确认积分")
        return {"ok": not self.errors and not self.pending, "phone": _mask(self.client.phone), "points_before": before, "points": after,
                **self.completed, "pending": self.pending, "errors": self.errors,
                "summary": f"确认创作{self.completed['makes']}次、抽奖{self.completed['draws']}次、兑换{self.completed['redeemed']}次、领奖{self.completed['bill_claimed']}次；积分{before['remaining']}→{after['remaining']}"}


def _run_account(account, config, log, readonly=False):
    # A status refresh also persists rotated login credentials. Hold the same
    # lock through its read/modify/write cycle so it cannot overwrite a task's
    # newly saved pending-write guard with an earlier store snapshot.
    with _account_lock(account["phone"]):
        return _run_account_locked(account, config, log, readonly)


def _run_account_locked(account, config, log, readonly=False):
    store = _read_store(account["phone"])
    client = Client(account, config, store)
    try:
        client.login()
        if readonly:
            return {"ok": True, "name": _mask(account["phone"]), "phone": _mask(account["phone"]), "points": client.score(),
                    "issue": client.activity("getOperationCurrentIssueInfo"), "quota": client.quota(),
                    "pending": bool(store.get("pending"))}
        return Activity(client, config, store, log).run()
    finally:
        client.close()


def run(config, log):
    try:
        accounts = parse_accounts(config)
    except TelecomError as exc:
        return {"ok": False, "summary": str(exc)}
    if not accounts:
        return {"ok": False, "summary": "未配置电信账号或已有会话"}
    results = []
    for account in accounts:
        prefix = _mask(account["phone"])
        try:
            result = _run_account(account, config, lambda message: log(f"[{prefix}] {message}"))
        except Exception as exc:
            result = {"ok": False, "phone": prefix, "summary": str(exc) if isinstance(exc, TelecomError) else "电信任务异常，请检查网络和凭据"}
        result.setdefault("name", prefix)
        results.append(result)
        log(f"[{prefix}] {result['summary']}")
        for message in result.get("pending", []) + result.get("errors", []):
            log(f"[{prefix}] {message}")
    ok_count = sum(bool(r.get("ok")) for r in results)
    return {"ok": ok_count == len(results), "summary": f"电信AI奇遇：{ok_count}/{len(results)}个账号完成核验", "accounts": results}


def status(config, log):
    accounts = parse_accounts(config)
    if not accounts:
        raise TelecomError("未配置电信账号或已有会话")
    results = [_run_account(account, config, log, True) for account in accounts]
    return {"accounts": results, "summary": f"已只读查询{len(results)}个电信账号"}
