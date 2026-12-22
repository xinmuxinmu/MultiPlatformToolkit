"""网易云音乐 · 云贝任务（已去除广告类任务）—— 福利签到适配版。

移植自《网易云.js》（含《网易云.云贝任务.py》同名协议的签到 / 预约 / 探索小众歌曲接口）：
- eapi 通道：AES-128-ECB(EAPI_KEY) 加密 params，接口如 distribution/list、distribution/create。
- xeapi 通道：C/S/R 三段（AES-ECB + X25519 + AES-128-GCM），公钥从 /api/bsr/sk/get 现拉。
保留的任务：每日签到、预约领云贝、探索小众歌曲（10 次 × 150 云贝）、领取已完成任务、云贝余额。
广告相关部分已全部去掉：看视频赚云贝（L1 source=58 / L2 source=520）、宝箱、
刮刮乐 / 翻卡 / 扭蛋的「看广告换次数」（ad rights）、打开应用领云贝（外部广告）、红包雨。
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import json
import os
import time
from urllib.parse import urlencode

import requests
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NAME = "网易云云贝"
GROUP = "音乐"
DESCRIPTION = "网易云音乐云贝中心：每日签到、预约领云贝、探索小众歌曲、领取已完成任务（不含任何看广告任务）。"
ADS_REMOVED = [
    "L1 看视频赚云贝（source=58）与 L2 追加（source=520）",
    "定时宝箱（需看视频开启）",
    "刮刮乐 / 翻卡 / 扭蛋 抽奖及「看广告换次数」（ad rights / 广告权益）",
    "打开应用领云贝（外部广告任务）",
    "红包雨（ad/right/direct/gain/form 广告权益领奖）",
]
NOTES = [
    "Cookie 从网易云音乐网页/客户端抓取，至少包含 MUSIC_U；每行一个账号，可写成 备注#Cookie。",
    "云贝到账有延迟：探索小众歌曲的云贝不是即时入账，以平台为准。",
]

FIELDS = [
    {"key": "cookies", "label": "Cookie（每行一个账号，可写 备注#Cookie）", "type": "textarea", "secret": True,
     "default": "", "placeholder": "MUSIC_U=...; __csrf=...; NMCID=...", "help": "留空保存表示保持已保存的内容不变。"},
    {"key": "sign_enable", "label": "每日签到", "type": "bool", "default": True},
    {"key": "reserve_enable", "label": "预约领云贝", "type": "bool", "default": True},
    {"key": "song_enable", "label": "探索小众歌曲", "type": "bool", "default": True},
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

    def claim_tasks(self) -> tuple[int, str]:
        a = self.request_xeapi("/api/new/yunbei/task/list/all", {"e_r": True, "header": "{}"})
        raw = a.get("data") or {}
        task_list = ((raw.get("data") or {}).get("taskList") if isinstance(raw.get("data"), dict) else None) \
            or raw.get("taskList") or []
        claimable = [x for x in task_list if isinstance(x, dict) and int(x.get("status") or 0) == 100
                     and int(x.get("userTaskId") or 0) > 0]
        if not claimable:
            return 0, "没有已完成待领取的任务"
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
        return got, f"已领取 {got}/{len(claimable)} 个任务奖励"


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

    def step(key: str, label: str, fn):
        if not config.get(key, True):
            return
        try:
            ok, msg = fn()
            log(f"[{name}] {label}：{msg}")
            result["messages"].append(f"{label}：{msg}")
            if not ok:
                result["ok"] = False
        except Exception as exc:  # noqa: BLE001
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
            log(f"[{name}] {SONG_TASK_NAME}异常：{exc}")
            result["messages"].append(f"{SONG_TASK_NAME}异常：{exc}")
        time.sleep(gap)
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
    log(f"共 {len(accounts)} 个账号（已去除看视频 / 抽奖 / 红包雨等广告类任务）")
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