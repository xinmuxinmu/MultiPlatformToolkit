"""福利签到 · 快捷登录。

三类渠道，共用同一套「登录结果直接写回当前平台配置」的思路：

1. App 扫码登录（二维码由酷狗登录接口下发）：
   - kugou_youth（酷狗概念版，appid 3116）
   - kugou_elder（酷狗免费版，appid 3166）
   - kugou_withdraw（酷狗概念版提现，appid 3114 / clientver 12510，扫码后校验提现登录态并写入账号）
   扫码确认后拿到 token + userid，按各平台账号格式追加到「账号」配置里；
   mid / dfid 用与 kugou_youth 相同的算法从 token 推导，保证同账号不同平台
   写入的设备标识一致。不经过 kugou 模块的配置，不写账号中心，互不影响。

2. 浏览器快捷登录（复用 app.quick_login，独立 profile 与独立调试端口）：
   - netease_yunbei（网易云音乐）：在弹出的专用浏览器窗口里扫码，自动读取
     Cookie、调账号接口校验后写入「Cookie」配置。
   - bing_rewards（必应积分）：在弹出的专用窗口里完成 Microsoft 账号登录，
     自动读取包含 HttpOnly 在内的完整 Cookie，校验 Rewards 登录态后写入配置。
   - kkidc（白嫖服务器）：在弹出的专用窗口里登录 my.kkidc.com，自动读取 Cookie、
     调积分记录接口校验登录态后写入「Cookie 配置」。

3. 表单快捷登录（弹窗填写凭据 → 实际调平台登录接口校验 → 写入配置）：
   - gpt456（GPT 中转站）：用户名 + 密码，调 /api/user/login 校验。
   - rainyun（雨云）：备注 + 用户名 + 密码，调 /user/login 校验。
   - cmcc（中国移动）：手机号 + app_token + 省市代码，实际换一次活动会话校验。
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.parse
import urllib.request
import uuid

from .kugou_youth import derive_dfid, derive_mid

SALT = "NVPh5oo715z5DIWAeQlhMDsWXXQV4hwt"
LOGIN_HOST = "https://login-user.kugou.com"
SRCAPPID = 2919
UA = "Android15-1070-11083-46-0-DiscoveryDRADProtocol-wifi"
KG_HEADERS = {"kg-rc": "1", "kg-thash": "5d816a0", "kg-rec": "1",
              "kg-rf": "B9EDA08A64250DEFFBCADDEE00F8F25F"}
TIMEOUT = 20

QR_PLATFORMS = {
    "kugou_youth": {
        "app_name": "酷狗概念版",
        "appid": 3116,
        "clientver": 11440,
        "button": "扫码登录（酷狗概念版）",
        "title": "酷狗概念版扫码登录",
        "hint": "支持快捷扫码：打开二维码后用酷狗概念版 App 扫码确认，登录态会自动追加到账号配置。",
        "tip": "用酷狗概念版 App 扫码，并在手机上确认登录。",
    },
    "kugou_elder": {
        "app_name": "酷狗免费版",
        "appid": 3166,
        "clientver": 24360,
        "button": "扫码登录（酷狗免费版）",
        "title": "酷狗免费版扫码登录",
        "hint": "支持快捷扫码：打开二维码后用酷狗免费版 App 扫码确认，登录态会自动追加到账号配置。",
        "tip": "用酷狗免费版 App 扫码，并在手机上确认登录。",
    },
    "kugou_withdraw": {
        "app_name": "酷狗概念版",
        "appid": 3114,
        "clientver": 12510,
        "button": "扫码登录（酷狗概念版提现）",
        "title": "酷狗概念版提现扫码登录",
        "hint": "酷狗 App 扫码保存登录态；已有账号可点「微信扫码补全授权」，用提现微信扫码后自动保存 openid，无需重填 token。",
        "tip": "用酷狗概念版 App 扫码并确认。若未读取到微信 openid，保存后点「微信扫码补全授权」，再用提现所用的微信扫码确认。",
    },
}

BROWSER_PLATFORMS = {
    "netease_yunbei": {
        "name": "网易云音乐",
        "login_url": "https://music.163.com/#/login",
        "button": "快捷登录（网易云音乐）",
        "title": "网易云音乐快捷登录",
        "hint": "支持快捷登录：点「快捷登录」弹出专用登录窗口，登录成功后会自动读取并写入 Cookie。",
        "tip": "点「打开登录窗口」，在弹出的网易云登录页登录（页面默认是手机号登录；登录框右下角有个二维码角标，点一下就能切换成扫码登录）。登录成功后会自动读取并保存，不用手动点按钮；也可以点「我已登录，读取并保存」。",
        "login_key": "welfare_netease",
        "port": 9360,
        "cookie_domains": ("music.163.com", ".music.163.com"),
        "need": ("MUSIC_U",),
    },
    "bing_rewards": {
        "name": "必应积分",
        "login_url": "https://rewards.bing.com/earn",
        "button": "快捷登录（必应）",
        "title": "必应快捷登录",
        "hint": "支持快捷登录：点「快捷登录」弹出专用登录窗口，用 Microsoft 账号登录后会自动读取并保存完整 Cookie。",
        "tip": "点「打开登录窗口」，在弹出的必应页面点「登录」并完成 Microsoft 账号登录（可用账号密码或手机验证）。登录成功后会自动读取并保存，不用手动点按钮；也可以点「我已登录，读取并保存」。",
        "login_key": "welfare_bing",
        "port": 9362,
        "cookie_domains": ("bing.com", ".bing.com", "cn.bing.com", "rewards.bing.com",
                           ".rewards.bing.com", "www.bing.com", ".www.bing.com"),
        "need": (),
    },
    "kkidc": {
        "name": "白嫖服务器",
        "login_url": "https://my.kkidc.com/passport/login.html",
        "button": "快捷登录（白嫖服务器）",
        "title": "白嫖服务器快捷登录",
        "hint": "支持快捷登录：点「快捷登录」弹出专用登录窗口，登录 my.kkidc.com 后会自动读取并写入 Cookie。",
        "tip": "点「打开登录窗口」，在弹出的快快云安全登录页用微信扫码、手机验证码或账号密码登录；登录成功后会自动读取 Cookie、调积分记录接口校验并保存，不用手动点按钮；也可以点「我已登录，读取并保存」。",
        "login_key": "welfare_kkidc",
        "port": 9364,
        "cookie_domains": ("my.kkidc.com", ".my.kkidc.com", "kkidc.com", ".kkidc.com"),
        "need": (),
    },
}

FORM_PLATFORMS = {
    "gpt456": {
        "button": "快捷登录（GPT 中转站）",
        "title": "GPT 中转站快捷登录",
        "hint": "支持快捷登录：填写站点用户名和密码，验证通过后自动写入账号配置。",
        "tip": "填写 gpt.api456.me 的登录用户名和密码，点「登录并保存」；登录成功后自动追加到账号配置（同一用户名会原地更新）。",
        "submit_label": "登录并保存",
        "fields": [
            {"key": "username", "label": "用户名", "placeholder": "站点登录用户名"},
            {"key": "password", "label": "密码", "placeholder": "站点登录密码", "password": True},
        ],
    },
    "rainyun": {
        "button": "快捷登录（雨云）",
        "title": "雨云快捷登录",
        "hint": "支持快捷登录：填写雨云用户名和密码，验证通过后自动写入账号配置。",
        "tip": "填写雨云账号的用户名（手机号 / 邮箱 / 用户名）和密码，点「登录并保存」；备注可留空（默认用用户名），同一用户名会原地更新。",
        "submit_label": "登录并保存",
        "fields": [
            {"key": "remark", "label": "备注（可选）", "placeholder": "留空用用户名", "optional": True},
            {"key": "username", "label": "用户名", "placeholder": "手机号 / 邮箱 / 用户名"},
            {"key": "password", "label": "密码", "placeholder": "登录密码", "password": True},
        ],
    },
    "cmcc": {
        "button": "快捷登录（中国移动）",
        "title": "中国移动快捷登录",
        "hint": "支持快捷登录：填写中国移动 App 抓包的 app_token 和手机号，校验通过后自动写入配置。",
        "tip": "填写中国移动 App 抓包 appTokenLogin 请求体里的 token 和手机号（已保存过可留空沿用），省份 / 城市代码按抓包照抄（如湖南 731 / 长沙 0731、浙江 571 / 嘉兴 0573）；点「登录并保存」会实际换取一次活动会话校验登录态。",
        "submit_label": "登录并保存",
        "fields": [
            {"key": "phone", "label": "手机号", "placeholder": "11 位手机号（已保存可留空沿用）", "optional": True},
            {"key": "app_token", "label": "app_token", "placeholder": "已保存可留空沿用；首次请粘贴抓包 token", "optional": True},
            {"key": "province_code", "label": "provinceCode（可选）", "placeholder": "如 571 / 731（留空沿用配置）", "optional": True},
            {"key": "city_code", "label": "cityCode（可选）", "placeholder": "如 0573 / 0731（留空沿用配置）", "optional": True},
        ],
    },
}

NETEASE_LOGIN_KEY = "welfare_netease"
NETEASE_PORT = 9360
BING_LOGIN_KEY = "welfare_bing"
BING_PORT = 9362
KKIDC_LOGIN_KEY = "welfare_kkidc"
KKIDC_PORT = 9364

DEFAULT_HINT = "该平台暂不支持快捷登录，请手动填写配置。"

_lock = threading.RLock()


def info(platform: str) -> dict:
    """返回某个平台的快捷登录能力，供页面决定是否显示登录按钮。"""
    if platform == "kugou_withdraw":
        return {"supported": True, "mode": "wechat", "button": "微信扫码登录",
                "title": "酷狗概念版微信扫码登录",
                "hint": "用提现所用的微信扫码并确认，一次保存酷狗账号和微信授权。",
                "tip": "请用已绑定酷狗概念版的提现微信扫码，在微信中确认登录。",
                "app_qr_supported": True}
    if platform == "kuaishou":
        return {"supported": True, "mode": "qr", "button": "扫码登录（快手）",
                "title": "快手扫码登录", "hint": "登录链路尚未接通：账号核验被官方请求校验拒绝（业务码 50），尚不能确认登录成功。",
                "tip": "请用快手 App 扫码并确认；当前账号核验仍被官方请求校验拒绝，完整登录尚未接通。",
                "sms_supported": True, "sms_button": "手机号登录"}
    if platform == "telecom":
        return {"supported": True, "mode": "qr", "button": "官网扫码诊断（中国电信）",
                "title": "中国电信官网扫码诊断",
                "hint": "可用「官方活动短信登录」验证手机号登录链路，真实短信登录尚待验收。AI奇遇扫码登录尚未接通，已观察到官网回调 HTTP 412；也可填写账密或导入已有活动会话。",
                "tip": "此入口用于诊断中国电信官网扫码，尚不能作为已可用的 AI奇遇登录方式；官网确认后还需活动授权，活动会话核验通过后才保存。",
                "sms_supported": True, "sms_button": "官方活动短信登录"}
    if platform in QR_PLATFORMS:
        meta = QR_PLATFORMS[platform]
        return {"supported": True, "mode": "qr", "button": meta["button"],
                "title": meta["title"], "hint": meta["hint"], "tip": meta["tip"]}
    if platform in BROWSER_PLATFORMS:
        meta = BROWSER_PLATFORMS[platform]
        return {"supported": True, "mode": "browser", "button": meta["button"],
                "title": meta["title"], "hint": meta["hint"], "tip": meta["tip"]}
    if platform in FORM_PLATFORMS:
        meta = FORM_PLATFORMS[platform]
        return {"supported": True, "mode": "form", "button": meta["button"],
                "title": meta["title"], "hint": meta["hint"], "tip": meta["tip"],
                "fields": [dict(field) for field in meta["fields"]],
                "submit_label": meta.get("submit_label") or "登录并保存"}
    return {"supported": False, "mode": "", "button": "", "title": "", "hint": DEFAULT_HINT, "tip": ""}


def _fail(message: str):
    from . import core
    raise core.WelfareError(message)


def _qr_meta(platform: str) -> dict:
    meta = QR_PLATFORMS.get(platform)
    if meta is None:
        _fail("该平台不支持扫码登录")
    return meta


# ---------------------------------------------------------------- 酷狗 App 扫码


def _sign_web(params: dict) -> str:
    pairs = "".join(f"{key}={params[key]}" for key in sorted(params))
    return hashlib.md5(f"{SALT}{pairs}{SALT}".encode()).hexdigest()


def _mid() -> str:
    """本机固定的设备 mid（取码与轮询必须用同一个）。"""
    from . import core
    path = core.HOME / "login.json"
    with _lock:
        saved = core._read_json(path)
        mid = str(saved.get("mid") or "").strip()
        if not mid:
            mid = str(int(hashlib.md5(uuid.uuid4().bytes).hexdigest(), 16))
            saved["mid"] = mid
            core._write_json(path, saved)
        return mid


def _login_get(path: str, extra: dict, appid: int, clientver: int) -> dict:
    mid = _mid()
    now = int(time.time())
    params = {"dfid": "-", "mid": mid, "uuid": "-", "appid": appid,
              "clientver": clientver, "clienttime": now}
    params.update(extra)
    params["signature"] = _sign_web(params)
    url = f"{LOGIN_HOST}{path}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(url, headers={
        "User-Agent": UA, "dfid": "-", "mid": mid, "clienttime": str(now),
        "Cookie": f"kg_mid={mid}", **KG_HEADERS})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        raw = response.read()
    try:
        data = json.loads(raw.decode("utf-8", "ignore"))
    except ValueError:
        _fail("登录接口返回的内容无法解析，稍后再试")
    if not isinstance(data, dict):
        _fail("登录接口返回的内容格式不对，稍后再试")
    return data


def qr_start(platform: str) -> dict:
    """向对应官方登录接口获取二维码。"""
    if platform in {"telecom", "kuaishou"}:
        from importlib import import_module
        module = import_module(".telecom_qr" if platform == "telecom" else ".kuaishou_login", __package__)
        return module.create()
    meta = _qr_meta(platform)
    appid, clientver = meta["appid"], meta["clientver"]
    data = _login_get("/v2/qrcode", {
        "appid": 1001, "type": 1, "plat": 4,   # 取码固定用 1001，登录校验才用目标 appid
        "qrcode_txt": f"https://h5.kugou.com/apps/loginQRCode/html/index.html?appid={appid}&",
        "srcappid": SRCAPPID}, appid, clientver)
    body = data.get("data") or {}
    key = str(body.get("qrcode") or "")
    img = str(body.get("qrcode_img") or "")
    if not key or not img:
        _fail(f"没拿到二维码（error_code={data.get('error_code')}），稍后重试")
    return {"key": key, "img": img, "msg": meta["tip"]}


def qr_poll(platform: str, key: str) -> dict:
    """查询扫码状态；确认登录（status=4）后把账号写入当前平台配置。"""
    if platform in {"telecom", "kuaishou"}:
        from importlib import import_module
        module = import_module(".telecom_qr" if platform == "telecom" else ".kuaishou_login", __package__)
        return module.poll(key)
    meta = _qr_meta(platform)
    if not str(key or "").strip():
        _fail("缺少二维码 key，请重新获取二维码")
    appid, clientver = meta["appid"], meta["clientver"]
    data = _login_get("/v2/get_userinfo_qrcode", {
        "plat": 4, "appid": appid, "clientver": clientver, "srcappid": SRCAPPID,
        "qrcode": str(key).strip(), "dev": "-"}, appid, clientver)
    body = data.get("data") or {}
    try:
        state = int(body.get("status"))
    except (TypeError, ValueError):
        state = -1
    if state == 4:
        token = str(body.get("token") or "").strip()
        userid = str(body.get("userid") or "").strip()
        if not token or not userid:
            return {"stage": "error", "msg": "扫码已确认，但接口没返回 token / userid，请点「换一张」重新扫码"}
        if platform == "kugou_withdraw":
            return _finish_kugou_withdraw_login(token, userid, body)
        remark = _save_kugou_account(platform, token, userid)
        return {"stage": "success", "userid": userid, "name": remark,
                "msg": f"登录成功，已把账号「{remark}」写入配置"}
    if state == 2:
        return {"stage": "confirm", "msg": "已扫码，请在手机上点一下确认登录"}
    if state == 1:
        return {"stage": "waiting", "msg": f"请用{meta['app_name']} App 扫码"}
    if state == 0:
        return {"stage": "expired", "msg": "二维码过期了，点「换一张」刷新"}
    return {"stage": "error",
            "msg": f"扫码状态查询失败（error_code={data.get('error_code')}），点「换一张」重试"}


def qr_cancel(platform: str, key: str) -> dict:
    if platform in {"telecom", "kuaishou"}:
        from importlib import import_module
        module = import_module(".telecom_qr" if platform == "telecom" else ".kuaishou_login", __package__)
        return module.cancel(key)
    _qr_meta(platform)
    return {"stage": "cancelled", "msg": "已停止查询本次二维码"}


def sms_send(platform: str, phone: str, *, agreed=False) -> dict:
    if platform == "telecom":
        from . import telecom_sms
        return telecom_sms.send(phone, agreed=agreed)
    if platform != "kuaishou":
        _fail("该平台尚不支持短信登录")
    from . import kuaishou_sms
    return kuaishou_sms.send(phone)


def sms_confirm(platform: str, key: str, code: str) -> dict:
    if platform == "telecom":
        from . import telecom_sms
        return telecom_sms.confirm(key, code)
    if platform != "kuaishou":
        _fail("该平台尚不支持短信登录")
    from . import kuaishou_sms
    return kuaishou_sms.confirm(key, code)


def sms_cancel(platform: str, key: str) -> dict:
    if platform == "telecom":
        from . import telecom_sms
        return telecom_sms.cancel(key)
    if platform != "kuaishou":
        _fail("该平台尚不支持短信登录")
    from . import kuaishou_sms
    return kuaishou_sms.cancel(key)


def _save_kugou_account(platform: str, token: str, userid: str) -> str:
    """把扫码得到的 token 写成一行账号配置；同一 userid 已存在则原地更新并保留备注。"""
    from . import core
    mid, dfid = derive_mid(token), derive_dfid(token)
    with _lock:
        raw = str(core.load_config(platform).get("accounts") or "")
        remark = f"酷狗账号{userid}"
        lines, replaced = [], False
        for line in raw.splitlines():
            text = line.strip()
            parts = [part.strip() for part in line.split("#")] if text and not text.startswith("#") else []
            if len(parts) >= 3 and parts[1] and parts[2] == userid:
                remark = parts[0] or remark
                lines.append(f"{remark}#{token}#{userid}#{mid}#{dfid}#")
                replaced = True
            elif text or lines:
                lines.append(line)
        if not replaced:
            lines.append(f"{remark}#{token}#{userid}#{mid}#{dfid}#")
        core.save_config(platform, {"accounts": "\n".join(lines).strip("\n")})
    return remark


def _nickname_from_profile(profile) -> str:
    if not isinstance(profile, dict):
        return ""
    candidates = []
    containers = [profile, profile.get("base"), profile.get("account"), profile.get("userinfo"),
                  profile.get("user_info"), profile.get("user"), profile.get("third_info")]
    data = profile.get("data")
    if isinstance(data, dict) and str(profile.get("status")) == "1":
        containers.append(data.get("third_info"))
    for container in containers:
        if isinstance(container, dict):
            candidates.extend([container.get("nickname"), container.get("nick_name"), container.get("name")])
    for value in candidates:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _openid_from_profile(profile) -> str:
    """读取实际返回的微信授权，兼容原生授权换取结果的 third_info 结构。

    不搜索任意嵌套字段：合作方或 QQ 的 openid 不能当作提现微信身份。
    """
    def usable(container):
        if not isinstance(container, dict):
            return False
        if container.get("partner") is not None and str(container["partner"]) != "2":
            return False
        # 扫码成功为 status=4，微信授权成功为 status=1。
        return container.get("status") is None or str(container["status"]) in ("1", "4")

    if not usable(profile):
        return ""
    containers = [profile, profile.get("account"), profile.get("userinfo"),
                  profile.get("user_info"), profile.get("user"),
                  profile.get("wechat"), profile.get("wechat_auth")]
    # get_wechat_auth 成功返回 data.third_info，而非普通登录资料中的 openid。
    data = profile.get("data")
    if usable(data) and str(profile.get("status")) == "1":
        containers.append(data.get("third_info"))
    containers.extend(container.get("third_info") for container in tuple(containers)
                      if usable(container))
    for container in containers:
        if usable(container):
            value = container.get("openid")
            if isinstance(value, str):
                value = value.strip()
                if (value and value.lower() not in ("0", "-", "null", "none", "undefined")
                        and not any(ch in value for ch in "#\r\n")):
                    return value
    return ""


def _save_kugou_withdraw_account(token: str, userid: str, nickname: str = "",
                               openid: str = "") -> tuple[str, str]:
    """把扫码得到的 token / userid 写成一行 `备注#token#userid#openid#nickname`。

    同一 userid 已存在时原地更新；接口未返回授权时保留已有 openid。
    返回 (备注, openid)。
    """
    from . import core, kugou_withdraw
    with _lock:
        config = core.load_config("kugou_withdraw")
        raw = str(config.get("accounts") or "")
        remark = nickname or f"酷狗账号{userid}"
        auth = kugou_withdraw.parse_wechat_auth(config.get("wechat_auth", "")).get(userid) or {}
        openid = auth.get("openid") or openid
        nickname_out = nickname
        lines, replaced = [], False
        for line in raw.splitlines():
            text = line.strip()
            parts = [p.strip() for p in line.split("#")] if text and not text.startswith("#") else []
            rest = parts[2:] if len(parts) >= 3 else []
            if len(parts) >= 3 and parts[2] == userid:
                old_remark = parts[0] or remark
                is_old_format = len(rest) >= 2 and bool(kugou_withdraw.RE_MID.match(rest[1] or ""))
                old_openid = (rest[4] if len(rest) > 4 else "") if is_old_format else (
                    rest[1] if len(rest) > 1 else "")
                old_nickname = (rest[5] if len(rest) > 5 else "") if is_old_format else (
                    rest[2] if len(rest) > 2 else "")
                remark = old_remark
                openid = openid or old_openid
                nickname_out = nickname or old_nickname
                if not replaced:
                    lines.append(f"{remark}#{token}#{userid}#{openid}#{nickname_out}")
                    replaced = True
                continue
            if text or lines:
                lines.append(line)
        if not replaced:
            lines.append(f"{remark}#{token}#{userid}#{openid}#{nickname_out}")
        core.save_config("kugou_withdraw", {"accounts": "\n".join(lines).strip("\n")})
    return remark, openid


def _finish_kugou_withdraw_login(token: str, userid: str, qr_profile=None) -> dict:
    from . import kugou_withdraw
    ok, error, profile = kugou_withdraw.probe_token(token, userid)
    if not ok:
        return {"stage": "error",
                "msg": f"扫码已确认，但提现登录态校验没通过：{error or '未知原因'}，请点「换一张」重试"}
    nickname = _nickname_from_profile(profile) or _nickname_from_profile(qr_profile)
    openid = _openid_from_profile(qr_profile) or _openid_from_profile(profile)
    remark, openid = _save_kugou_withdraw_account(token, userid, nickname, openid)
    if openid:
        msg = f"登录成功，已把账号「{remark}」写入配置"
    else:
        msg = (f"登录成功，已把账号「{remark}」的 token / userid 写入配置；提现还需要 openid。"
               + kugou_withdraw.missing_wechat_auth_message(userid))
    return {"stage": "success", "userid": userid, "name": remark,
            "has_openid": bool(openid), "msg": msg}


# ---------------------------------------------------------------- 网易云 浏览器快捷登录


def _verify_netease(cookie: str) -> tuple[bool, str]:
    """网易云账号接口：未登录时返回的 account 为空。"""
    try:
        request = urllib.request.Request(
            "https://music.163.com/api/nuser/account/get",
            headers={"Cookie": cookie, "User-Agent": "Mozilla/5.0",
                     "Referer": "https://music.163.com/"})
        with urllib.request.urlopen(request, timeout=12) as response:
            data = json.loads(response.read().decode("utf-8", "ignore"))
    except Exception:  # noqa: BLE001
        return False, ""
    if not isinstance(data, dict):
        return False, ""
    account = data.get("account") or {}
    profile = data.get("profile") or {}
    if account.get("id"):
        name = profile.get("nickname") or account.get("userName") or str(account["id"])
        return True, str(name)
    return False, ""


def _music_u(cookie: str) -> str:
    for part in str(cookie or "").split(";"):
        key, _, value = part.strip().partition("=")
        if key.strip() == "MUSIC_U":
            return value.strip()
    return ""


def _save_netease_cookie(cookie: str, who: str) -> bool:
    """把浏览器里读到的 Cookie 写成一行 `备注#Cookie`；同一 MUSIC_U 已存在则原地更新。"""
    from . import core
    music_u = _music_u(cookie)
    if not music_u:
        _fail("读到的 Cookie 里没有 MUSIC_U，还没有登录成功")
    remark = str(who or "").strip().replace("#", "＃") or f"网易云账号{music_u[:6]}"
    line = f"{remark}#{cookie}"
    with _lock:
        raw = str(core.load_config("netease_yunbei").get("cookies") or "")
        lines, replaced = [], False
        for old in raw.splitlines():
            text = old.strip()
            if text and _music_u(text.split("#", 1)[-1]) == music_u:
                lines.append(line)
                replaced = True
            elif text:
                lines.append(old)
        if not replaced:
            lines.append(line)
        core.save_config("netease_yunbei", {"cookies": "\n".join(lines).strip("\n")})
    return True


def _cookie_value(cookie: str, name: str) -> str:
    for part in str(cookie or "").split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key.strip() == name:
            return value.strip()
    return ""


def _has_cookie(cookie: str, name: str) -> bool:
    return bool(_cookie_value(cookie, name))


def _verify_bing(cookie: str) -> tuple[bool, str]:
    """调必应 Rewards 面板确认登录态（未登录时 isRewardsUser 为 false）。"""
    from . import bing_rewards
    return bing_rewards.verify_cookie(cookie)


def _save_bing_cookie(cookie: str, who: str) -> bool:
    """把浏览器里读到的完整 Cookie 写成一行 `备注#Cookie`。

    新版必应登录态里关键字段是 HttpOnly，旧的手动粘贴常常缺字段；
    保存时替换同名账号，并清掉缺 _U 的残缺行，避免无效账号继续留在配置里。
    """
    from . import core
    cookie = str(cookie or "").strip()
    if not cookie:
        _fail("读到的 Cookie 为空，还没有登录成功")
    remark = str(who or "").strip().replace("#", "＃") or "必应账号"
    line = f"{remark}#{cookie}"
    login_marks = ("_U", "rn_S", "rn_SID")
    new_has_u = _has_cookie(cookie, "_U")
    new_has_auth = any(_has_cookie(cookie, name) for name in login_marks)
    new_token = _cookie_value(cookie, "_U") or _cookie_value(cookie, "rn_S")
    with _lock:
        raw = str(core.load_config("bing_rewards").get("cookies") or "")
        lines, replaced = [], False
        for old in raw.splitlines():
            text = old.strip()
            if not text:
                continue
            if "#" in text:
                old_name, old_cookie = text.split("#", 1)
            else:
                old_name, old_cookie = "", text
            old_token = _cookie_value(old_cookie, "_U") or _cookie_value(old_cookie, "rn_S")
            same = old_name.strip() == remark or (new_token and old_token == new_token)
            # 新版完整登录必须带 _U（搜索身份）；只带 rn_S 的残缺旧行拿到新 Cookie 后直接清掉
            stale = ((new_has_u and not _has_cookie(old_cookie, "_U"))
                     or (new_has_auth and not any(_has_cookie(old_cookie, name) for name in login_marks)))
            if same or stale:
                if not replaced:
                    lines.append(line)
                    replaced = True
                continue
            lines.append(old)
        if not replaced:
            lines.append(line)
        core.save_config("bing_rewards", {"cookies": "\n".join(lines).strip("\n")})
    return True


def _verify_kkidc(cookie: str) -> tuple[bool, str]:
    """白嫖服务器：调积分记录接口确认登录态（接口未登录也返回 code=0，需看 msg / data）。"""
    from . import kkidc
    return kkidc.verify_cookie(cookie)


def _kkidc_cookie_key(cookie: str) -> str:
    return _cookie_value(cookie, "token") or _cookie_value(cookie, "PHPSESSID")


def _save_kkidc_cookie(cookie: str, who: str) -> bool:
    """把浏览器里读到的 Cookie 写成一行 `备注#Cookie`；同一账号凭据已存在则原地更新。"""
    from . import core
    cookie = str(cookie or "").strip()
    if not cookie:
        _fail("读到的 Cookie 为空，还没有登录成功")
    key = _kkidc_cookie_key(cookie)
    if not key:
        _fail("读到的 Cookie 里没有登录凭据（token / PHPSESSID），还没有登录成功")
    remark = str(who or "").strip().replace("#", "＃") or f"白嫖服务器账号{key[:6]}"
    line = f"{remark}#{cookie}"
    with _lock:
        raw = str(core.load_config("kkidc").get("cookies") or "")
        lines, replaced = [], False
        for old in raw.splitlines():
            text = old.strip()
            if not text:
                continue
            old_cookie = text.split("#", 1)[-1]
            if _kkidc_cookie_key(old_cookie) == key:
                if not replaced:
                    lines.append(line)
                    replaced = True
                continue
            lines.append(old)
        if not replaced:
            lines.append(line)
        core.save_config("kkidc", {"cookies": "\n".join(lines).strip("\n")})
    return True


BROWSER_PLATFORMS["netease_yunbei"].update(
    verify=_verify_netease, save=_save_netease_cookie, target="网易云云贝")
BROWSER_PLATFORMS["bing_rewards"].update(
    verify=_verify_bing, save=_save_bing_cookie, target="必应积分")
BROWSER_PLATFORMS["kkidc"].update(
    verify=_verify_kkidc, save=_save_kkidc_cookie, target="白嫖服务器")


def _netease_login(platform: str):
    if platform != "netease_yunbei":
        _fail("该平台不是网易云音乐")
    from app import quick_login
    meta = BROWSER_PLATFORMS[platform]
    spec = quick_login.PLATFORMS.get(NETEASE_LOGIN_KEY)
    if spec is None:
        spec = {
            "name": meta["name"],
            "login_url": meta["login_url"],
            "cookie_domains": ("music.163.com", ".music.163.com"),
            "need": ("MUSIC_U",),
            "port": NETEASE_PORT,
        }
        quick_login.register(NETEASE_LOGIN_KEY, spec)
    # 校验与保存每次调用前绑定，避免被别的模块覆盖
    spec["verify"] = _verify_netease
    spec["save"] = _save_netease_cookie
    return quick_login.get(NETEASE_LOGIN_KEY)


def _bing_login(platform: str):
    if platform != "bing_rewards":
        _fail("该平台不是必应积分")
    from app import quick_login
    meta = BROWSER_PLATFORMS[platform]
    spec = quick_login.PLATFORMS.get(BING_LOGIN_KEY)
    if spec is None:
        spec = {
            "name": meta["name"],
            "login_url": meta["login_url"],
            "cookie_domains": meta["cookie_domains"],
            "need": meta["need"],
            "port": BING_PORT,
            "warmup_url": "https://cn.bing.com/",
        }
        quick_login.register(BING_LOGIN_KEY, spec)
    spec["verify"] = _verify_bing
    spec["save"] = _save_bing_cookie
    return quick_login.get(BING_LOGIN_KEY)


def _kkidc_login(platform: str):
    if platform != "kkidc":
        _fail("该平台不支持浏览器快捷登录")
    from app import quick_login
    meta = BROWSER_PLATFORMS[platform]
    spec = quick_login.PLATFORMS.get(KKIDC_LOGIN_KEY)
    if spec is None:
        spec = {
            "name": meta["name"],
            "login_url": meta["login_url"],
            "cookie_domains": meta["cookie_domains"],
            "need": meta["need"],
            "port": KKIDC_PORT,
        }
        quick_login.register(KKIDC_LOGIN_KEY, spec)
    spec["verify"] = _verify_kkidc
    spec["save"] = _save_kkidc_cookie
    return quick_login.get(KKIDC_LOGIN_KEY)


def _browser_session(platform: str):
    if platform == "netease_yunbei":
        return _netease_login(platform)
    if platform == "bing_rewards":
        return _bing_login(platform)
    if platform == "kkidc":
        return _kkidc_login(platform)
    _fail("该平台不支持浏览器快捷登录")


def _public_snapshot(state: dict) -> dict:
    out = dict(state or {})
    out.pop("cookie", None)   # Cookie 只写入后端配置，不回传给页面
    return out


def browser_start(platform: str) -> dict:
    session = _browser_session(platform)
    started = session.start()
    state = session.snapshot()
    msg = "" if started else "登录窗口已经开着，直接在弹出的窗口里登录就行"
    return {"stage": str(state.get("stage") or ""), "msg": msg or str(state.get("msg") or "")}


def browser_grab(platform: str) -> dict:
    if platform not in BROWSER_PLATFORMS:
        _fail("该平台不支持浏览器快捷登录")
    session = _browser_session(platform)
    result = _public_snapshot(session.grab())
    if result.get("stage") == "success":
        return result
    msg = str(result.get("msg") or "")
    if msg.startswith("还没登录") or msg.startswith("浏览器还在打开"):
        return result
    # 登录窗口被关掉 / 等超时 / 服务重启过：会话里的 CDP 连接已经断了，
    # 但专用 profile 里可能已经留着登录成功后的 Cookie，直接从 profile 再读一次。
    fallback = _grab_from_profile(platform)
    if fallback is None:
        return result
    if fallback.get("stage") == "success":
        try:
            session._set(stage="success", who=fallback.get("who", ""), msg=fallback.get("msg", ""))
            session._finished.set()
        except Exception:  # noqa: BLE001
            pass
    return fallback


def browser_status(platform: str) -> dict:
    session = _browser_session(platform)
    return _public_snapshot(session.snapshot())


def _cookie_header(cookies: list, domains) -> tuple[str, dict]:
    """从 CDP 返回的 Cookie 列表里只挑本平台域下的，同名只留最后一个。"""
    uniq = {}
    for cookie in cookies or []:
        if str(cookie.get("domain") or "") not in domains:
            continue
        name = str(cookie.get("name") or "").strip()
        if not name:
            continue
        uniq[name] = cookie.get("value") or ""
    return "; ".join(f"{key}={value}" for key, value in uniq.items()), uniq


def _grab_from_profile(platform: str) -> dict | None:
    """不依赖内存里的登录会话，直接从专用登录 profile 读一次 Cookie 并保存。

    登录窗口被关掉 / 等超时 / 服务重启后，会话里的 CDP 连接已经断了；这里用
    quick_login.read_profile_cookies 复用或临时起一个无头浏览器把 Cookie 读出来。
    """
    meta = BROWSER_PLATFORMS.get(platform)
    if meta is None:
        return None
    from app import quick_login
    login_key = meta.get("login_key") or NETEASE_LOGIN_KEY
    port = int(meta.get("port") or NETEASE_PORT)
    try:
        cookies = quick_login.read_profile_cookies(login_key, meta["login_url"], port)
    except Exception as exc:  # noqa: BLE001
        return {"stage": "error", "msg": f"读取登录态失败：{exc}"}
    if cookies is None:
        return None
    domains = meta.get("cookie_domains") or ("music.163.com", ".music.163.com")
    need = meta.get("need") or ()
    cookie, uniq = _cookie_header(cookies, domains)
    if need and not any(name in uniq for name in need):
        return {"stage": "waiting",
                "msg": f"还没读到{meta['name']}登录态：请先在登录窗口里完成登录；如果窗口已经关掉，重新点「打开登录窗口」"}
    verifier = meta.get("verify")
    saver = meta.get("save")
    target = str(meta.get("target") or meta["name"])
    if verifier is None or saver is None:
        return None
    try:
        ok, who = verifier(cookie)
    except Exception:  # noqa: BLE001
        ok, who = False, ""
    if not ok:
        return {"stage": "error",
                "msg": f"读到了{meta['name']} Cookie，但平台还没认这个登录态，请在登录窗口里重新登录"}
    saver(cookie, who)
    text = (f"登录成功（{who}），已经写入{target}的 Cookie 配置" if who
            else f"登录成功，已经写入{target}的 Cookie 配置")
    return {"stage": "success", "who": who, "msg": text}


# ---------------------------------------------------------------- 表单快捷登录


def form_submit(platform: str, values: dict) -> dict:
    """账号密码 / App token 类平台的快捷登录：校验通过后写回对应平台配置。"""
    if platform not in FORM_PLATFORMS:
        _fail("该平台不支持表单快捷登录")
    values = values if isinstance(values, dict) else {}
    if platform == "gpt456":
        return _submit_gpt456(values)
    if platform == "rainyun":
        return _submit_rainyun(values)
    if platform == "cmcc":
        return _submit_cmcc(values)
    _fail("该平台不支持表单快捷登录")


def _submit_gpt456(values: dict) -> dict:
    from . import core, gpt456
    username = str(values.get("username") or "").strip()
    password = str(values.get("password") or "").strip()
    if not username or not password:
        _fail("请填写 GPT 中转站的用户名和密码")
    base_url = (str(core.load_config("gpt456").get("base_url") or "").strip()
                or "https://gpt.api456.me")
    client = gpt456.Client(username, password, base_url)
    ok, message = client.login()
    if not ok:
        return {"stage": "error", "msg": message or "登录失败，请检查用户名和密码"}
    uid = client.user_id
    try:
        client.logout()
    except Exception:  # noqa: BLE001
        pass
    new_line = f"{username}----{password}"
    with _lock:
        raw = str(core.load_config("gpt456").get("accounts") or "")
        stripped = raw.strip()
        if stripped.startswith(("[", "{")):
            accounts = [acc for acc in gpt456.parse_accounts(raw) if acc.get("username") != username]
            accounts.append({"username": username, "password": password, "base_url": base_url, "name": username})
            payload = json.dumps(accounts, ensure_ascii=False)
        else:
            lines, replaced = [], False
            for old in raw.splitlines():
                text = old.strip()
                if not text:
                    continue
                parsed = gpt456.parse_accounts(text)
                if len(parsed) == 1 and parsed[0].get("username") == username:
                    if not replaced:
                        lines.append(new_line)
                        replaced = True
                    continue
                lines.append(old)
            if not replaced:
                lines.append(new_line)
            payload = "\n".join(lines).strip("\n")
        core.save_config("gpt456", {"accounts": payload})
    tail = f"（uid={uid}）" if uid else ""
    return {"stage": "success", "msg": f"登录成功{tail}，已把账号「{username}」写入 GPT 中转站配置"}


def _submit_rainyun(values: dict) -> dict:
    from . import core, rainyun
    remark = str(values.get("remark") or "").strip().replace("#", "＃")
    username = str(values.get("username") or "").strip()
    password = str(values.get("password") or "").strip()
    if not username or not password:
        _fail("请填写雨云的用户名和密码")
    logs: list[str] = []
    signer = rainyun.Signer(username, password, logs.append)
    try:
        ok = signer.login()
    except Exception as exc:  # noqa: BLE001
        return {"stage": "error", "msg": f"雨云登录失败：{exc}"}
    if not ok:
        return {"stage": "error", "msg": "雨云登录需要验证码，请先在雨云网页完成验证后再试"}
    points = None
    try:
        points = signer.get_points()
    except Exception:  # noqa: BLE001
        points = None
    new_line = f"{remark or username}#{username}#{password}"
    with _lock:
        raw = str(core.load_config("rainyun").get("accounts") or "")
        lines, replaced = [], False
        for old in raw.splitlines():
            text = old.strip()
            if not text:
                continue
            parsed = rainyun.parse_accounts(text)
            if len(parsed) == 1 and parsed[0][1] == username:
                if not replaced:
                    lines.append(new_line)
                    replaced = True
                continue
            lines.append(old)
        if not replaced:
            lines.append(new_line)
        core.save_config("rainyun", {"accounts": "\n".join(lines).strip("\n")})
    who = remark or username
    extra = f"，当前积分 {points}" if points is not None else ""
    return {"stage": "success", "msg": f"登录成功（{who}）{extra}，已写入雨云账号配置"}


def _submit_cmcc(values: dict) -> dict:
    from . import cmcc, core
    saved = core.load_config("cmcc")
    phone = str(values.get("phone") or "").strip() or str(saved.get("phone") or "").strip()
    app_token = str(values.get("app_token") or "").strip() or str(saved.get("app_token") or "").strip()
    province = str(values.get("province_code") or "").strip() or str(saved.get("province_code") or "").strip()
    city = str(values.get("city_code") or "").strip() or str(saved.get("city_code") or "").strip()
    cfg = {**saved, "phone": phone, "app_token": app_token,
           "province_code": province, "city_code": city}
    err = cmcc.validate(cfg)
    if err:
        _fail(err)
    logs: list[str] = []
    try:
        session, referer = cmcc.exchange_session(cfg, logs.append)
        cmcc.query_markstatus(session, referer)
    except Exception as exc:  # noqa: BLE001
        return {"stage": "error", "msg": f"中国移动登录校验失败：{exc}"}
    core.save_config("cmcc", {"phone": phone, "app_token": app_token,
                              "province_code": province, "city_code": city})
    masked = f"{phone[:3]}****{phone[-4:]}" if len(phone) == 11 else phone
    return {"stage": "success", "msg": f"登录成功（{masked}），已写入中国移动配置"}
