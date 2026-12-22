"""抖音私信纯 HTTP 发送（不依赖浏览器 / Selenium）。

协议来自网页端 IM SDK 的真实请求：
  POST https://imapi.douyin.com/v1/message/send
  Content-Type: application/x-protobuf
  body 为 protobuf：
    顶层 cmd=100、seq、version=0.1.8、f8={f100: 消息体}
    消息体：conv_id、conv_type（私聊 1 / 群聊 2）、conv_short_id、
            content(JSON)、kv(chat_bubble/client_message_id/stime)、msg_type=7、
            ticket、client_message_id

实测只需要账号 Cookie，不需要 a_bogus / msToken / ticket / bd-ticket-guard 系列头。
私聊对方的 uid 通过 im/user/info 接口用 sec_uid 查询后缓存在 DATA_DIR 下。
"""
import json
import os
import threading
import time
import uuid

import requests

from spark_backend import accounts as account_store
from spark_backend import runtime
from spark_backend.config import DATA_DIR
from spark_backend.friends_store import load_friends
from spark_backend.utils import TrueString


IMAPI_SEND_URL = 'https://imapi.douyin.com/v1/message/send'
IM_USER_INFO_URL = 'https://www.douyin.com/aweme/v1/web/im/user/info/'
SELF_PROFILE_URL = (
    'https://www.douyin.com/aweme/v1/web/user/profile/self/'
    '?device_platform=webapp&aid=6383&channel=channel_pc_web'
    '&version_code=170400&version_name=17.4.0&cookie_enabled=true'
    '&platform=PC&cookie_base_url=https://www.douyin.com/'
)

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36 Edg/159.0.0.0')

SEND_HEADERS = {
    'Accept': 'application/x-protobuf',
    'Content-Type': 'application/x-protobuf',
    'Origin': 'https://www.douyin.com',
    'Referer': 'https://www.douyin.com/',
    'User-Agent': UA,
    'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
}

# 网页端 SDK 请求体里的静态设备/浏览器元数据（实测照抄可发送成功）
_STATIC_META = [
    ('identity_security_device_id', '7698239776424658467'),
    ('identity_security_aid', ''),
    ('session_aid', '6383'),
    ('session_did', '0'),
    ('app_name', 'douyin_pc'),
    ('priority_region', 'cn'),
    ('user_agent', UA),
    ('cookie_enabled', 'true'),
    ('browser_language', 'zh-CN'),
    ('browser_platform', 'Win32'),
    ('browser_name', 'Mozilla'),
    ('browser_version', '5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                         '(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36 Edg/159.0.0.0'),
    ('browser_online', 'true'),
    ('screen_width', '1707'),
    ('screen_height', '1067'),
    ('referer', ''),
    ('timezone_name', 'Asia/Shanghai'),
    ('deviceId', '0'),
    ('is-retry', '0'),
]


# ── protobuf 编解码 ────────────────────────────────────────────────────

def _enc_varint(n):
    n = int(n)
    if n < 0:
        n &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _f_varint(fn, v):
    return _enc_varint((fn << 3) | 0) + _enc_varint(v)


def _f_bytes(fn, b):
    if isinstance(b, str):
        b = b.encode('utf-8')
    return _enc_varint((fn << 3) | 2) + _enc_varint(len(b)) + b


def _read_varint(buf, i):
    r = 0
    s = 0
    while True:
        c = buf[i]
        i += 1
        r |= (c & 0x7F) << s
        if not (c & 0x80):
            return r, i
        s += 7


def _parse_fields(buf):
    i = 0
    out = []
    while i < len(buf):
        tag, i = _read_varint(buf, i)
        fn = tag >> 3
        wt = tag & 7
        if wt == 0:
            v, i = _read_varint(buf, i)
            out.append((fn, 0, v))
        elif wt == 2:
            length, i = _read_varint(buf, i)
            out.append((fn, 2, buf[i:i + length]))
            i += length
        elif wt == 1:
            out.append((fn, 1, buf[i:i + 8]))
            i += 8
        elif wt == 5:
            out.append((fn, 5, buf[i:i + 4]))
            i += 4
        else:
            raise ValueError(f'unsupported wire type {wt}')
    return out


def _kv(key, value):
    return _f_bytes(1, key) + _f_bytes(2, value)


_seq_lock = threading.Lock()
_seq_counter = 20000 + int(time.time()) % 10000


def _next_seq():
    global _seq_counter
    with _seq_lock:
        _seq_counter += 1
        return _seq_counter


def build_send_body(message, conv_id, conv_type, conv_short_id, seq=None, now_ms=None):
    """构造发送私信的 protobuf 请求体。

    返回 (body_bytes, client_message_id)。
    """
    cmid = str(uuid.uuid4())
    ms = int(now_ms if now_ms is not None else time.time() * 1000)
    content = json.dumps(
        {'aweType': 700, 'type': 0, 'richTextInfos': [], 'text': message},
        ensure_ascii=False, separators=(',', ':'))

    inner = b''
    inner += _f_bytes(1, str(conv_id))
    inner += _f_varint(2, int(conv_type))
    inner += _f_varint(3, int(conv_short_id or 0))
    inner += _f_bytes(4, content)
    for k, v in (
        ('a:chat_bubble', '{"bubble_id":"-1","bubble_source":"0"}'),
        ('s:mentioned_users', ''),
        ('s:client_message_id', cmid),
        ('s:stime', f'{ms}.5'),
    ):
        inner += _f_bytes(5, _kv(k, v))
    inner += _f_varint(6, 7)
    inner += _f_bytes(7, b'')  # ticket：实测留空即可
    inner += _f_bytes(8, cmid)

    body = b''
    body += _f_varint(1, 100)
    body += _f_varint(2, _next_seq() if seq is None else int(seq))
    body += _f_bytes(3, '0.1.8')
    body += _f_bytes(4, b'')
    body += _f_varint(5, 3)
    body += _f_varint(6, 0)
    body += _f_bytes(7, '0d50935:feat/pc-im-group')
    body += _f_bytes(8, _f_bytes(100, inner))
    body += _f_bytes(9, '0')
    body += _f_bytes(11, 'douyin_pc')
    body += _f_bytes(14, 'NaN')
    for key, value in _STATIC_META:
        body += _f_bytes(15, _kv(key, value))
    body += _f_varint(18, 1)
    body += _f_bytes(21, 'douyin_web')
    body += _f_bytes(22, 'web_sdk')
    return body, cmid


def parse_send_response(raw):
    """解析 imapi 发送响应，返回 (ok, message, status_code)。"""
    if not raw:
        return False, '发送失败：响应为空', None

    # 网关错误偶尔会返回 JSON
    if raw.lstrip()[:1] == b'{':
        try:
            data = json.loads(raw.decode('utf-8', 'replace'))
        except Exception:
            data = None
        if isinstance(data, dict):
            code = data.get('status_code')
            msg = (data.get('status_msg') or data.get('msg')
                   or data.get('message') or '')
            if code == 0:
                return True, 'OK', 0
            return False, msg or f'发送失败（status_code={code}）', code

    try:
        fields = _parse_fields(raw)
    except Exception:
        return False, '发送响应解析失败', None

    code = None
    msg = ''
    inner_status = None
    for fn, wt, value in fields:
        if fn == 3 and wt == 0:
            code = value
        elif fn == 4 and wt == 2:
            msg = value.decode('utf-8', 'replace')
        elif fn == 6 and wt == 2:
            try:
                for fn2, wt2, value2 in _parse_fields(value):
                    if fn2 != 100 or wt2 != 2:
                        continue
                    for fn3, wt3, value3 in _parse_fields(value2):
                        if fn3 == 6 and wt3 == 2:
                            inner_status = json.loads(value3.decode('utf-8', 'replace'))
            except Exception:
                inner_status = None

    if code == 0:
        return True, msg or 'OK', 0
    if isinstance(inner_status, dict):
        inner_code = inner_status.get('status_code')
        inner_msg = inner_status.get('status_msg') or ''
        if isinstance(inner_msg, dict):
            inner_msg = (inner_msg.get('msg_content') or {}).get('tips') or ''
        if inner_code not in (None, 0):
            return False, msg or str(inner_msg) or f'发送失败（status_code={inner_code}）', inner_code
    if code is None:
        return False, '发送失败：响应中缺少状态码', None
    return False, msg or f'发送失败（status_code={code}）', code


# ── 账号 Cookie / 会话参数 ─────────────────────────────────────────────

def _cookie_jar(account):
    jar = {}
    for c in (account or {}).get('cookies') or []:
        if not isinstance(c, dict):
            continue
        name = c.get('name') or ''
        domain = str(c.get('domain') or 'douyin.com')
        if not name or 'douyin.com' not in domain:
            continue
        value = c.get('value')
        if value is not None:
            jar[name] = str(value)
    return jar


def _uid_cache_file(account_id):
    safe_id = ''.join(ch for ch in str(account_id or 'default')
                      if ch.isalnum() or ch in ('-', '_')) or 'default'
    return os.path.join(DATA_DIR, f'http_uid_cache_{safe_id}.json')


_cache_lock = threading.Lock()


def _load_uid_cache(account_id):
    try:
        with open(_uid_cache_file(account_id), 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_uid_cache(account_id, cache):
    try:
        path = _uid_cache_file(account_id)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with _cache_lock:
            tmp = f'{path}.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(cache, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
    except Exception as e:
        print(f'⚠️ 私聊 uid 缓存写入失败: {e}')


def _resolve_peer_uid(account_id, sec_uid, jar):
    """用 sec_uid 查询对方 uid（私聊 conv_id 需要），带磁盘缓存。"""
    cache = _load_uid_cache(account_id)
    cached = str(cache.get(sec_uid) or '').strip()
    if cached:
        return cached

    try:
        resp = requests.post(
            IM_USER_INFO_URL,
            data={'sec_user_ids': json.dumps([sec_uid], ensure_ascii=False)},
            headers={
                'Accept': 'application/json, text/plain, */*',
                'Content-Type': 'application/x-www-form-urlencoded',
                'Referer': 'https://www.douyin.com/chat?isPopup=1',
                'User-Agent': UA,
            },
            cookies=jar,
            timeout=20,
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception as e:
        raise RuntimeError(f'查询对方 uid 失败：{str(e)[:80]}')

    if not isinstance(payload, dict):
        raise RuntimeError('查询对方 uid 失败：响应格式异常')
    code = payload.get('status_code')
    if code not in (None, 0):
        msg = payload.get('status_msg') or payload.get('msg') or ''
        if code == 8 or '未登录' in str(msg):
            raise RuntimeError('抖音登录已过期，请先重新扫码登录')
        raise RuntimeError(f'查询对方 uid 失败：{msg or f"status_code={code}"}')

    rows = payload.get('data') or []
    uid = ''
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            row_sec = str(row.get('sec_uid') or '')
            if row.get('uid') and (not row_sec or row_sec == sec_uid):
                uid = str(row['uid'])
                break
        if not uid:
            for row in rows:
                if isinstance(row, dict) and row.get('uid'):
                    uid = str(row['uid'])
                    break
    if not uid:
        raise RuntimeError('未查到该好友的 uid（好友可能已删除或 sec_uid 失效）')

    cache[sec_uid] = uid
    _save_uid_cache(account_id, cache)
    return uid


def _resolve_self_uid(account, jar):
    uid = str((account or {}).get('uid') or '').strip()
    if uid:
        return uid
    try:
        resp = requests.get(
            SELF_PROFILE_URL,
            headers={'Accept': 'application/json, text/plain, */*',
                     'Referer': 'https://www.douyin.com/', 'User-Agent': UA},
            cookies=jar,
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict):
            uid = str(((data.get('user') or {}).get('uid')) or '').strip()
    except Exception:
        uid = ''
    if not uid:
        raise RuntimeError('无法确定当前账号 UID，请在账号管理里重新登录')
    return uid


def resolve_target_id(account_id, name, sec_uid=''):
    """返回好友隐藏 id：群聊为数字会话 id，私聊为 sec_uid。"""
    tid = str(sec_uid or '').strip()
    if tid:
        return tid
    try:
        cache = load_friends(account_id) or {}
        tid = str((cache.get('ids') or {}).get(name) or '').strip()
        if tid:
            return tid
        row = (cache.get('list') or {}).get(name)
        if isinstance(row, (list, tuple)) and len(row) >= 3:
            tid = str(row[2] or '').strip()
            if tid:
                return tid
    except Exception:
        pass
    # 兜底：浏览器在线时用原来的好友列表查找
    try:
        douyin = runtime.douyin
        if douyin is not None and hasattr(douyin, 'get_friend_id'):
            tid = str(douyin.get_friend_id(name) or '').strip()
            if tid:
                return tid
    except Exception:
        pass
    return ''


def _build_conv(account_id, account, tid, jar):
    """根据隐藏 id 形态构造 (conv_id, conv_type, conv_short_id)。"""
    if tid.isdigit():
        # 群聊：隐藏 id 就是会话 id
        return tid, 2, int(tid)
    # 私聊：conv_id = 0:1:<自己uid>:<对方uid>，conv_short_id 实测可为 0
    self_uid = _resolve_self_uid(account, jar)
    peer_uid = _resolve_peer_uid(account_id, tid, jar)
    return f'0:1:{self_uid}:{peer_uid}', 1, 0


def send_text(account_id, name, sec_uid, text):
    """纯 HTTP 发送一条文字私信，返回 TrueString。"""
    message = ' '.join(str(text or '').split())
    if not message:
        return TrueString(False, '消息内容为空')

    account_id = str(account_id or runtime.active_account_id or 'default')
    account = account_store.get_account(account_id)
    if not account:
        return TrueString(False, '账号不存在，请先在账号管理里登录')

    jar = _cookie_jar(account)
    if 'sessionid' not in jar:
        return TrueString(False, '抖音未登录或登录已过期，请先扫码登录')

    tid = resolve_target_id(account_id, name, sec_uid)
    if not tid:
        return TrueString(False, f'未找到好友「{name}」，请刷新好友列表后重试')

    try:
        conv_id, conv_type, conv_short_id = _build_conv(account_id, account, tid, jar)
    except RuntimeError as e:
        return TrueString(False, str(e) or '解析会话失败')
    except Exception as e:
        return TrueString(False, f'解析会话失败：{str(e)[:80]}')

    try:
        body, _cmid = build_send_body(message, conv_id, conv_type, conv_short_id)
    except Exception as e:
        return TrueString(False, f'构造消息请求失败：{str(e)[:80]}')

    try:
        resp = requests.post(
            IMAPI_SEND_URL,
            data=body,
            headers=SEND_HEADERS,
            cookies=jar,
            timeout=20,
        )
    except Exception as e:
        return TrueString(False, f'纯 HTTP 发送失败：{str(e)[:80]}')

    if resp.status_code != 200:
        return TrueString(False, f'发送失败：HTTP {resp.status_code}')

    ok, msg, code = parse_send_response(resp.content)
    if ok:
        return TrueString(True, msg or 'OK')
    if code == 8 or '未登录' in (msg or ''):
        return TrueString(False, '抖音登录已过期，请先重新扫码登录')
    return TrueString(False, msg or '发送失败')