"""火花续期完整好友拉取测试（离线，不发真实网络请求）。"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]

_CLEAR_ENV = (
    "DOUYIN_CHAT_DATA_DIR", "SPARK_HOME", "AI_CHECKIN_HOME", "WB_AUTHS_DIR",
    "DOUBAO_CHECKIN_HOME", "QODER_SESSION_FILE", "WEIBO_CHAT_HOME",
    "WEIBO_CHAT_OUT", "WEIBO_CHAT_STATE", "WEIBO_CHAT_PROFILE",
    "TAOBAO_CHAT_HOME", "TAOBAO_CHAT_OUT", "TAOBAO_CHAT_PROFILE",
    "BILI_CHAT_HOME", "BILI_CHAT_OUT", "BILI_CHAT_STATE",
    "BILI_CHAT_PROFILE", "STARSKY_HOME",
)


class SparkHttpFriendsTests(unittest.TestCase):
    def run_isolated(self, body):
        with tempfile.TemporaryDirectory(prefix="toolkit-spark-friends-test-") as temporary:
            environment = os.environ.copy()
            for key in _CLEAR_ENV:
                environment.pop(key, None)
            environment.update(
                APP_DATA_DIR=temporary, APP_DISABLE_SCHEDULES="1", PYTHONUTF8="1")
            code = ("import sys\nsys.path.insert(0, 'src')\nimport app.paths\n"
                    "sys.path.insert(0, 'src/modules/spark')\n"
                    + textwrap.dedent(body))
            result = subprocess.run(
                [sys.executable, "-X", "utf8", "-c", code],
                cwd=ROOT, env=environment, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=45)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_fetch_mutual_friends_paginates_and_filters(self):
        self.run_isolated("""
            import json
            from unittest.mock import Mock, patch
            from spark_backend import http_friends as m
            from spark_backend import runtime

            runtime.active_account_id = 'acc1'
            account = {
                'id': 'acc1', 'uid': '1',
                'cookies': [{'name': 'sessionid', 'value': 'sess', 'domain': '.douyin.com'}],
            }
            following_calls = []

            def page(rows, has_more, min_time, total=45):
                resp = Mock()
                resp.status_code = 200
                resp.raise_for_status = lambda: None
                resp.json = lambda: {
                    'status_code': 0, 'followings': rows,
                    'has_more': has_more, 'min_time': min_time, 'total': total,
                }
                return resp

            def fake_get(url, params=None, headers=None, cookies=None, timeout=None):
                if url == m.http_im.SELF_PROFILE_URL:
                    resp = Mock()
                    resp.status_code = 200
                    resp.raise_for_status = lambda: None
                    resp.json = lambda: {'status_code': 0, 'user': {
                        'uid': '1', 'sec_uid': 'SELF_SEC', 'nickname': '我'}}
                    return resp
                assert url == m.FOLLOWING_LIST_URL
                following_calls.append(dict(params or {}))
                if len(following_calls) == 1:
                    return page([
                        {'uid': 'u1', 'sec_uid': 'S1', 'nickname': 'Number',
                         'unique_id': '81051514861', 'follow_status': 2, 'follower_status': 1,
                         'avatar_thumb': {'url_list': ['https://img/number.jpeg']}},
                        {'uid': 'u2', 'sec_uid': 'S2', 'nickname': '只看不关',
                         'follow_status': 1, 'follower_status': 0,
                         'avatar_thumb': {'url_list': ['https://img/x.jpeg']}},
                        {'uid': 'u3', 'sec_uid': 'S3', 'nickname': '',
                         'unique_id': 'only_id', 'follow_status': 2, 'follower_status': 1,
                         'avatar_small': {'url_list': ['https://img/small.jpeg']}},
                    ], True, 100)
                return page([
                    {'uid': 'u1', 'sec_uid': 'S1', 'nickname': 'Number',
                     'follow_status': 2, 'follower_status': 1},
                    {'uid': 'u4', 'sec_uid': 'S4', 'nickname': '土豆',
                     'follow_status': 2, 'follower_status': 1,
                     'avatar_thumb': {'url_list': ['https://img/potato.jpeg']}},
                ], False, 0)

            class FakeSession:
                def __init__(self):
                    self.headers = {}
                    self.cookies = {}
                def get(self, url, params=None, timeout=None, **kwargs):
                    return fake_get(url, params=params, headers=self.headers,
                                    cookies=self.cookies, timeout=timeout)
                def close(self):
                    pass

            with patch.object(m.account_store, 'get_account', return_value=account), \\
                    patch.object(m.requests, 'get', side_effect=fake_get), \\
                    patch.object(m.requests, 'Session', FakeSession), \\
                    patch.object(m.time, 'sleep'):
                friends, meta = m.fetch_mutual_friends('acc1')

            assert len(following_calls) == 2, following_calls
            assert following_calls[0]['max_time'] == '0'
            assert following_calls[0]['sec_user_id'] == 'SELF_SEC'
            assert following_calls[1]['max_time'] == '100'
            names = [f['name'] for f in friends]
            assert names == ['Number', 'only_id', '土豆'], names
            assert friends[0]['avatar'] == 'https://img/number.jpeg'
            assert friends[0]['id'] == 'S1' and friends[0]['uid'] == 'u1'
            assert friends[1]['avatar'] == 'https://img/small.jpeg'
            assert friends[2]['id'] == 'S4'
            assert meta['pages'] == 2 and meta['collected'] == 4 and meta['mutual_count'] == 3

            expired = Mock()
            expired.status_code = 200
            expired.raise_for_status = lambda: None
            expired.json = lambda: {'status_code': 8, 'status_msg': '用户未登录'}
            class ExpiredSession:
                def __init__(self):
                    self.headers = {}
                    self.cookies = {}
                def get(self, url, params=None, timeout=None, **kwargs):
                    return expired
                def close(self):
                    pass

            with patch.object(m.account_store, 'get_account', return_value=account), \\
                    patch.object(m.requests, 'get', return_value=expired), \\
                    patch.object(m.requests, 'Session', ExpiredSession), \\
                    patch.dict(m._self_sec_uid_cache, {'acc1': 'SELF_SEC'}, clear=True):
                try:
                    m.fetch_mutual_friends('acc1')
                    raise AssertionError('应抛出登录过期错误')
                except RuntimeError as exc:
                    assert '登录已过期' in str(exc)
        """)

    def test_refresh_merges_cache_preserves_groups_and_duplicates(self):
        self.run_isolated("""
            import json
            from pathlib import Path
            from unittest.mock import patch
            from spark_backend import http_friends as m
            from spark_backend import runtime
            from spark_backend.config import DATA_DIR
            from spark_backend.friends_store import load_friends, save_friends

            runtime.active_account_id = 'acc1'
            save_friends([
                {'name': '备份', 'avatar': 'g-ava', 'fire': '', 'id': '7549560043952259603'},
                {'name': '猜猜', 'avatar': 'old-ca', 'fire': '20', 'id': 'MS4wGC'},
                {'name': '抖音小安', 'avatar': 'old-x', 'fire': '', 'id': 'MS4wOLD'},
                {'name': '土豆', 'avatar': 'old-p', 'fire': '5', 'id': 'MS4wT1'},
            ], 'acc1')

            mutual = [
                {'name': '猜猜', 'avatar': 'new-ca', 'fire': '', 'id': 'MS4wGC', 'uid': '4490842525664477'},
                {'name': 'Number', 'avatar': 'num-ava', 'fire': '', 'id': 'MS4wNUM', 'uid': '7543237853750641722'},
                {'name': '土豆', 'avatar': 'p1', 'fire': '', 'id': 'MS4wT1', 'uid': 't1'},
                {'name': '土豆', 'avatar': 'p2', 'fire': '', 'id': 'MS4wT2', 'uid': 't2'},
            ]
            with patch.object(m, 'fetch_mutual_friends', return_value=(mutual, {
                    'pages': 2, 'collected': 8, 'total': 8, 'mutual_count': 4})):
                payload, meta = m.refresh_friends_from_http('acc1')

            assert payload['source'] == 'http_following'
            assert payload['mutual_count'] == 4 and meta['total'] == 8
            items = payload['list']
            assert len(items) == 6, items
            assert '备份' in items and items['备份'][2] == '7549560043952259603'
            assert items['猜猜'][1] == '20' and items['猜猜'][0] == 'old-ca'
            assert '抖音小安' in items
            assert 'Number' in items and items['Number'][2] == 'MS4wNUM'
            assert items['Number'][0] == 'num-ava'
            assert items['土豆'][2] == 'MS4wT1' and items['土豆'][1] == '5'
            assert items['土豆 (2)'][2] == 'MS4wT2'
            assert payload['ids']['Number'] == 'MS4wNUM'
            assert load_friends('acc1')['list'] == items

            uid_cache = json.loads((Path(DATA_DIR) / 'http_uid_cache_acc1.json').read_text(encoding='utf-8'))
            assert uid_cache['MS4wNUM'] == '7543237853750641722'
            assert uid_cache['MS4wGC'] == '4490842525664477'
            assert uid_cache['MS4wT2'] == 't2'
        """)

    def test_get_friends_route_prefers_http_cache_and_fallback(self):
        self.run_isolated("""
            from unittest.mock import Mock, patch
            import spark_main as service
            from spark_backend import runtime
            from spark_backend.config import DATA_DIR
            from spark_backend.friends_store import build_friends_payload, write_friends_payload
            import os

            runtime.active_account_id = 'acc1'
            runtime.douyin = Mock()
            runtime.init = False
            service._sync_runtime_friend_ids  # ensure attribute exists

            payload = build_friends_payload([
                {'name': '备份', 'avatar': '', 'fire': '', 'id': '7549'},
                {'name': 'Number', 'avatar': 'a', 'fire': '', 'id': 'MS4wNUM'},
            ], extra={'source': 'http_following', 'mutual_count': 1})

            def fake_refresh():
                write_friends_payload(payload, 'acc1')
                return payload, {'mutual_count': 1, 'total': 2}

            with patch.object(service.http_friends, 'refresh_friends_from_http',
                              side_effect=fake_refresh) as refresh, \\
                    patch.object(service, 'check_driver', return_value={
                        'code': 500, 'data': '浏览器未初始化'}) as check_driver:
                res = service.GetFrindesList(force=1, authorization=None)
                assert res['code'] == 200, res
                assert res['data']['count'] == 2
                assert 'Number' in res['data']['list']
                assert res['data']['stale'] is False and res['data']['mutual_count'] == 1
                assert refresh.call_count == 1
                assert check_driver.call_count == 0
                runtime.douyin.load_cached_ids.assert_called_with(payload)

                # 10 分钟内 force=0 直接走磁盘缓存，不再请求网络
                res2 = service.GetFrindesList(force=0, authorization=None)
                assert res2['code'] == 200 and res2['data']['stale'] is False
                assert refresh.call_count == 1

                # 强制刷新失败且浏览器不在线：回退本地缓存并标记 stale
                with patch.object(service.http_friends, 'refresh_friends_from_http',
                                  side_effect=RuntimeError('网络错误')):
                    res3 = service.GetFrindesList(force=1, authorization=None)
                assert res3['code'] == 200 and res3['data']['stale'] is True
                assert 'Number' in res3['data']['list']
                assert check_driver.call_count == 1

            # 没有缓存、接口提示登录过期、浏览器也不可用：返回明确错误
            cache_path = os.path.join(DATA_DIR, 'friends_cache_acc1.json')
            if os.path.exists(cache_path):
                os.remove(cache_path)
            with patch.object(service.http_friends, 'refresh_friends_from_http',
                              side_effect=RuntimeError('抖音登录已过期，请先重新扫码登录')), \\
                    patch.object(service, 'check_driver', return_value={
                        'code': 500, 'data': '浏览器未初始化'}):
                res4 = service.GetFrindesList(force=0, authorization=None)
            assert res4['code'] == 400 and '登录已过期' in res4['data']
        """)


if __name__ == "__main__":
    unittest.main()