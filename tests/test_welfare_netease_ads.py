"""网易云广告任务恢复的离线协议和调度回归测试。"""
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.welfare import netease_yunbei as yb


def entrance(source=58, seq="service-seq", worth=20):
    pre = {"behaviorSeqNo": seq, "preRights": {"resource": {"worth": worth}}}
    return "orpheus://ad/video?" + urlencode({"source": source, "ext": json.dumps({"preExtraInfo": json.dumps(pre)})})


def client():
    return yb.Client("MUSIC_U=test; deviceId=test-device; NMCID=x.1796035650892.01.4", gap=0)


@pytest.fixture(autouse=True)
def no_network_or_wait():
    with patch.object(yb.time, "sleep"), patch.object(yb.requests.Session, "post", side_effect=AssertionError("unexpected network")):
        yield


def test_restored_switches_and_original_optional_defaults():
    assert yb.ADS_REMOVED == []
    for name in ("video", "chest", "scratch", "flip", "gashapon"):
        assert yb.DEFAULTS[f"{name}_enable"] is True
    for name in ("red_packet", "external", "chest_bonus"):
        assert yb.DEFAULTS[f"{name}_enable"] is False


def test_stage_uses_service_entrance_and_surfaces_error():
    c = client()
    with patch.object(c, "request", return_value={"code": 200, "data": {"actionUrl": entrance(), "currentIndex": 2, "totalStage": 8}}):
        stage = c.stage_info()
    assert stage == {"source": 58, "pre": {"behaviorSeqNo": "service-seq", "preRights": {"resource": {"worth": 20}}}, "worth": 20, "idx": 2, "total": 8}
    with patch.object(c, "request", return_value={"code": 301, "message": "需要登录"}), pytest.raises(yb.NeteaseError, match="需要登录"):
        c.stage_info()


def test_ad_round_orders_reports_and_requires_confirmed_gain():
    c, calls = client(), []
    ad = {"ad_id": "a1", "id": "id1", "extJson": json.dumps({"contextInfo": json.dumps({"req_id": "from-service"})}),
          "generalRightsInfo": json.dumps({"benefitStatsJson": json.dumps({"stayTime": 9, "rightsExtJson": "signed-rights", "method": 1})})}

    def request(path, data):
        calls.append((path, data))
        if path == "/api/ad/get":
            return {"code": 200, "ads": {"ad": ad}}
        if path.endswith("rights/gain"):
            return {"code": 200, "data": {"gainFlag": True}}
        return {"code": 200}

    with patch.object(c, "request", side_effect=request), patch.object(c, "coin_amount", side_effect=[100, 120]), patch.object(yb.time, "sleep") as sleep:
        result = c.ad_round({"behaviorSeqNo": "service-seq"}, 58)
    assert [call[0] for call in calls] == ["/api/ad/get", "/api/ad/monitor/impress", "/api/ad/monitor/incentive/video", "/api/ad/listening/rights/gain"]
    assert result["delta"] == 20
    sleep.assert_called_once_with(9.7)
    gain = json.loads(calls[-1][1]["reqParam"])
    assert gain["reqUid"] == "from-service"
    assert gain["rightsExtJson"] == "signed-rights"
    assert gain["source"] == 58


def test_video_report_failure_does_not_claim_reward():
    c = client()
    responses = [{"code": 200, "ads": {"a": {"ad_id": "a"}}}, {"code": 200}, {"code": 403, "message": "观看无效"}]
    with patch.object(c, "request", side_effect=responses) as request, pytest.raises(yb.NeteaseError, match="观看无效"):
        c._watch_ad({}, 58)
    assert request.call_count == 3
    assert all(not call.args[0].endswith("rights/gain") for call in request.call_args_list)


def test_gain_flag_false_is_a_failure_even_for_code_200():
    c = client()
    watched = {"ad": {}, "ci": {}, "bsj": {}, "exposure": 1}
    with patch.object(c, "request", return_value={"code": 200, "data": {"gainFlag": False, "showContent": "已达上限"}}), pytest.raises(yb.NeteaseError, match="已达上限"):
        c._gain_ad(watched, 58)


def test_video_follows_l2_from_l1_response():
    c = client()
    stage = {"idx": 1, "total": 2, "worth": 20, "source": 58, "pre": {"behaviorSeqNo": "l1"}}
    l1 = {"delta": 20, "ad": {"generalRightsInfo": {"showElement": {"gainSuccessPopup": {"actionUrl": entrance(520, "l2", 30)}}}}}
    with patch.object(c, "stage_info", return_value=stage), patch.object(c, "ad_round", side_effect=[l1, {"delta": 30}]) as ad_round, patch.object(c, "_landing"):
        ok, msg = c.video_task({"video_rounds": 1})
    assert ok and "+50" in msg
    assert ad_round.call_args_list[1].args[1] == 520
    assert ad_round.call_args_list[1].args[0]["behaviorSeqNo"] == "l2"


def test_video_does_not_spin_when_stage_does_not_advance():
    c = client()
    stage = {"idx": 1, "total": 3, "worth": 20, "source": 58, "pre": {}}
    with patch.object(c, "stage_info", return_value=stage), patch.object(c, "ad_round", return_value={"delta": 20, "ad": {}}) as ad_round, patch.object(c, "_landing"):
        ok, msg = c.video_task({"video_rounds": 3})
    assert not ok and "未推进" in msg
    assert ad_round.call_count == 1


def test_chest_cooldown_does_not_receive_and_refreshes_video_seq():
    c = client()
    details = [{"worth": 10, "countdownEnded": False, "reqUid": "not-ready",
                "video": {"pre": {"behaviorSeqNo": seq}, "baseSource": 523, "limit": False}} for seq in ("first", "second")]
    details.append({"limit": True})
    with patch.object(c, "chest_detail", side_effect=details), patch.object(c, "ad_round", return_value={"delta": 30}) as ad_round, patch.object(c, "_landing"), patch.object(c, "request") as request:
        ok, msg = c.chest_task({"chest_max_rounds": 5})
    assert ok and "+60" in msg
    assert [call.args[0]["behaviorSeqNo"] for call in ad_round.call_args_list] == ["first", "second"]
    request.assert_not_called()


def test_ad_rights_claims_only_requested_activity_sources():
    c = client()
    with patch.object(c, "stage_info", return_value={"pre": {}, "source": 58}), patch.object(c, "_watch_ad", return_value={}), patch.object(c, "_gain_ad", return_value={"showContent": "翻卡次数+1"}) as gain:
        assert c.ad_rights([81, 83, 81]) == 2
    assert [call.args[1] for call in gain.call_args_list] == [81, 83]
    assert all(call.kwargs == {"rights": True} for call in gain.call_args_list)


def test_lottery_rechecks_chance_after_ad_and_stops_on_failure():
    c = client()
    chance = [{"total": 1, "used": 0, "remain": 0}, {"total": 1, "used": 0, "remain": 0},
              {"total": 1, "used": 0, "remain": 1}]
    with patch.object(c, "lottery_chance", side_effect=chance), patch.object(c, "ad_rights", return_value=1) as rights, patch.object(c, "request", return_value={"code": 455, "message": "次数不足"}) as request, pytest.raises(yb.NeteaseError, match="次数不足"):
        c.lottery_task("flip", {})
    rights.assert_called_once_with([81, 83])
    request.assert_called_once()
    assert request.call_args.args[1]["activityId"] == "4268502"


def test_red_packet_uses_play_req_uid_and_stops_on_failed_gain():
    c = client()
    responses = [{"code": 200, "data": {"hasChance": True, "remainingChance": 5, "currentActivity": 8}},
                 {"code": 200, "data": "service-req-uid"}, {"code": 500, "message": "领取失败"}]
    with patch.object(c, "request_xeapi", side_effect=responses) as request, patch.object(yb.time, "sleep") as sleep, pytest.raises(yb.NeteaseError, match="领取失败"):
        c.red_packet_task()
    assert request.call_count == 3
    assert request.call_args.args[1]["reqUid"] == "service-req-uid"
    sleep.assert_called_once_with(8)


def test_external_reports_original_implementation_limit_truthfully():
    c = client()
    with patch.object(c, "request_xeapi", return_value={"code": 200, "data": {"adList": [{}]}}) as request:
        ok, msg = c.external_task()
    assert not ok and "请在 App 内完成" in msg
    request.assert_called_once()


@pytest.mark.parametrize("reward", [None, {}, True, "", {"unexpected": True},
    {"gainFlag": False, "showContent": "未到账"}, {"showContent": "活动已结束"},
    {"showContent": "领取失败"}, {"showContent": "未到账，云贝+100"},
    {"showContent": "云贝+0"}, {"gainFlag": "false", "showContent": "云贝+100"}])
def test_red_packet_code_200_requires_nonempty_confirmed_result(reward):
    c = client()
    responses = [{"code": 200, "data": {"hasChance": True, "remainingChance": 5}},
                 {"code": 200, "data": "service-req-uid"}, {"code": 200, "data": reward}]
    with patch.object(c, "request_xeapi", side_effect=responses) as request:
        ok, msg = c.red_packet_task()
    assert ok is False
    assert "成功领取" not in msg
    assert request.call_count == 3


@pytest.mark.parametrize("reward", [{"gainFlag": True}, {"showContent": "云贝+100"}])
def test_red_packet_accepts_server_reward_confirmation(reward):
    c = client()
    responses = [{"code": 200, "data": {"hasChance": True, "remainingChance": 1}},
                 {"code": 200, "data": "service-req-uid"}, {"code": 200, "data": reward}]
    with patch.object(c, "request_xeapi", side_effect=responses):
        ok, msg = c.red_packet_task()
    assert ok is True and "成功领取 1 次" in msg


def test_disabled_ad_switches_do_not_run_and_exceptions_mark_failure():
    c = MagicMock()
    c.coin_amount.return_value = 100
    c.sign.side_effect = RuntimeError("service failed")
    config = {key: False for key in yb.DEFAULTS if key.endswith("_enable")}
    config["sign_enable"] = True
    with patch.object(yb, "Client", return_value=c):
        result = yb._run_account("name", "MUSIC_U=test", config, lambda _: None)
    assert result["ok"] is False
    c.video_task.assert_not_called()
    c.chest_task.assert_not_called()
    c.lottery_task.assert_not_called()
    c.red_packet_task.assert_not_called()
    c.external_task.assert_not_called()


def test_no_pending_claim_is_successful_noop():
    c = client()
    with patch.object(c, "request_xeapi", return_value={"code": 200, "data": {"taskList": []}}):
        ok, msg = c.claim_tasks()
    assert ok is True and "没有" in msg
