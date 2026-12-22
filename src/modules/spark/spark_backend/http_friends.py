"""通过抖音网页「关注列表」接口获取完整互关好友（纯 HTTP，不依赖浏览器）。

之前火花助手的「好友列表」来自聊天页左侧会话列表的 DOM 滚动：
- 只能抓到有过私聊会话的人，没聊过天但互相关注的好友（例如 Number）根本不在里面；
- 虚拟列表滚动还可能漏行。
这里改用网页端关注列表接口：
  GET https://www.douyin.com/aweme/v1/web/user/following/list/
  ?sec_user_id=<自己sec_uid>&count=20&max_time=<上一页 min_time>&...
实测只需要账号 Cookie，不需要 a_bogus / msToken；每页 20 条，响应里的
min_time 就是下一页游标，has_more 表示是否还有下一页。
列表项里 follow_status == 2 表示互相关注（即抖音「好友」）。

结果与本地旧缓存合并：保留旧缓存里的群聊、火花数、历史会话联系人，
把全部互关好友并入（同名好友用 " (2)" 后缀区分），再写回 friends_store。
"""
import time

import requests

from spark_backend import accounts as account_store
from spark_backend import http_im
from spark_backend import runtime
from spark_backend.friends_store import (
    build_friends_payload,
    load_friends,
    normalize_friends,
    write_friends_payload,
)

FOLLOWING_LIST_URL = 'https://www.douyin.com/aweme/v1/web/user/following/list/'
PAGE_SIZE = 20
PAGE_DELAY = 0.05
MAX_PAGES = 200

_section_headers = {
    'Accept': 'application/json, text/plain, */*',
    'Referer': 'https://www.douyin.com/user/self?from_tab_name=main&showTab=following',
    'User-Agent': http_im.UA,
}

# 账号 id -> sec_uid，避免每次刷新都请求一遍个人资料
_self_sec_uid_cache = {}


def _check_login_payload(payload, action='获取关注列表'):
    if not isinstance(payload, dict):
        raise RuntimeError(f'{action}失败：响应格式异常')
    code = payload.get('status_code')
    msg = str(payload.get('status_msg') or payload.get('msg') or '')
    if code == 8 or '未登录' in msg:
        raise RuntimeError('抖音登录已过期，请先重新扫码登录')
    if code not in (None, 0):
        raise RuntimeError(f'{action}失败：{msg or f"status_code={code}"}')


def _resolve_self_sec_uid(account, jar, timeout=20):
    sec = str((account or {}).get('sec_uid') or '').strip()
    if sec:
        return sec
    account_id = str((account or {}).get('id') or '')
    cached = _self_sec_uid_cache.get(account_id, '')
    if cached:
        return cached
    try:
        resp = requests.get(
            http_im.SELF_PROFILE_URL,
            headers={
                'Accept': 'application/json, text/plain, */*',
                'Referer': 'https://www.douyin.com/',
                'User-Agent': http_im.UA,
            },
            cookies=jar,
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception as e:
        raise RuntimeError(f'获取当前账号信息失败：{str(e)[:80]}')
    _check_login_payload(payload, '获取当前账号信息')
    user = payload.get('user') if isinstance(payload, dict) else None
    sec = str((user or {}).get('sec_uid') or '').strip()
    if not sec:
        raise RuntimeError('无法获取当前账号 sec_uid，请重新扫码登录')
    _self_sec_uid_cache[account_id] = sec
    return sec


def _avatar_url(row):
    for key in ('avatar_thumb', 'avatar_small', 'avatar_medium', 'avatar_larger'):
        avatar = row.get(key)
        if isinstance(avatar, dict):
            urls = avatar.get('url_list') or []
            if urls:
                return str(urls[0])
    return ''


def _row_name(row, sec_uid):
    name = str(row.get('nickname') or '').strip()
    if name:
        return name
    for key in ('unique_id', 'short_id'):
        value = str(row.get(key) or '').strip()
        if value:
            return value
    return f'未命名好友（尾号{sec_uid[-6:]}）' if sec_uid else '未命名好友'


def fetch_all_followings(account_id=None, timeout=20, max_pages=MAX_PAGES,
                         page_delay=PAGE_DELAY):
    """翻页拉取当前账号的全部关注用户，返回 (rows, meta)。

    rows 已按 uid（缺失时用 sec_uid）去重，保持接口返回顺序。
    """
    account_id = str(account_id or runtime.active_account_id or 'default')
    account = account_store.get_account(account_id)
    if not account:
        raise RuntimeError('账号不存在，请先在账号管理里登录')
    jar = http_im._cookie_jar(account)
    if 'sessionid' not in jar:
        raise RuntimeError('抖音未登录或登录已过期，请先扫码登录')

    self_sec = _resolve_self_sec_uid(account, jar, timeout=timeout)
    base_params = {
        'device_platform': 'webapp',
        'aid': '6383',
        'channel': 'channel_pc_web',
        'sec_user_id': self_sec,
        'max_time': '0',
        'count': str(PAGE_SIZE),
        'offset': '0',
        'min_time': '0',
        'cookie_enabled': 'true',
        'platform': 'PC',
        'version_code': '170400',
        'version_name': '17.4.0',
    }

    rows_by_key = {}
    cursor = 0
    pages = 0
    total = 0
    # 复用同一条 HTTPS 长连接：28 页从 40 秒降到约 7 秒
    session = requests.Session()
    session.headers.update(_section_headers)
    session.cookies.update(jar)
    try:
        while pages < max_pages:
            pages += 1
            params = dict(base_params, max_time=str(cursor))
            try:
                resp = session.get(
                    FOLLOWING_LIST_URL,
                    params=params,
                    timeout=timeout,
                )
                resp.raise_for_status()
                payload = resp.json()
            except RuntimeError:
                raise
            except Exception as e:
                raise RuntimeError(f'获取关注列表失败：{str(e)[:80]}')
            _check_login_payload(payload)

            batch = payload.get('followings') or []
            if not isinstance(batch, list):
                batch = []
            try:
                total = int(payload.get('total') or total or 0)
            except Exception:
                pass
            for row in batch:
                if not isinstance(row, dict):
                    continue
                sec_uid = str(row.get('sec_uid') or '').strip()
                uid = str(row.get('uid') or '').strip()
                key = uid or sec_uid
                if key and key not in rows_by_key:
                    rows_by_key[key] = row

            has_more = bool(payload.get('has_more'))
            if not has_more or not batch:
                break
            try:
                next_cursor = int(payload.get('min_time') or 0)
            except Exception:
                next_cursor = 0
            if not next_cursor or next_cursor == cursor or (cursor and next_cursor >= cursor):
                break
            cursor = next_cursor
            if page_delay:
                time.sleep(page_delay)
    finally:
        try:
            session.close()
        except Exception:
            pass

    rows = list(rows_by_key.values())
    meta = {
        'pages': pages,
        'collected': len(rows),
        'total': total,
    }
    if not rows and total > 0:
        raise RuntimeError('获取关注列表失败：接口返回为空')
    return rows, meta


def fetch_mutual_friends(account_id=None, **kwargs):
    """返回 (互关好友列表, meta)。好友项: {name, avatar, fire, id, uid}"""
    rows, meta = fetch_all_followings(account_id, **kwargs)
    mutual = []
    for row in rows:
        try:
            follow_status = int(row.get('follow_status') or 0)
        except Exception:
            follow_status = 0
        if follow_status != 2:
            continue
        sec_uid = str(row.get('sec_uid') or '').strip()
        if not sec_uid:
            continue
        mutual.append({
            'name': _row_name(row, sec_uid),
            'avatar': _avatar_url(row),
            'fire': '',
            'id': sec_uid,
            'uid': str(row.get('uid') or '').strip(),
        })
    meta = dict(meta)
    meta['mutual_count'] = len(mutual)
    return mutual, meta


def merge_with_cache(http_friends, old_cache):
    """合并 HTTP 互关好友与旧缓存。

    - 旧缓存顺序保留（界面好友顺序不会突然打乱），按隐藏 id 匹配时用最新昵称、
      保留旧火花数与旧头像；
    - 旧缓存里独有的群聊、历史会话联系人（如未互关的官方号/自己）保留；
    - HTTP 新增的互关好友按接口顺序追加；
    - 同名好友统一交给 normalize_friends 生成唯一展示名。
    """
    old_list = {}
    if isinstance(old_cache, dict) and isinstance(old_cache.get('list'), dict):
        old_list = old_cache['list']
    fresh_by_id = {}
    for item in http_friends or []:
        fid = str(item.get('id') or '').strip()
        if fid:
            fresh_by_id[fid] = item

    merged = []
    consumed = set()
    for old_name, value in old_list.items():
        if not isinstance(value, (list, tuple)) or len(value) < 3:
            continue
        avatar = str(value[0] or '')
        fire = str(value[1] or '')
        fid = str(value[2] or '').strip()
        fresh = fresh_by_id.get(fid)
        if fresh:
            consumed.add(fid)
            merged.append({
                'name': fresh.get('name') or old_name,
                'avatar': avatar or fresh.get('avatar', ''),
                'fire': fire,
                'id': fid,
            })
        else:
            merged.append({
                'name': old_name,
                'avatar': avatar,
                'fire': fire,
                'id': fid,
            })

    for fid, item in fresh_by_id.items():
        if fid in consumed:
            continue
        merged.append({
            'name': item.get('name') or f'未命名好友（尾号{fid[-6:]}）',
            'avatar': item.get('avatar') or '',
            'fire': '',
            'id': fid,
        })
    return normalize_friends(merged)


def _remember_uids(account_id, friends):
    """把关注列表自带的 uid 写入私聊 uid 缓存，后续纯 HTTP 发送不用再查一次。"""
    try:
        cache = http_im._load_uid_cache(account_id)
        changed = False
        for item in friends or []:
            sec = str(item.get('id') or '').strip()
            uid = str(item.get('uid') or '').strip()
            if sec and uid and not cache.get(sec):
                cache[sec] = uid
                changed = True
        if changed:
            http_im._save_uid_cache(account_id, cache)
    except Exception:
        pass


def refresh_friends_from_http(account_id=None, **kwargs):
    """拉取完整互关好友、合并旧缓存并落盘，返回 (payload, meta)。"""
    account_id = str(account_id or runtime.active_account_id or 'default')
    mutual, meta = fetch_mutual_friends(account_id, **kwargs)
    old_cache = load_friends(account_id) or {}
    merged = merge_with_cache(mutual, old_cache)
    extra = {
        'source': 'http_following',
        'mutual_count': len(mutual),
        'following_total': meta.get('total') or 0,
    }
    payload = build_friends_payload(merged, extra=extra)
    if not write_friends_payload(payload, account_id):
        raise RuntimeError('好友缓存保存失败')
    _remember_uids(account_id, mutual)
    return payload, meta