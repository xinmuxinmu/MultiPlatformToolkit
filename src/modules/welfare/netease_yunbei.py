"""网易云音乐 · 云贝任务 —— 福利签到适配版。

移植自《网易云.js》（含《网易云.云贝任务.py》同名协议的签到 / 预约 / 探索小众歌曲接口）：
- eapi 通道：AES-128-ECB(EAPI_KEY) 加密 params，接口如 distribution/list、distribution/create。
- xeapi 通道：C/S/R 三段（AES-ECB + X25519 + AES-128-GCM），公钥从 /api/bsr/sk/get 现拉。
任务包含签到、预约、探索小众歌曲、视频 L1/L2、宝箱和抽奖。
红包雨沿用原稿的可选流程；打开应用沿用原稿的入口查询，未验证的领取协议不自动提交。
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import json
import os
import random
import re
import time
from urllib.parse import parse_qs, unquote, urlencode, urlparse

import requests
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NAME = "网易云云贝"
GROUP = "音乐"
DESCRIPTION = "网易云音乐云贝中心：签到、预约、探索小众歌曲、视频 L1/L2、宝箱、刮刮乐 / 翻卡 / 扭蛋、红包雨及任务领奖。"
ADS_REMOVED: list[str] = []
NOTES = [
    "Cookie 从网易云音乐网页/客户端抓取，至少包含 MUSIC_U；每行一个账号，可写成 备注#Cookie。",
    "云贝到账有延迟：探索小众歌曲的云贝不是即时入账，以平台为准。",
    "视频、宝箱与抽奖按服务端下发的入口、次数和冷却执行，各项可单独关闭。",
    "红包雨与宝箱追加沿用原脚本默认关闭，可按需开启；打开应用当前仅查询入口，需要在 App 中完成。",
]

FIELDS = [
    {"key": "cookies", "label": "Cookie（每行一个账号，可写 备注#Cookie）", "type": "textarea", "secret": True,
     "default": "", "placeholder": "MUSIC_U=...; __csrf=...; NMCID=...", "help": "留空保存表示保持已保存的内容不变。"},
    {"key": "sign_enable", "label": "每日签到", "type": "bool", "default": True},
    {"key": "reserve_enable", "label": "预约领云贝", "type": "bool", "default": True},
    {"key": "song_enable", "label": "探索小众歌曲", "type": "bool", "default": True},
    {"key": "video_enable", "label": "看视频赚云贝（L1 / L2）", "type": "bool", "default": True},
    {"key": "chest_enable", "label": "定时宝箱及宝箱视频", "type": "bool", "default": True},
    {"key": "scratch_enable", "label": "刮刮乐（含广告换次数）", "type": "bool", "default": True},
    {"key": "flip_enable", "label": "好运翻卡（含广告换次数）", "type": "bool", "default": True},
    {"key": "gashapon_enable", "label": "扭蛋抽奖（含广告换次数）", "type": "bool", "default": True},
    {"key": "red_packet_enable", "label": "红包雨（原脚本可选任务）", "type": "bool", "default": False},
    {"key": "external_enable", "label": "打开应用领云贝（查询入口）", "type": "bool", "default": False},
    {"key": "chest_bonus_enable", "label": "宝箱视频追加奖励", "type": "bool", "default": False},
    {"key": "video_rounds", "label": "视频轮数（0 为按剩余阶段）", "type": "int", "default": 0},
    {"key": "chest_max_rounds", "label": "宝箱视频最多轮数", "type": "int", "default": 50},
    {"key": "watch_gap_seconds", "label": "视频轮间隔（秒）", "type": "float", "default": 12},
    {"key": "l2_gap_seconds", "label": "视频追加间隔（秒）", "type": "float", "default": 12},
    {"key": "lottery_ad_enable", "label": "抽奖次数用尽时看广告换次数", "type": "bool", "default": True},
    {"key": "lottery_token", "label": "抽奖 checkToken（可选）", "type": "secret", "secret": True, "default": ""},
    {"key": "claim_enable", "label": "领取已完成任务", "type": "bool", "default": True},
    {"key": "gap_seconds", "label": "任务间隔（秒）", "type": "float", "default": 3},
]
DEFAULTS = {field["key"]: field.get("default", "") for field in FIELDS}

EAPI_HOST = "interface3.music.163.com"
XEAPI_HOST = "interface.music.163.com"
EAPI_KEY = b"e82ckenh8dichen8"
XEAPI_STATIC_KEY = bytes.fromhex("ab1d5a430f6bb04a3f01e81ddd72bd916d5ce591248ac128714806d7f8fb1b84")
XEAPI_SIGN_KEY = "mUHCwVNWJbunMqAHf5MImuirT6plvs6VSFW62MGHstFQxhBGdEoIhLItH3djc4+FB/OKty3+lL2rGeoFBpVe5g=="
SONG_TASK_NAME = "探索小众歌曲"
SONG_TASK_MAX = 10
SONG_TASK_POINT = 150
UA = ("NeteaseMusic/9.6.35.261123203144(9006035);Dalvik/2.1.0 (Linux; U; Android 13; "
      "KB2000 Build/RKQ1.211119.001)")
AD_POSITION = 400002
PLAY_ACTIVITIES = {
    "scratch": {"name": "刮刮乐", "playId": "4274502", "sourceCode": "AD_INCOME_SCRATCH",
                "platformId": "1619002", "missionId": "16677251", "quota": 10, "sources": [70, 85]},
    "flip": {"name": "好运翻卡", "playId": "4268502", "sourceCode": "AD_INCOME_RAFFLE_FLIP",
             "platformId": "1617002", "missionId": "17514252", "quota": 30, "sources": [81, 83]},
    "gashapon": {"name": "扭蛋抽奖", "playId": "4236504", "sourceCode": "AD_INCOME_GASHAPON",
                 "platformId": "1607003", "missionId": "16669252", "quota": 10, "sources": [88]},
}


def _json(value) -> dict:
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _ad_entrance(url: str, source: int) -> dict | None:
    if not url:
        return None
    query = parse_qs(urlparse(url).query)
    ext = _json(query.get("ext", [""])[0])
    pre = _json(ext.get("preExtraInfo"))
    return {"source": int(query.get("source", [source])[0]), "pre": pre,
            "worth": int(((pre.get("preRights") or {}).get("resource") or {}).get("worth") or 0)}


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _aes_ecb_encrypt(key: bytes, plain: bytes) -> bytes:
    pad = 16 - (len(plain) % 16)
    data = plain + bytes([pad]) * pad
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return encryptor.update(data) + encryptor.finalize()


def _aes_ecb_decrypt(key: bytes, buf: bytes) -> bytes:
    decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    out = decryptor.update(buf) + decryptor.finalize()
    if out:
        pad = out[-1]
        if 0 < pad <= 16:
            out = out[:-pad]
    return out


def eapi_params(uri: str, data: dict) -> str:
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    digest = _md5(f"nobody{uri}use{text}md5forencrypt")
    plain = f"{uri}-36cd479b6b5-{text}-36cd479b6b5-{digest}".encode("utf-8")
    return _aes_ecb_encrypt(EAPI_KEY, plain).hex()


def _as_json(plain: bytes):
    try:
        text = plain.decode("utf-8")
        if text.strip().startswith("{"):
            return json.loads(text)
    except Exception:
        pass
    return None


def decode_resp(buf: bytes) -> dict:
    txt = buf.decode("utf-8", "replace").strip()
    if txt.startswith("{"):
        try:
            return json.loads(txt)
        except ValueError:
            pass
    candidates: list[bytes] = []
    try:
        candidates.append(base64.b64decode(txt))
    except Exception:
        pass
    if buf and len(buf) % 16 == 0:
        candidates.append(buf)
    for decode in (bytes.fromhex, base64.b64decode):
        try:
            candidates.append(decode(txt))
        except Exception:
            continue
    for raw in candidates:
        if not raw:
            continue
        for decrypt in (lambda x: x, lambda x: _aes_ecb_decrypt(EAPI_KEY, x) if len(x) % 16 == 0 else b""):
            try:
                plain = decrypt(raw)
            except Exception:
                continue
            if not plain:
                continue
            if plain[:2] == b"\x1f\x8b":
                # e_r=true 的响应是 AES-ECB 加密的 gzip 数据
                try:
                    plain = gzip.decompress(plain)
                except Exception:
                    continue
            data = _as_json(plain)
            if data is not None:
                return data
    raise ValueError("响应解密失败: " + txt[:100])


def parse_cookie(text: str) -> dict:
    out = {}
    for kv in str(text or "").split(";"):
        if "=" in kv:
            k, v = kv.split("=", 1)
            out[k.strip()] = v.strip()
    return out


class NeteaseError(Exception):
    pass


class Client:
    """一个账号的网易云云贝会话（eapi + xeapi）。"""

    def __init__(self, cookie: str, log=None, gap: float = 3.0):
        self.cookie = cookie
        self.log = log or (lambda _msg: None)
        self.gap = gap
        self.ck = parse_cookie(cookie)
        self.device_id = self.ck.get("deviceId") or self.ck.get("sDeviceId") or ""
        self.music_u = self.ck.get("MUSIC_U", "")
        self.s = requests.Session()
        self.s.headers.update({
            "user-agent": UA,
            "accept-encoding": "gzip",
        })
        self.xe_key = None
        self.xe_session_id = ""
        self.xe_session_key = ""

    # ---------- 通用请求头 ----------
    def _base_headers(self) -> dict:
        return {
            "x-music-u": self.music_u,
            "x-deviceid": self.device_id,
            "x-sdeviceid": self.device_id,
            "x-os": "android",
            "x-osver": "13",
            "x-appver": "9.6.35",
            "x-buildver": "261123203144",
            "x-aeapi": "true",
            "x-music-loc-site": "300_rn-cloudshell-center@index",
            "cmpageid": "page_new_cloud_center_homepage",
            "cookie": self.cookie,
        }

    # ---------- eapi ----------
    def request(self, uri: str, data: dict) -> dict:
        body = "params=" + requests.utils.quote(eapi_params(uri, data), safe="")
        headers = self._base_headers()
        headers["content-type"] = "application/x-www-form-urlencoded"
        url = f"https://{EAPI_HOST}/eapi" + uri.removeprefix("/api")
        r = self.s.post(url, data=body.encode("utf-8"), headers=headers, timeout=20)
        return decode_resp(r.content)

    # ---------- xeapi ----------
    def _xeapi_key(self) -> dict:
        if self.xe_key:
            return self.xe_key
        nonce = "".join(str(int.from_bytes(os.urandom(1), "big") % 10) for _ in range(16))
        timestamp = str(int(time.time() * 1000))
        signature = base64.b64encode(
            hmac.new(XEAPI_SIGN_KEY.encode(), (timestamp + nonce).encode(), hashlib.sha256).digest()
        ).decode()
        form = urlencode({
            "appVersion": "9.5.61",
            "currentKeyVersion": "",
            "deviceId": requests.utils.unquote(self.device_id or ""),
            "nonce": nonce,
            "os": "android",
            "requestType": "active",
            "signature": signature,
            "t1": "",
            "t2": "",
            "timestamp": timestamp,
            "uid": "",
        })
        headers = {
            "content-type": "application/x-www-form-urlencoded",
            "user-agent": UA,
            "cookie": f"deviceId={self.device_id}",
        }
        r = self.s.post(f"https://{XEAPI_HOST}/api/bsr/sk/get", data=form.encode("utf-8"),
                        headers=headers, timeout=20)
        try:
            data = r.json()
        except ValueError as exc:
            raise NeteaseError(f"xeapi 公钥获取失败：HTTP {r.status_code}") from exc
        if data.get("code") != 200 or not (data.get("data") or {}).get("encryptedData"):
            raise NeteaseError("xeapi 公钥获取失败: " + json.dumps(data, ensure_ascii=False)[:120])
        plain = _aes_ecb_decrypt(XEAPI_STATIC_KEY, base64.b64decode(data["data"]["encryptedData"]))
        pk = json.loads(plain.decode("utf-8"))
        if not pk.get("publicKey"):
            raise NeteaseError("xeapi 公钥缺 publicKey: " + json.dumps(pk, ensure_ascii=False)[:120])
        self.xe_key = pk
        return pk

    @staticmethod
    def _mid_transform(ciphertext: bytes) -> bytes:
        rand = os.urandom(16)
        xored = bytes(ciphertext[i] ^ rand[i & 0x0F] for i in range(len(ciphertext)))
        rot = (rand[0] & 0x0F) % len(xored) if xored else 0
        return rand + xored[rot:] + xored[:rot]

    @staticmethod
    def _derive_key(shared: bytes, ephemeral_raw: bytes) -> bytes:
        prk = hmac.new(b"\x00" * 32, shared or b"\x00" * 32, hashlib.sha256).digest()
        return hmac.new(prk, ephemeral_raw + b"\x01", hashlib.sha256).digest()[:16]

    def _seal(self, data: dict):
        pk = self.xe_key
        body_data = {k: v for k, v in data.items() if k != "e_r"}
        body = urlencode(body_data) if body_data else ""
        fields = {"queryString": "e_r=true"}
        if body:
            fields["content"] = body
        plaintext = json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        dynamic_key = self.xe_session_key.encode() if self.xe_session_key else os.urandom(16)
        inner = _aes_ecb_encrypt(XEAPI_STATIC_KEY, plaintext)
        c = base64.urlsafe_b64encode(_aes_ecb_encrypt(dynamic_key, self._mid_transform(inner))).rstrip(b"=").decode()
        peer_raw = base64.b64decode(pk["publicKey"])
        priv = X25519PrivateKey.generate()
        ephemeral_raw = priv.public_key().public_bytes_raw()
        shared = priv.exchange(X25519PublicKey.from_public_bytes(peer_raw))
        aes_key = self._derive_key(shared, ephemeral_raw)
        iv = os.urandom(12)
        nonce_plain = f"{base64.b64encode(dynamic_key).decode()}|android|{pk.get('sk') or ''}".encode("utf-8")
        sealed = AESGCM(aes_key).encrypt(iv, nonce_plain, None)  # ciphertext + tag(16)
        s = base64.b64encode(ephemeral_raw + iv + sealed).decode()
        r = base64.b64encode(_aes_ecb_encrypt(XEAPI_STATIC_KEY,
                                              f"{pk.get('version')}|{self.xe_session_id}".encode())).decode()
        return c, s, r

    def request_xeapi(self, uri: str, data: dict | None = None) -> dict:
        self._xeapi_key()
        c, s, r = self._seal(data or {})
        body = urlencode({"C": c, "S": s, "R": r})
        headers = self._base_headers()
        headers.update({
            "content-type": "application/x-www-form-urlencoded",
            "x-client-enc-state": "ENCRYPTED",
        })
        url = f"https://{XEAPI_HOST}/xeapi" + uri.removeprefix("/api")
        resp = self.s.post(url, data=body.encode("utf-8"), headers=headers, timeout=20)
        if resp.headers.get("x-encr-ssid") and resp.headers.get("x-encr-sskey"):
            self.xe_session_id = resp.headers["x-encr-ssid"]
            self.xe_session_key = resp.headers["x-encr-sskey"]
        buf = resp.content
        try:
            plain = _aes_ecb_decrypt(EAPI_KEY, buf)
            if plain[:2] == b"\x1f\x8b":
                plain = gzip.decompress(plain)
            return json.loads(plain.decode("utf-8"))
        except Exception:
            try:
                return json.loads(buf.decode("utf-8", "replace"))
            except ValueError:
                return {"code": -1, "message": "xeapi 响应解析失败: " + buf.decode("utf-8", "replace")[:100]}

    # ---------- 业务 ----------
    def coin_amount(self) -> int:
        r = self.request("/api/ad/listening/coin/center/coin/info", {"e_r": True, "header": "{}"})
        return int((r.get("data") or {}).get("amount") or 0)

    def sign(self) -> tuple[bool, str]:
        r = self.request_xeapi("/api/pointmall/user/sign", {"autoReceive": True, "e_r": True, "header": "{}"})
        d = r.get("data") or {}
        if r.get("code") == 200 and d.get("sign"):
            return True, f"签到成功 +{d.get('yunbeiNum') or 0} 云贝"
        if r.get("code") == 405:
            return True, "今日已签到（405）"
        return False, f"签到失败 code={r.get('code')} {r.get('message', '')}"

    def reserve(self) -> tuple[bool, str]:
        r = self.request_xeapi("/api/new/yunbei/activity/reserve/info")
        d = r.get("data") or {}
        if not d.get("reqId"):
            return False, "预约：没有 reqId，无法领取"
        if "BOOKED" in str(d.get("type") or "") and int(d.get("currentAmount") or 0) > 0:
            g = self.request_xeapi("/api/new/yunbei/activity/reserve/reward/receive", {"reqId": d["reqId"]})
            gd = g.get("data") or {}
            if g.get("code") == 200:
                return True, f"预约奖励 +{gd.get('currentAmount') or 0} 云贝"
            return False, f"预约奖励领取失败 code={g.get('code')} {g.get('message', '')}"
        b = self.request_xeapi("/api/new/yunbei/activity/reserve/booked", {"reqId": d["reqId"]})
        if b.get("code") == 200:
            return True, "已预约，等待到点领云贝"
        return False, f"预约失败 code={b.get('code')} {b.get('message', '')}"

    def song_status(self) -> dict:
        r = self.request("/api/ad/power/yunbei/distribution/list", {"e_r": True, "header": "{}"})
        d = r.get("data") or {}
        return {"times": int(d.get("times") or 0), "amount": float(d.get("amount") or 0),
                "single": int(d.get("singleAmount") or SONG_TASK_POINT)}

    def song_task(self) -> tuple[int, str]:
        st = self.song_status()
        remain = max(0, SONG_TASK_MAX - st["times"])
        if remain == 0:
            return 0, f"今日已完成 {st['times']}/{SONG_TASK_MAX} 次，累计 {st['amount']} 云贝"
        rec = self.request("/api/ad/power/yunbei/distribution/recommend/song",
                           {"offset": 0, "limit": 10, "e_r": True, "header": "{}"})
        songs = rec.get("data") if isinstance(rec.get("data"), list) else []
        if songs:
            self.log("  推荐歌曲：" + " / ".join(str(s.get("songName", "")) for s in songs[:3]))
        done = 0
        for i in range(remain):
            r = self.request("/api/ad/power/yunbei/distribution/create",
                             {"yunbeiAmount": st["single"], "e_r": True, "header": "{}"})
            if r.get("code") == 200 and r.get("data") is True:
                done += 1
                self.log(f"  ✓ 第 {st['times'] + done} 次完成（+{st['single']}，延迟入账）")
            else:
                return done, f"第 {st['times'] + done + 1} 次失败 code={r.get('code')} {r.get('message', '')}"
            time.sleep(2.5)
        return done, f"本次完成 {done} 次 × {st['single']} = {done * st['single']} 云贝（延迟入账）"

    def claim_tasks(self) -> tuple[bool, str]:
        a = self.request_xeapi("/api/new/yunbei/task/list/all", {"e_r": True, "header": "{}"})
        self._check(a, "任务列表查询")
        raw = a.get("data") or {}
        task_list = ((raw.get("data") or {}).get("taskList") if isinstance(raw.get("data"), dict) else None) \
            or raw.get("taskList") or []
        claimable = [x for x in task_list if isinstance(x, dict) and int(x.get("status") or 0) == 100
                     and int(x.get("userTaskId") or 0) > 0]
        if not claimable:
            return True, "没有已完成待领取的任务"
        got = 0
        for t in claimable:
            r = self.request_xeapi("/api/usertool/task/point/receive", {
                "userTaskId": t["userTaskId"], "depositCode": 0, "period": 0, "e_r": True, "header": "{}",
            })
            if r.get("code") == 200:
                got += 1
                self.log(f"  ✓ 领取 {t.get('taskName') or t.get('taskCode')}（{t.get('taskPoint')} 云贝）")
            else:
                self.log(f"  ✗ 领取 {t.get('taskName') or t.get('taskCode')} 失败 code={r.get('code')} {r.get('message', '')}")
            time.sleep(1.2)
        return got == len(claimable), f"已领取 {got}/{len(claimable)} 个任务奖励"

    # 以下广告业务按可读原稿的入口、回传字段和次序恢复，复用现有请求通道。
    def stage_info(self) -> dict | None:
        r = self.request("/api/ad/listening/new/yunbei/homepage/stage/info",
                         {"e_r": True, "entranceType": "YUNBEI_CENTER", "header": "{}"})
        self._check(r, "视频阶段查询")
        d = r.get("data") or {}
        entrance = _ad_entrance(d.get("actionUrl", ""), 58)
        if entrance is not None:
            entrance.update(idx=d.get("currentIndex"), total=d.get("totalStage"))
        return entrance

    @staticmethod
    def _check(response: dict, label: str):
        if response.get("code") != 200:
            raise NeteaseError(f"{label}失败 code={response.get('code')} {response.get('message') or ''}")

    def _ad_uid(self) -> int:
        match = re.search(r"\.(\d{10,})\.", self.ck.get("NMCID", ""))
        return int(match[1]) if match else 0

    def _ad_ext(self, pre: dict, source: int) -> dict:
        agent = ("Mozilla/5.0 (Linux; Android 13; KB2000 Build/RKQ1.211119.001; wv) "
                 "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/103.0.5060.129 "
                 "Mobile Safari/537.36 NeteaseMusic/9.6.35.261123203144")
        return {
            "terminal": "KB2000", "network": 1, "op": 1, "dev_type": 1,
            "resolution": {"width": 1080, "height": 2165},
            "adReqId": f"{self._ad_uid()}_{int(time.time() * 1000)}_{random.randint(1000, 9999)}",
            "memory": "7893585920", "disk": "113046827008", "mobilename": "KB2000",
            "ipv4": "", "ipv6": "", "android_id": unquote(self.device_id), "manufacturer": "OnePlus",
            "lbs": '{"latitude":"4.9E-324","longitude":"4.9E-324"}', "opensdkVer": 638067200,
            "wxApiVer": "671108658", "wxInstalled": True, "supportWechatCanvas": True,
            "supportQuickApp": True, "oaid": self.ck.get("oaid", ""),
            "newAgent": agent, "useragent": agent, "teenMode": False, "homePageType": 1,
            "sourceFrame": "note", "subOsName": "", "subOsVersion": "", "extDevJson": "{}",
            "bootMark": "41e083fb-5ab7-4a8a-8812-0506e40323eb", "updateMark": "1796035636.962590462",
            "isNativeSampling": False, "source": source, "backupUrl": "",
            "preExtraInfo": _dump(pre), "bizReportInfo": "",
            "rightsCommonExt": _dump({"entranceUrl": "rn-cloudshell-center@index"}),
        }

    def _ad_data(self, ad: dict, ci: dict, ext: dict, source: int) -> dict:
        timestamp = int(time.time() * 1000)
        impressid = f"{ext['adReqId']}_{timestamp // 1000}_{random.randint(10, 99)}"
        bsj = _json(_json(ad.get("generalRightsInfo")).get("benefitStatsJson"))
        return {
            "absolutePosition": 0, "adPosition": AD_POSITION, "adSource": str(ad.get("adSource") or ""),
            "ad_loc": AD_POSITION, "adid": str(ad.get("ad_id", "")), "appState": 0,
            "autoReportClick": False, "clientTime": timestamp, "context_info": _dump(ci), "dp_app_name": "",
            "dspid": str(ci.get("dsp_id") or ""),
            "extMonitorInfo": {"aliAdId": "", "dspId": str(ci.get("dsp_id") or ""),
                               "monitorType": "1", "needClickPosInfo": False, "reqId": str(ad.get("reqId") or "")},
            "id": ad.get("id"), "imgs": [ad.get("picUrl") or ""], "impressid": impressid,
            "incentiveClick": 0, "invocationStyle": 0, "isNativeSampling": False, "is_install": 1,
            "location": "10001", "material": str(ci.get("material_id") or ad.get("ad_id") or ""),
            "material_bottom": 0, "material_unit_id": 0,
            "monitors": [{"monitorClick": ad.get("monitorClick") or "", "monitorImpress": ad.get("monitorImpress") or ""}],
            "mspm": os.urandom(12).hex(), "offlineTime": int(ad.get("offlineTime") or 0),
            "onlineTime": int(ad.get("onlineTime") or 0), "page": "motivational_video_ad",
            "pid": "", "relativePosition": 0, "requestid": ext["adReqId"], "resourceType": -1,
            "rights_info": _dump({k: bsj[k] for k in ("interval", "method", "rightsExtJson", "stayTime", "strategy") if k in bsj}),
            "schedule": "", "serverreqid": str(ci.get("req_id") or ""), "showTime": 0,
            "source": source, "target": "ad_video", "text": str(ad.get("text") or "")[:3],
            "type": int(ad.get("type") or AD_POSITION), "url": str(ad.get("urlV2") or ad.get("url") or ""),
        }

    def _watch_ad(self, pre: dict, source: int) -> dict:
        ext = self._ad_ext(pre, source)
        response = self.request("/api/ad/get", {"adextjson": _dump(ext), "e_r": True,
                                                "header": "{}", "type_ids": _dump([f"{AD_POSITION}_0"])})
        ads = response.get("ads") or {}
        ad = next(iter(ads.values()), None)
        if not isinstance(ad, dict):
            raise NeteaseError(f"无广告下发 code={response.get('code')}")
        ci = _json(_json(ad.get("extJson")).get("contextInfo"))
        bsj = _json(_json(ad.get("generalRightsInfo")).get("benefitStatsJson"))
        ad_data = self._ad_data(ad, ci, ext, source)
        dev_info = {k: ext[k] for k in ("terminal", "network", "op", "dev_type", "resolution", "adReqId",
                    "mobilename", "manufacturer", "teenMode", "homePageType", "sourceFrame", "subOsName",
                    "subOsVersion", "extDevJson", "bootMark", "updateMark", "isNativeSampling", "android_id", "oaid")}
        dev_info.update(seq=9, useragent="Mozilla/5.0 (Linux; Android 13; KB2000) NeteaseMusic/9.6.35.261123203144")
        stay = min(max(float(bsj.get("stayTime") or 8), 3), 30)
        exposure = int(time.time() * 1000)
        self._check(self.request("/api/ad/monitor/impress", {
            "ad_data": _dump(ad_data), "dev_info": _dump(dev_info), "e_r": True, "header": "{}",
        }), "广告曝光")
        self.log(f"  观看广告 {stay:g} 秒（source={source}）")
        time.sleep(stay + 0.7)
        clicked = {**ad_data, "clickid": f"{ad_data['impressid']}_{int(time.time() * 1000)}_1"}
        self._check(self.request("/api/ad/monitor/incentive/video", {
            "ad_data": _dump(clicked), "dev_info": _dump(dev_info),
            "incentive_video": _dump({"stageType": 2, "playDuration": stay * 1000, "videoDuration": 29}),
            "e_r": True, "header": "{}",
        }), "广告观看上报")
        return {"ad": ad, "ci": ci, "bsj": bsj, "ad_data": ad_data, "dev_info": dev_info,
                "exposure": exposure, "click_time": exposure + int(stay * 1000)}

    def _gain_ad(self, watched: dict, source: int, rights: bool = False) -> dict:
        ad, ci, bsj = watched["ad"], watched["ci"], watched["bsj"]
        lri = _json(ad.get("listeningRightsInfo"))
        rights_ext = "" if rights else str(bsj.get("rightsExtJson") or "")
        sponsor, sub = ad.get("adSponsor") or {}, ad.get("subActionInfo") or {}
        param = {k: int(lri.get(k) or 0) for k in ("extraRightsGainMethod", "extraRightsGainDuration",
                 "rightsGainDuration", "rightsGainType", "extraRightsType", "nextRightsGainDuration")}
        param.update({
            "rightsExtJson": rights_ext, "installed": 0, "exposureTime": watched["exposure"],
            "contextInfo": _dump(ci), "playContinuously": False,
            "appInfo": _dump({"avatar": sponsor.get("avatar") or "",
                "productName": sponsor.get("nickname") or sub.get("productName") or "", "pkgName": sub.get("pkgName") or ""}),
            "source": source, "userId": self._ad_uid(),
            "rightsGainMethod": int(bsj.get("method", lri.get("rightsGainMethod", 1)) or 0),
            "creativeType": int(ad.get("creativeType") or 1), "sniffTime": 0,
            "generalRightsInfo": ad.get("generalRightsInfo") if isinstance(ad.get("generalRightsInfo"), str) else _dump(ad.get("generalRightsInfo") or {}),
            "reqUid": str(ci.get("req_id") or ""), "preExtraInfo": rights_ext, "bizReportInfo": "",
            "adPosition": AD_POSITION, "ext": _dump({"preExtraInfo": rights_ext, "bizReportInfo": ""}),
        })
        response = self.request("/api/ad/listening/rights/gain", {"reqParam": _dump(param), "e_r": True, "header": "{}"})
        self._check(response, "广告奖励领取")
        data = response.get("data") or {}
        if data.get("gainFlag") is not True:
            raise NeteaseError("广告奖励未到账：" + str(data.get("showContent") or response.get("message") or "gainFlag=false"))
        return data

    def ad_round(self, pre: dict, source: int) -> dict:
        before = self.coin_amount()
        watched = self._watch_ad(pre, source)
        self._gain_ad(watched, source)
        watched["delta"] = self.coin_amount() - before
        return watched

    def _landing(self, watched: dict):
        ad_data = {**watched["ad_data"], "clickid": f"{watched['ad_data']['impressid']}_{int(time.time() * 1000)}_1"}
        body = {"ad_data": _dump(ad_data), "dev_info": _dump(watched["dev_info"]), "e_r": True, "header": "{}"}
        self.request("/api/ad/monitor/click", body)
        for action in (10, 13, 11):
            self.request("/api/ad/monitor/conversion", {**body, "action_id": str(action), "channel": "music"})
            time.sleep(0.4)

    def video_task(self, config: dict) -> tuple[bool, str]:
        total, done, last_index = 0, 0, None
        initial = self.stage_info()
        if not initial:
            return True, "今日视频阶段已完成，未下发入口"
        rounds = max(0, int(config.get("video_rounds", 0) or 0))
        rounds = rounds or max(1, int(initial.get("total") or 0) - int(initial.get("idx") or 0))
        for index in range(rounds):
            stage = initial if index == 0 else self.stage_info()
            if not stage or stage["worth"] <= 0:
                break
            if index and stage["idx"] == last_index:
                return False, f"视频阶段未推进（{last_index}），已停止；完成 {done} 轮 +{total} 云贝"
            last_index = stage["idx"]
            watched = self.ad_round(stage["pre"], stage["source"])
            total += watched["delta"]
            done += 1
            self.log(f"  L1 第 {done} 轮 +{watched['delta']} 云贝")
            self._landing(watched)
            show = _json(watched["ad"].get("generalRightsInfo")).get("showElement") or {}
            for key in ("gainSuccessPopup", "gainSuccessSkipPopup"):
                entrance = _ad_entrance((show.get(key) or {}).get("actionUrl", ""), 520)
                if entrance and entrance["pre"].get("behaviorSeqNo"):
                    time.sleep(max(0, float(config.get("l2_gap_seconds", 12))))
                    extra = self.ad_round(entrance["pre"], entrance["source"])
                    total += extra["delta"]
                    self.log(f"  L2 追加 +{extra['delta']} 云贝")
                    self._landing(extra)
                    break
            if index + 1 < rounds:
                time.sleep(max(0, float(config.get("watch_gap_seconds", 12))))
        return True, f"完成 {done} 轮视频，到账 +{total} 云贝"

    def chest_detail(self) -> dict:
        response = self.request("/api/new/yunbei/treasure/chest/detail/info", {"e_r": True, "header": "{}"})
        self._check(response, "宝箱查询")
        data = response.get("data") or {}
        ad = data.get("adInfo") or {}
        video = _ad_entrance(ad.get("actionUrl", ""), int(ad.get("baseSource") or 523))
        if video:
            video.update(limit=ad.get("limit") is True, baseSource=int(ad.get("baseSource") or 523),
                         bonusSource=int(ad.get("bonusSource") or 524))
        return {**data, "video": video}

    def chest_task(self, config: dict) -> tuple[bool, str]:
        detail, total, done = self.chest_detail(), 0, 0
        if detail.get("limit") is True:
            return True, "宝箱今日已达上限"
        worth = int(detail.get("worth") or 0)
        if detail.get("countdownEnded") is True and detail.get("reqUid"):
            response = self.request("/api/new/yunbei/treasure/chest/receive",
                                    {"reqUid": detail["reqUid"], "e_r": True, "header": "{}"})
            self._check(response, "开宝箱")
            if response.get("data") is not True:
                return False, "开宝箱未成功，已停止"
            total += worth
            time.sleep(1.5)
            detail = self.chest_detail()
        for _ in range(max(1, int(config.get("chest_max_rounds", 50) or 50))):
            video = detail.get("video")
            if detail.get("limit") is True or not video or video["limit"]:
                break
            watched = self.ad_round(video["pre"], video["baseSource"])
            done += 1
            total += watched["delta"]
            self._landing(watched)
            if config.get("chest_bonus_enable", False) and video.get("bonusSource"):
                pre = video["pre"]
                rights = pre.get("preRights") or {}
                bonus = {**pre, "behaviorSeqNo": f"{pre.get('behaviorSeqNo', '')}_{video['bonusSource']}",
                    "preRights": {**rights, "source": video["bonusSource"], "resource": {
                        **(rights.get("resource") or {}), "bonusAmount": worth or int(detail.get("worth") or 0),
                        "extraBonus": 0, "extraWorth": 0, "hit": 1, "newVersion": True, "time": 0}}}
                time.sleep(max(0, float(config.get("l2_gap_seconds", 12))))
                extra = self.ad_round(bonus, video["bonusSource"])
                total += extra["delta"]
                self._landing(extra)
            time.sleep(max(0, float(config.get("watch_gap_seconds", 12))))
            detail = self.chest_detail()
        return True, f"宝箱视频完成 {done} 轮，奖励 +{total} 云贝"

    def lottery_chance(self, play_id: str) -> dict:
        response = self.request("/api/middle/play/lottery/day/chance/get", {"playId": play_id, "e_r": True, "header": "{}"})
        self._check(response, "抽奖次数查询")
        data = response.get("data") or {}
        return {"total": int(data.get("totalChance") or 0), "used": int(data.get("usedChance") or 0),
                "remain": int(data.get("remainChance") or 0)}

    def ad_rights(self, sources: list[int]) -> int:
        stage = self.stage_info()
        if not stage:
            return 0
        watched = self._watch_ad(stage["pre"], stage["source"])
        gained = 0
        for source in dict.fromkeys(sources):
            try:
                data = self._gain_ad(watched, source, rights=True)
                message = str(data.get("showContent") or "")
                self.log(f"  广告权益 source={source}：{message}")
                match = re.search(r"次数\s*\+\s*(\d+)", message)
                if match:
                    gained += int(match[1])
            except NeteaseError as exc:
                self.log(f"  广告权益 source={source}：{exc}")
            time.sleep(0.7)
        return gained

    def lottery_task(self, key: str, config: dict) -> tuple[bool, str]:
        activity = PLAY_ACTIVITIES[key]
        chance = self.lottery_chance(activity["playId"])
        target = max(0, (chance["total"] or activity["quota"]) - chance["used"])
        if target == 0:
            return True, "今日抽奖配额已完成"
        done, total = 0, 0
        for _ in range(target + 3):
            chance = self.lottery_chance(activity["playId"])
            if chance["remain"] <= 0:
                if not config.get("lottery_ad_enable", True):
                    return True, f"免费次数已用完，完成 {done} 次，奖励 +{total}"
                if not self.ad_rights(activity["sources"]):
                    return False, f"广告未换到抽奖次数，完成 {done} 次，奖励 +{total}"
                chance = self.lottery_chance(activity["playId"])
                if chance["remain"] <= 0:
                    return False, "广告权益返回后服务端次数未增加，已停止"
            for _ in range(min(chance["remain"], target - done)):
                body = {"activityId": activity["playId"], "drawCount": "1", "e_r": True, "header": "{}",
                        "ext": _dump({"AD_COIN_CENTER_SOURCE": {"sourceCode": activity["sourceCode"]}})}
                if config.get("lottery_token"):
                    body["checkToken"] = config["lottery_token"]
                response = self.request("/api/middle/play/do/lottery", body)
                self._check(response, activity["name"])
                data = response.get("data") or {}
                if not isinstance(data.get("drawPrizeInfoList"), list):
                    return False, "抽奖返回缺少奖品结果，已停止"
                won = sum(int(prize.get("winCount") or 0) for prize in data["drawPrizeInfoList"])
                done += 1
                total += won
                self.log(f"  {activity['name']}第 {done} 次：奖励 +{won}")
                chance = self.lottery_chance(activity["playId"])
                time.sleep(2)
                if chance["remain"] <= 0:
                    break
            if done >= target:
                break
        if done:
            progress = self.request("/api/middle/vip/mission/user/progress/tms-list", {
                "activityPlatformId": activity["platformId"], "bizCode": "music.advertisement",
                "currentStageFinishedToNextStage": "true", "hasRewardDetailInfo": "false",
                "needSubActionCode": "true", "missionIdList": activity["missionId"], "e_r": True, "header": "{}"})
            rows = progress.get("data") or []
            if isinstance(rows, list) and rows:
                self.log(f"  阶梯进度：{rows[0].get('progressRate', 0)}/{rows[0].get('totalCompleteNum', 0)}（奖励由 App 发放）")
        return done >= target, f"完成 {done}/{target} 次，奖励 +{total}"

    def external_task(self) -> tuple[bool, str]:
        response = self.request_xeapi("/api/ad/listening/new/yunbei/external/ad/info")
        self._check(response, "打开应用任务查询")
        data = response.get("data") or {}
        if not data.get("adList"):
            return True, "服务端未下发打开应用任务"
        info = data.get("taskInfo") or {}
        return False, (f"今日 {info.get('adWatchCount', 0)}/{info.get('adLimit', 20)}，"
                       "入口已恢复；原脚本尚无已验证的执行参数，请在 App 内完成")

    def red_packet_task(self) -> tuple[bool, str]:
        response = self.request_xeapi("/api/ad/listening/coin/center/red/packet/info")
        self._check(response, "红包雨查询")
        data = response.get("data") or {}
        remain = int(data.get("remainingChance") or 0)
        if not data.get("hasChance") or remain <= 0:
            return True, "本时段没有红包雨机会"
        done = 0
        for _ in range(min(remain, 6)):
            play = self.request_xeapi("/api/ad/listening/coin/center/red/packet/play", {
                "activityId": str(data.get("currentActivity") or 1), "e_r": True, "header": "{}", "userId": "-1"})
            self._check(play, "红包雨 play")
            if not isinstance(play.get("data"), str) or not play["data"]:
                return False, "红包雨未返回领取凭据，已停止"
            time.sleep(8)
            gain = self.request_xeapi("/api/ad/right/direct/gain/form", {
                "bizParams": _dump({"rank": "4"}), "e_r": True, "header": "{}", "reqUid": play["data"],
                "rightType": "6", "source": "93", "userId": "-1"})
            self._check(gain, "红包雨领奖")
            reward = gain.get("data")
            if not isinstance(reward, dict) or not reward:
                return False, "红包雨领奖返回缺少成功结果，已停止"
            if reward.get("gainFlag") is False:
                return False, "红包雨奖励未到账：" + str(reward.get("showContent") or "gainFlag=false")
            confirmed = reward.get("gainFlag") is True or (
                "gainFlag" not in reward and re.fullmatch(
                    r"云贝\s*[+＋]\s*[1-9]\d*", str(reward.get("showContent") or "").strip()))
            if not confirmed:
                return False, "红包雨领奖未返回到账确认，已停止：" + str(reward.get("showContent") or "未知结果")
            done += 1
            self.log(f"  红包雨第 {done} 次：{reward.get('showContent') or '已领取'}")
            time.sleep(1.2)
        return True, f"成功领取 {done} 次红包雨奖励"


def parse_accounts(raw: str) -> list[tuple[str, str]]:
    out = []
    for index, line in enumerate(str(raw or "").splitlines(), 1):
        text = line.strip()
        if not text:
            continue
        if "#" in text:
            name, cookie = text.split("#", 1)
            name, cookie = name.strip(), cookie.strip()
        else:
            name, cookie = f"账号{index}", text
        if cookie and "MUSIC_U" in cookie:
            out.append((name or f"账号{index}", cookie))
    return out


def _run_account(name: str, cookie: str, config: dict, log) -> dict:
    gap = max(0.0, float(config.get("gap_seconds", 3) or 3))
    client = Client(cookie, log=log, gap=gap)
    result = {"name": name, "ok": True, "messages": []}
    try:
        amount = client.coin_amount()
        log(f"[{name}] 当前云贝余额：{amount}")
        result["before"] = amount
    except Exception as exc:  # noqa: BLE001
        log(f"[{name}] 云贝余额查询失败（Cookie 可能已失效）：{exc}")
        return {"name": name, "ok": False, "error": str(exc)}

    def step(key: str, label: str, fn, default: bool = True):
        if not config.get(key, default):
            return
        try:
            ok, msg = fn()
            log(f"[{name}] {label}：{msg}")
            result["messages"].append(f"{label}：{msg}")
            if not ok:
                result["ok"] = False
        except Exception as exc:  # noqa: BLE001
            result["ok"] = False
            log(f"[{name}] {label}异常：{exc}")
            result["messages"].append(f"{label}异常：{exc}")
        time.sleep(gap)

    step("sign_enable", "每日签到", client.sign)
    step("reserve_enable", "预约领云贝", client.reserve)
    if config.get("song_enable", True):
        try:
            done, msg = client.song_task()
            log(f"[{name}] {SONG_TASK_NAME}：{msg}")
            result["messages"].append(f"{SONG_TASK_NAME}：{msg}")
            result["song_done"] = done
            if done == 0 and "失败" in msg:
                result["ok"] = False
        except Exception as exc:  # noqa: BLE001
            result["ok"] = False
            log(f"[{name}] {SONG_TASK_NAME}异常：{exc}")
            result["messages"].append(f"{SONG_TASK_NAME}异常：{exc}")
        time.sleep(gap)
    step("video_enable", "看视频赚云贝（L1 / L2）", lambda: client.video_task(config))
    step("chest_enable", "定时宝箱", lambda: client.chest_task(config))
    for activity_key in PLAY_ACTIVITIES:
        step(f"{activity_key}_enable", PLAY_ACTIVITIES[activity_key]["name"],
             lambda key=activity_key: client.lottery_task(key, config))
    step("red_packet_enable", "红包雨", client.red_packet_task, default=False)
    step("external_enable", "打开应用领云贝", client.external_task, default=False)
    step("claim_enable", "领取已完成任务", client.claim_tasks)
    try:
        after = client.coin_amount()
        result["after"] = after
        log(f"[{name}] 云贝余额：{amount} → {after}")
    except Exception:  # noqa: BLE001
        pass
    return result


def run(config: dict, log) -> dict:
    accounts = parse_accounts(config.get("cookies", ""))
    if not accounts:
        return {"ok": False, "summary": "未配置 Cookie", "error": "请填写网易云 Cookie（需包含 MUSIC_U，每行一个账号）", "accounts": []}
    log(f"共 {len(accounts)} 个账号，按配置执行签到、云贝及广告奖励任务")
    results = []
    for name, cookie in accounts:
        try:
            results.append(_run_account(name, cookie, config, log))
        except Exception as exc:  # noqa: BLE001
            log(f"[{name}] 执行异常：{exc}")
            results.append({"name": name, "ok": False, "error": str(exc)})
    ok_count = sum(1 for r in results if r.get("ok"))
    return {"ok": ok_count > 0, "summary": f"{ok_count}/{len(results)} 个账号完成", "accounts": results}


def status(config: dict, log) -> dict:
    accounts = parse_accounts(config.get("cookies", ""))
    if not accounts:
        raise ValueError("未配置 Cookie")
    rows = []
    for name, cookie in accounts:
        try:
            client = Client(cookie, log=log)
            amount = client.coin_amount()
            st = client.song_status()
            rows.append({"name": name, "ok": True, "balance": amount, "song_times": st["times"],
                         "song_max": SONG_TASK_MAX, "song_amount": st["amount"], "song_single": st["single"]})
            log(f"[{name}] 云贝 {amount}；{SONG_TASK_NAME} {st['times']}/{SONG_TASK_MAX} 次，累计 {st['amount']}")
        except Exception as exc:  # noqa: BLE001
            rows.append({"name": name, "ok": False, "error": str(exc)})
            log(f"[{name}] 查询失败：{exc}")
    return {"accounts": rows}
