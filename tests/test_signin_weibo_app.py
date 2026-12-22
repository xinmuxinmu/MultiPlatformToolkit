import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.signin import core


class Recorder:
    def __init__(self):
        self.logs = []

    def __call__(self, level, msg):
        self.logs.append((level, msg))

    def text(self):
        return "\n".join(msg for _, msg in self.logs)


def test_app_s_known_value():
    assert core.app_s("7262942477") == "fd3a8de2"


def test_app_client_like_uses_signed_app_endpoint(monkeypatch):
    calls = []

    def fake_request(url, method="GET", headers=None, data=None, timeout=20):
        calls.append({"url": url, "method": method, "headers": headers, "data": data})
        return 200, {}, '{"id": 1, "attitude": "heart", "source": "三星android智能手机"}'

    monkeypatch.setattr(core, "request", fake_request)
    client = core.WeiboAppClient("SUB=abc123; XSRF-TOKEN=x", "7262942477")
    result = client.like("5378911664866958")

    assert result["attitude"] == "heart"
    assert len(calls) == 1
    parsed = urllib.parse.urlparse(calls[0]["url"])
    assert parsed.path == "/2/like/set_like"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["id"] == ["5378911664866958"]
    assert query["gsid"] == ["abc123"]
    assert query["s"] == ["fd3a8de2"]
    assert query["from"] == ["10BA195010"]
    assert query["c"] == ["android"]
    assert calls[0]["headers"]["User-Agent"] == core.APP_HTTP_UA


def test_app_client_like_raises_on_app_error(monkeypatch):
    monkeypatch.setattr(
        core, "request",
        lambda *a, **k: (200, {}, '{"errno": -105, "errmsg": "客户端身份校验失败"}'))
    client = core.WeiboAppClient("SUB=abc123", "7262942477")
    try:
        client.like("123")
        assert False, "expected SignError"
    except core.SignError as exc:
        assert "客户端身份校验失败" in str(exc)


def test_do_blogger_like_falls_back_to_chaohua_posts(monkeypatch):
    cfg = {
        "like_chaohua": "3056354293",  # 直接填 UID，省掉微博搜索
        "fans_blogger_uid": "3056354293",
        "fans_fans_uid": "7262942477",
        "repost_author": "",
        "repost_uid": "",
    }
    log = Recorder()
    senior = core.WeiboSenior(cfg, log)

    posts = [
        {"mid": "1001", "mblogid": "Abc1001", "text": "博主旧微博", "author": "封茗囧菌"},
    ]
    topic_posts = [
        {"mid": "2001", "mblogid": "Ad2001", "text": "#缺维D的人更易中招流感吗# 广告", "author": "普外科曾医生",
         "author_id": "999", "liked": False},
        {"mid": "2002", "mblogid": "Me2002", "text": "#封茗囧菌[超话]# 自己发的", "author": "歆慕XINMU",
         "author_id": "7262942477", "liked": False},
        {"mid": "2003", "mblogid": "Old2003", "text": "#封茗囧菌[超话]# 以前点过", "author": "甲",
         "author_id": "111", "liked": True},
        {"mid": "2004", "mblogid": "New2004", "text": "#封茗囧菌[超话]# 冬至快乐", "author": "乙",
         "author_id": "222", "liked": False},
    ]
    liked_calls = []
    saved = {}

    monkeypatch.setattr(core.WeiboActions, "fetch_user_posts", lambda self, uid, pages=2: posts)
    monkeypatch.setattr(core.WeiboActions, "like", lambda self, mid: liked_calls.append(mid) or True)
    monkeypatch.setattr(senior, "_fetch_topics", lambda cookie: [
        {"oid": "1022:10080857b3593b49a1cef3b2585f65295e0419", "topic_name": "封茗囧菌"}])
    monkeypatch.setattr(core.WeiboActions, "fetch_chaohua_posts",
                        lambda self, cid, pages=2: topic_posts if cid == "10080857b3593b49a1cef3b2585f65295e0419" else [])

    history = {"Abc1001": int(time.time())}
    monkeypatch.setattr(core, "load_liked", lambda: dict(history))
    monkeypatch.setattr(core, "save_liked", lambda data: saved.update(data))

    result = {"total": 0, "ok": 0, "already": 0, "fail": 0, "items": []}
    assert senior._do_blogger_like("SUB=abc; XSRF-TOKEN=x", result) is True
    assert liked_calls == ["2004"]
    assert "New2004" in saved
    assert result["ok"] == 1
    assert "超话" in log.text()


def test_do_fans_task_punches_via_api_when_today_ready(monkeypatch):
    cfg = {"fans_blogger_uid": "3056354293", "fans_fans_uid": "7262942477"}
    log = Recorder()
    senior = core.WeiboSenior(cfg, log)
    today = time.strftime("%Y%m%d")
    task = {
        "today": {"text": "打卡", "status": 2, "addtime": today, "today": True},
        "inter_list": [
            {"title": "博文互动", "action_text": "已完成", "disabled": True},
            {"title": "消息互动", "action_text": "已完成", "disabled": True},
        ],
    }
    monkeypatch.setattr(senior, "_fans_page", lambda cookie, blogger, fans: (
        "https://page.star.weibo.com/z/bigFans?x=1", "st123", task))

    calls = []

    def fake_request(url, method="GET", headers=None, data=None, timeout=20):
        calls.append({"url": url, "method": method, "headers": headers, "data": data})
        return 200, {}, '{"data": {"code": 1, "data": {}}, "ok": 1, "http_code": 200}'

    monkeypatch.setattr(core, "request", fake_request)

    result = {"total": 0, "ok": 0, "already": 0, "fail": 0, "items": []}
    assert senior._do_fans_task("SUB=abc", result) is True
    assert result["ok"] == 1
    assert len(calls) == 1
    call = calls[0]
    assert call["url"].endswith("/z/bigFans/addPunch")
    assert call["method"] == "POST"
    assert call["headers"]["User-Agent"] == core.MTASK_UA
    assert call["data"]["st"] == "st123"
    assert call["data"]["addtime"] == today
    assert call["data"]["blogger_uid"] == "3056354293"
    assert call["data"]["fans_uid"] == "7262942477"


def test_chat_send_dm_payload(monkeypatch):
    calls = []

    def fake_request(url, method="GET", headers=None, data=None, timeout=20):
        calls.append({"url": url, "method": method, "headers": headers, "data": data})
        return 200, {}, '{"id": 12345, "text": "午安", "sender_id": 7262942477, "recipient_id": 3056354293}'

    monkeypatch.setattr(core, "request", fake_request)
    res = core.WeiboChatClient("SUB=abc; XSRF-TOKEN=x").send_dm("3056354293", "午安")

    assert res["id"] == 12345
    assert calls[0]["url"] == "https://api.weibo.com/webim/2/direct_messages/new.json"
    assert calls[0]["method"] == "POST"
    assert calls[0]["headers"]["Referer"] == "https://api.weibo.com/chat"
    assert calls[0]["headers"]["Content-Type"].startswith("application/x-www-form-urlencoded")
    form = urllib.parse.parse_qs(calls[0]["data"])
    assert form["uid"] == ["3056354293"]
    assert form["text"] == ["午安"]
    assert form["source"] == ["209678993"]
    assert "clientid" in form["extensions"][0]


def test_chat_send_group_payload(monkeypatch):
    calls = []

    def fake_request(url, method="GET", headers=None, data=None, timeout=20):
        calls.append({"url": url, "method": method, "headers": headers, "data": data})
        return 200, {}, '{"mid": 67890, "content": "1"}'

    monkeypatch.setattr(core, "request", fake_request)
    res = core.WeiboChatClient("SUB=abc").send_group("4621556170625955", "1")

    assert res["mid"] == 67890
    assert calls[0]["url"] == "https://api.weibo.com/webim/groupchat/send_message.json"
    form = urllib.parse.parse_qs(calls[0]["data"])
    assert form["id"] == ["4621556170625955"]
    assert form["content"] == ["1"]
    assert form["media_type"] == ["0"]
    assert form["source"] == ["209678993"]
    assert "webchat" in form["annotations"][0]


def test_chat_send_error_raises(monkeypatch):
    monkeypatch.setattr(
        core, "request",
        lambda *a, **k: (200, {}, '{"error": "今天的未关注人私信发送过多，明天再试吧", "error_code": 20031}'))
    try:
        core.WeiboChatClient("SUB=abc").send_dm("3056354293", "hi")
        assert False, "expected SignError"
    except core.SignError as exc:
        assert "未关注人私信发送过多" in str(exc)


def test_do_group_message_direct_without_browser(monkeypatch):
    cfg = {"group_name": "囧菌今天发歌了吗", "group_text": "1"}
    log = Recorder()
    senior = core.WeiboSenior(cfg, log)
    monkeypatch.setattr(core.WeiboChatClient, "join_groups", lambda self: [
        {"id": 5134742904902510, "name": "新年礼物无料"},
        {"id": 4621556170625955, "name": "囧菌今天发歌了吗"},
    ])
    sent = []
    monkeypatch.setattr(core.WeiboChatClient, "send_group", lambda self, gid, text: sent.append((gid, text)) or {"mid": 1})
    monkeypatch.setattr(core, "browser_session", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not open browser")))

    result = {"total": 0, "ok": 0, "already": 0, "fail": 0, "items": []}
    assert senior._do_group_message("SUB=abc", result) is True
    assert sent == [("4621556170625955", "1")]
    assert result["ok"] == 1


def test_do_dm_message_direct_without_browser(monkeypatch):
    cfg = {
        "dm_target": "3056354293",
        "dm_morning": "早安",
        "dm_noon": "午安",
        "dm_night": "晚安",
        "fans_fans_uid": "7262942477",
    }
    log = Recorder()
    senior = core.WeiboSenior(cfg, log)
    sent = []
    saved = {}
    monkeypatch.setattr(core, "load_dm_sent", lambda: {})
    monkeypatch.setattr(core, "save_dm_sent", lambda data: saved.update(data))
    monkeypatch.setattr(core.WeiboChatClient, "send_dm", lambda self, uid, text: sent.append((uid, text)) or {"id": 1})
    monkeypatch.setattr(core, "browser_session", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not open browser")))

    result = {"total": 0, "ok": 0, "already": 0, "fail": 0, "items": []}
    assert senior._do_dm_message("SUB=abc", result) is True
    assert sent and sent[0][0] == "3056354293"
    assert saved["date"] == time.strftime("%Y-%m-%d")
    assert result["ok"] == 1


def test_do_fans_task_counts_already_claimed(monkeypatch):
    cfg = {"fans_blogger_uid": "3056354293", "fans_fans_uid": "7262942477"}
    senior = core.WeiboSenior(cfg, Recorder())
    today = time.strftime("%Y%m%d")
    task = {
        "today": {"text": "已领", "status": 3, "addtime": today, "today": True},
        "inter_list": [
            {"title": "博文互动", "action_text": "已完成", "disabled": True},
            {"title": "消息互动", "action_text": "已完成", "disabled": True},
        ],
    }
    monkeypatch.setattr(senior, "_fans_page", lambda cookie, blogger, fans: (
        "https://page.star.weibo.com/z/bigFans?x=1", "st123", task))

    def boom(*a, **k):
        raise AssertionError("already claimed should not call addPunch")

    monkeypatch.setattr(core, "request", boom)
    result = {"total": 0, "ok": 0, "already": 0, "fail": 0, "items": []}
    assert senior._do_fans_task("SUB=abc", result) is True
    assert result["already"] == 1
    assert result["ok"] == 0