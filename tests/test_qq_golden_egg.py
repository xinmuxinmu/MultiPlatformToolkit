"""Golden-egg HTTP contracts and independent readbacks; no network or saved login."""
from copy import deepcopy
from email.message import Message
from io import BytesIO
import base64
import hashlib
import hmac
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import golden_egg as gold


NOW = 1795944382
API = "/game_zjd.Api/"
REWARDS = [{"rewardId": "2429", "num": "28"}]


def info(*, count=0, last=0, ts=NOW):
    return {"signCnt": count, "lastTime": str(last), "ts": str(ts),
            "adMulti": 2, "signIns": [
                {"times": day, "rewards": deepcopy(REWARDS)} for day in range(1, 8)]}


def config(*, kind=2429, unit=1):
    # Legacy source enum fixture. Platform type 128 also needs the real
    # shared-coin metadata and is covered separately.
    return {"gm": {"2429": {"rewardId": "2429", "giftPlatType": str(kind),
                                "giftNum": str(unit)}}}


class FakeHTTP:
    def __init__(self):
        self.now = NOW
        self.before = info()
        self.after = info(count=1, last=NOW)
        self.config = config()
        self.status_before = {"coinCnt": "17", "status": 0, "dayFreePlayCnt": 1}
        self.status_after = {"coinCnt": "45", "status": 0, "dayFreePlayCnt": 1}
        self.response = deepcopy(REWARDS)
        self.calls = []
        self.submitted = False
        self.write_error = None
        self.info_error = None
        self.status_error = None
        self.before_write = None

    def request(self, path, data):
        method = path.rsplit("/", 1)[-1]
        self.calls.append((method, deepcopy(data)))
        if method == "SignInInfo":
            if self.submitted and self.info_error:
                raise self.info_error
            return deepcopy(self.after if self.submitted else self.before)
        if method == "Cfg":
            return deepcopy(self.config)
        if method == "Status":
            if self.submitted and self.status_error:
                raise self.status_error
            result = deepcopy(self.status_after if self.submitted else self.status_before)
            if not self.submitted and self.before_write:
                self.before_write()
            return result
        if method == "SignIn":
            if self.submitted:
                raise AssertionError("write replay")
            self.submitted = True
            if self.write_error:
                raise self.write_error
            return deepcopy(self.response)
        raise AssertionError("unexpected method")

    def run(self):
        return gold.claim_free_sign_in(self, clock=lambda: self.now)

    def writes(self):
        return [data for method, data in self.calls if method == "SignIn"]


class ClaimTests(unittest.TestCase):
    def test_day_one_exact_normal_body_and_two_independent_readbacks(self):
        http = FakeHTTP()
        result = http.run()
        self.assertEqual(result["state"], "signed")
        self.assertTrue(result["changed"])
        self.assertTrue(result["verified"])
        self.assertEqual(result["rewards"], [{"rewardId": "2429", "num": 28}])
        self.assertEqual(http.writes(), [{"type": 1, "rewards": "2429,28", "ad": None}])
        self.assertEqual([method for method, _ in http.calls],
                         ["SignInInfo", "Cfg", "Status", "SignIn", "SignInInfo", "Status"])
        self.assertEqual(http.calls[1][1], {"verReward": 0, "ver": 0, "verSkin": 0})
        self.assertEqual(result["readback"]["balance_after"], 45)
        self.assertEqual(result["readback"]["free_plays_after"], 1)

    def test_raw_http_rewards_container_requires_the_same_exact_preview(self):
        http = FakeHTTP()
        http.response = {'rewards': deepcopy(REWARDS)}
        result = http.run()
        self.assertEqual(result['state'], 'signed')
        self.assertTrue(result['readback']['response_rewards_confirmed'])
        self.assertEqual(len(http.writes()), 1)

    def test_malformed_raw_http_rewards_container_still_reads_both_states(self):
        for response in ({'rewards': None}, {'rewards': []},
                         {'rewards': [{'rewardId': 2429, 'num': 56}]},
                         {'rewards': deepcopy(REWARDS), 'code': 20555}):
            with self.subTest(response=response):
                http = FakeHTTP()
                http.response = response
                result = http.run()
                self.assertEqual(result['state'], 'unconfirmed')
                self.assertTrue(result['readback']['sign_in_confirmed'])
                self.assertTrue(result['readback']['balance_confirmed'])
                self.assertEqual(len(http.writes()), 1)

    def test_type_128_without_coin_metadata_is_unsupported_without_write(self):
        http = FakeHTTP()
        http.config = config(kind=128)
        result = http.run()
        self.assertEqual(result["state"], "unsupported")
        self.assertEqual(result["reason"], "reward_config_unverified")
        self.assertFalse(result["changed"])
        self.assertEqual(http.writes(), [])
        self.assertEqual([method for method, _ in http.calls], ["SignInInfo", "Cfg"])

    def test_already_signed_is_read_only(self):
        http = FakeHTTP()
        http.before = info(count=1, last=NOW)
        result = http.run()
        self.assertEqual(result["state"], "already_signed")
        self.assertTrue(result["verified"])
        self.assertEqual([method for method, _ in http.calls], ["SignInInfo"])

    def test_next_day_uses_its_actual_preview_and_only_claims_once(self):
        http = FakeHTTP()
        http.before = info(count=1, last=NOW - 86400)
        http.after = info(count=2, last=NOW)
        http.response = [{"rewardId": "2429", "num": "38"}]
        for data in (http.before, http.after):
            data['signIns'][1]['rewards'] = deepcopy(http.response)
        http.status_after['coinCnt'] = '55'
        result = http.run()
        self.assertEqual(result['state'], 'signed')
        self.assertEqual(result['readback']['claim_day'], 2)
        self.assertEqual(http.writes(), [{'type': 1, 'rewards': '2429,38', 'ad': None}])

    def test_frontend_utc_day_does_not_use_beijing_date(self):
        http = FakeHTTP()
        # 23:00 UTC and next-day 01:00 UTC share the same Beijing calendar date.
        today = (NOW // 86400) * 86400
        http.now = today + 3600
        http.before = info(count=1, last=today - 3600, ts=http.now)
        http.after = info(count=2, last=http.now, ts=http.now)
        result = http.run()
        self.assertEqual(result['state'], 'signed')
        self.assertEqual(result['readback']['claim_day'], 2)

    def test_all_seven_days_complete_does_not_restart_or_claim(self):
        http = FakeHTTP()
        http.before = info(count=7, last=NOW - 86400)
        result = http.run()
        self.assertEqual(result['state'], 'all_days_signed')
        self.assertEqual(http.calls, [('SignInInfo', {})])

    def test_shared_qq_coin_config_is_recognized_by_metadata(self):
        http = FakeHTTP()
        http.config = config(kind=128, unit=2)
        http.config['gm']['2429'].update(giftName='金币', giftId='PR-Cloud-offline')
        http.status_after['coinCnt'] = '73'
        result = http.run()
        self.assertEqual(result['state'], 'signed')
        self.assertEqual(result['readback']['expected_coin_increase'], 56)

    def test_current_shared_coin_default_id_uses_the_exact_config_map_key(self):
        http = FakeHTTP()
        http.config = config(kind=128)
        http.config['gm']['2429'].update(rewardId=0, giftName='金币',
                                        giftId='PR-Cloud-offline')
        result = http.run()
        self.assertEqual(result['state'], 'signed')
        self.assertEqual(http.writes(), [{'type': 1, 'rewards': '2429,28', 'ad': None}])

    def test_missing_conflicting_or_legacy_default_config_ids_never_submit(self):
        for configured_id, kind in ((None, 128), (True, 128), (2430, 128),
                                    (-1, 128), (0, 2429)):
            with self.subTest(configured_id=configured_id, kind=kind):
                http = FakeHTTP()
                http.config = config(kind=kind)
                http.config['gm']['2429'].update(rewardId=configured_id, giftName='金币',
                                                giftId='PR-Cloud-offline')
                self.assertEqual(http.run()['state'], 'unsupported')
                self.assertEqual(http.writes(), [])

    def test_shared_coin_default_id_does_not_fall_back_to_another_map_key(self):
        http = FakeHTTP()
        http.config = {'gm': {'2430': {'rewardId': 0, 'giftPlatType': 128,
                       'giftName': '金币', 'giftId': 'PR-Cloud-offline', 'giftNum': 1}}}
        self.assertEqual(http.run()['state'], 'unsupported')
        self.assertEqual(http.writes(), [])

    def test_unknown_or_conflicting_platform_128_metadata_never_submits(self):
        for name, gift_id, kind in (('水滴', 'PR-Cloud-offline', 128),
                                    ('金币', 'another-prefix', 128),
                                    ('金币', None, 128), ('金币', 'PR-Cloud-offline', 129),
                                    (None, 'PR-Cloud-offline', 128)):
            with self.subTest(name=name, gift_id=gift_id, kind=kind):
                http = FakeHTTP()
                http.config = config(kind=kind)
                http.config['gm']['2429'].update(giftName=name, giftId=gift_id)
                self.assertEqual(http.run()['state'], 'unsupported')
                self.assertEqual(http.writes(), [])

    def test_all_supported_days_read_and_verify_the_corresponding_preview(self):
        for previous in range(7):
            with self.subTest(previous=previous):
                http = FakeHTTP()
                http.before = info(count=previous, last=NOW-86400 if previous else 0)
                http.after = info(count=previous+1, last=NOW)
                self.assertEqual(http.run()['state'], 'signed')
                self.assertEqual(len(http.writes()), 1)

    def test_submission_reservation_denial_or_failure_never_writes(self):
        for reserve in (lambda day: False, lambda day: 1,
                        lambda day: (_ for _ in ()).throw(OSError('PRIVATE'))):
            with self.subTest(reserve=reserve):
                http = FakeHTTP()
                result = gold.claim_free_sign_in(http, clock=lambda: NOW, reserve=reserve)
                self.assertFalse(result['changed'])
                self.assertFalse(result['verified'])
                self.assertEqual(http.writes(), [])
                self.assertNotIn('PRIVATE', str(result))

    def test_bad_or_stale_info_never_submits(self):
        cases = [{"ts": str(NOW - 301)}, {"ts": str(NOW + 301)},
                 {"signCnt": True}, {"signCnt": 8}, {"lastTime": "1"},
                 {"signCnt": 1}, {"lastTime": str(NOW + 1)}, {"ts": "nan"}]
        for update in cases:
            with self.subTest(update=update):
                http = FakeHTTP()
                http.before.update(update)
                result = http.run()
                self.assertEqual(result["state"], "unsupported")
                self.assertEqual(http.writes(), [])

    def test_same_day_clock_required_even_within_300_seconds(self):
        http = FakeHTTP()
        midnight = (NOW // 86400) * 86400
        http.now = midnight + 50
        http.before = info(ts=midnight - 50)
        self.assertEqual(http.run()["state"], "unsupported")
        self.assertEqual(http.writes(), [])

    def test_incomplete_reward_preview_never_submits(self):
        for days in ([], [{"rewards": REWARDS}], [None] * 7, [{"rewards": []}] * 7):
            with self.subTest(days=days):
                http = FakeHTTP()
                http.before["signIns"] = days
                self.assertEqual(http.run()["state"], "unsupported")
                self.assertEqual(http.writes(), [])

    def test_malformed_reward_counts_and_duplicates_never_submit(self):
        cases = [[{"rewardId": "2429", "num": "0"}],
                 [{"rewardId": True, "num": "1"}],
                 [{"rewardId": "2429", "num": "1.5"}],
                 REWARDS + REWARDS]
        for rows in cases:
            with self.subTest(rows=rows):
                http = FakeHTTP()
                http.before["signIns"][0]["rewards"] = rows
                self.assertEqual(http.run()["state"], "unsupported")
                self.assertEqual(http.writes(), [])

    def test_unknown_reward_config_or_unit_never_submits(self):
        cases = [{}, {"gm": {}}, config(kind=128), config(unit=0), config(unit="1.5")]
        bad_id = config()
        bad_id["gm"]["2429"]["rewardId"] = "2446"
        cases.append(bad_id)
        for cfg in cases:
            with self.subTest(config=cfg):
                http = FakeHTTP()
                http.config = cfg
                self.assertEqual(http.run()["state"], "unsupported")
                self.assertEqual(http.writes(), [])

    def test_gift_num_is_multiplied_in_balance_verification(self):
        http = FakeHTTP()
        http.config = config(unit=10)
        http.status_after["coinCnt"] = "297"
        result = http.run()
        self.assertEqual(result["state"], "signed")
        self.assertEqual(result["readback"]["expected_coin_increase"], 280)

    def test_each_source_coin_type_is_supported_but_reward_id_is_not_used_as_type(self):
        for kind in (2429, 2446, 2447, 2448):
            with self.subTest(kind=kind):
                http = FakeHTTP()
                http.config = config(kind=kind)
                self.assertEqual(http.run()["state"], "signed")

    def test_active_game_or_invalid_free_play_state_never_submits(self):
        for update in ({"status": 1}, {"dayFreePlayCnt": -1}, {"dayFreePlayCnt": True},
                       {"coinCnt": "-1"}, {"status": False}):
            with self.subTest(update=update):
                http = FakeHTTP()
                http.status_before.update(update)
                self.assertEqual(http.run()["state"], "unsupported")
                self.assertEqual(http.writes(), [])

    def test_signin_is_independent_of_available_game_quota(self):
        for free in (0,2):
            with self.subTest(free=free):
                http=FakeHTTP()
                http.status_before['dayFreePlayCnt']=free
                http.status_after['dayFreePlayCnt']=free
                result=http.run()
                self.assertEqual(result['state'],'signed')
                self.assertEqual(result['readback']['free_plays_before'],free)
                self.assertEqual(result['readback']['free_plays_after'],free)

    def test_clock_crossing_day_or_going_backwards_before_write_never_submits(self):
        for next_time in (((NOW // 86400) + 1) * 86400, NOW - 1, NOW + 301):
            with self.subTest(next_time=next_time):
                http = FakeHTTP()
                http.before_write = lambda: setattr(http, "now", next_time)
                self.assertEqual(http.run()["state"], "unsupported")
                self.assertEqual(http.writes(), [])

    def test_local_clock_must_be_finite_number(self):
        for value in (float("nan"), float("inf"), True, "1795944382", -1):
            with self.subTest(value=value):
                http = FakeHTTP()
                http.now = value
                self.assertEqual(http.run()["state"], "unsupported")
                self.assertEqual(http.calls, [])

    def test_persistent_reservation_crossing_utc_midnight_never_submits(self):
        http=FakeHTTP()
        def reserve(day):
            http.now=(day+1)*86400
            return True
        result=gold.claim_free_sign_in(http,clock=lambda:http.now,reserve=reserve)
        self.assertEqual(result['state'],'unsupported')
        self.assertFalse(result['changed'])
        self.assertEqual(http.writes(),[])

    def test_success_response_without_independent_changes_is_not_success(self):
        http = FakeHTTP()
        http.after = deepcopy(http.before)
        http.status_after = deepcopy(http.status_before)
        result = http.run()
        self.assertEqual(result["state"], "unconfirmed")
        self.assertTrue(result["changed"])
        self.assertFalse(result["verified"])
        self.assertEqual(result["rewards"], [])
        self.assertEqual(len(http.writes()), 1)

    def test_balance_delta_must_be_exact(self):
        for balance in (17, 44, 46):
            with self.subTest(balance=balance):
                http = FakeHTTP()
                http.status_after["coinCnt"] = balance
                result = http.run()
                self.assertEqual(result["state"], "unconfirmed")
                self.assertTrue(result["readback"]["sign_in_confirmed"])
                self.assertFalse(result["readback"]["balance_confirmed"])

    def test_sign_count_and_current_timestamp_must_independently_change(self):
        for update in ({"signCnt": 2}, {"lastTime": str(NOW - 1)},
                       {"ts": str(NOW + 301)}, {"lastTime": str(NOW - 86400)}):
            with self.subTest(update=update):
                http = FakeHTTP()
                http.after.update(update)
                self.assertEqual(http.run()["state"], "unconfirmed")

    def test_consuming_free_play_or_starting_game_is_not_sign_in_success(self):
        for update in ({"dayFreePlayCnt": 0}, {"dayFreePlayCnt": 2}, {"status": 1}):
            with self.subTest(update=update):
                http = FakeHTTP()
                http.status_after.update(update)
                self.assertEqual(http.run()["state"], "unconfirmed")

    def test_returned_rewards_must_match_exact_preview_and_known_raw_shapes(self):
        for response in ([], [{"rewardId": "2429", "num": "56"}],
                         {"code": 0, "data": REWARDS}, [{"rewardId": 2446, "num": 28}]):
            with self.subTest(response=response):
                http = FakeHTTP()
                http.response = response
                self.assertEqual(http.run()["state"], "unconfirmed")
                self.assertEqual(len(http.writes()), 1)
                self.assertEqual([method for method, _ in http.calls][-2:], ["SignInInfo", "Status"])

    def test_timeout_never_retries_even_when_independent_states_changed(self):
        http = FakeHTTP()
        http.write_error = TimeoutError("private proof and session-key")
        result = http.run()
        self.assertEqual(result["state"], "unconfirmed")
        self.assertTrue(result["changed"])
        self.assertTrue(result["readback"]["sign_in_confirmed"])
        self.assertTrue(result["readback"]["balance_confirmed"])
        self.assertEqual(len(http.writes()), 1)
        self.assertNotIn("private", json.dumps(result))

    def test_first_readback_failure_does_not_skip_independent_balance(self):
        http = FakeHTTP()
        http.info_error = gold.GoldenEggError("secret", error_source="http", error_code=503)
        result = http.run()
        self.assertEqual(result["state"], "unconfirmed")
        self.assertEqual(result["readback"]["balance_after"], 45)
        self.assertIn({"stage": "sign_in_readback", "source": "http", "code": 503},
                      result["readback"]["errors"])
        self.assertNotIn("secret", json.dumps(result))

    def test_balance_readback_failure_does_not_erase_independent_sign_state(self):
        http = FakeHTTP()
        http.status_error = RuntimeError("secret")
        result = http.run()
        self.assertEqual(result["state"], "unconfirmed")
        self.assertTrue(result["readback"]["sign_in_confirmed"])
        self.assertNotIn("secret", json.dumps(result))

    def test_sdk_wrapped_getters_are_not_treated_as_raw_http_success(self):
        http = FakeHTTP()
        http.before = {"code": 0, "data": http.before}
        self.assertEqual(http.run()["state"], "unsupported")
        self.assertEqual(http.writes(), [])

    def test_unrelated_private_response_fields_never_enter_safe_readback(self):
        http = FakeHTTP()
        for row in (http.before, http.after, http.config, http.status_before, http.status_after):
            row["openid"] = "private-account-id"
            row["private_url"] = "https://secret.invalid/proof"
        serialized = json.dumps(http.run())
        self.assertNotIn("private-account", serialized)
        self.assertNotIn("secret.invalid", serialized)


class RecordingOpener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, bytes):
            return BytesIO(response)
        return BytesIO(json.dumps(response).encode())


def session():
    return {"error_code": 0, "data": {"openid": "offline-openid",
            "session_key": base64.b64encode(b"offline-key").decode()}}


class TransportTests(unittest.TestCase):
    def client(self, responses):
        opener = RecordingOpener([session(), *responses])
        patcher = patch.object(gold.urllib.request, "build_opener", return_value=opener)
        patcher.start()
        self.addCleanup(patcher.stop)
        return gold.GoldenEggHTTP("offline-cookie", "offline-user-agent", clock=lambda: NOW), opener

    def test_fixed_app_and_own_referer_with_top_level_raw_getter(self):
        client, opener = self.client([info()])
        result = client.request(API + "SignInInfo", {})
        self.assertEqual(result["signCnt"], 0)
        first, request = opener.requests
        self.assertEqual(first.full_url, "https://apigame.y.qq.com/minigame/open/v1/quickSession")
        self.assertEqual(json.loads(first.data), {"appid": "30000038", "platid": 4})
        for req in opener.requests:
            self.assertEqual(req.get_header("Referer"),
                             "https://game.y.qq.com/tmegames/goldeggs_qm/index.html")
            self.assertEqual(req.get_header("Origin"), "https://game.y.qq.com")
        self.assertEqual(request.get_header("X-gopen-app-id"), "30000038")
        self.assertEqual(request.get_header("X-gopen-ts"), str(NOW))
        self.assertEqual(request.full_url, "https://apigame.y.qq.com/game_zjd.Api/SignInInfo?t=" + str(NOW * 1000))

    def test_hmac_canonical_body_headers_and_path(self):
        url = "https://apigame.y.qq.com/game_zjd.Api/SignInInfo?t=7"
        headers = {"Accept": "application/json", "Content-Type": "application/json",
                   "X-GOpen-App-Id": "30000038", "X-GOpen-Ts": "7"}
        canonical = ("POST\napplication/json\napplication/json\n{}\n"
                     "x-gopen-app-id:30000038\nx-gopen-ts:7\n"
                     "/game_zjd.Api/SignInInfo?t=7")
        expected = hmac.new(b"key", canonical.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(gold._signature(url, "{}", headers, base64.b64encode(b"key").decode()), expected)

    def test_method_and_shape_allowlist_excludes_balance_game_ads_and_payments(self):
        client, opener = self.client([])
        calls = [(API + name, {}) for name in ("Balance", "Register", "FreePlay", "ADPlay",
                 "Lottery", "FClaim", "CoinRevivePayRes", "GmSet")]
        calls += [("https://secret.invalid/SignInInfo", {}),
                  (API + "SignInInfo", {"extra": 1}),
                  (API + "Status", {"st": 1}), (API + "Status", {"st": False}),
                  (API + "Cfg", {"verReward": False, "ver": 0, "verSkin": 0}),
                  (API + "Cfg", {"verReward": 1, "ver": 0, "verSkin": 0})]
        for path, data in calls:
            with self.subTest(path=path, data=data), self.assertRaises(gold.GoldenEggError):
                client.request(path, data)
        self.assertEqual(len(opener.requests), 1)

    def test_normal_sign_in_only_and_one_submission_per_session(self):
        client, opener = self.client([REWARDS])
        data = {"type": 1, "rewards": "2429,28", "ad": None}
        self.assertEqual(client.request(API + "SignIn", data), REWARDS)
        with self.assertRaises(gold.GoldenEggError) as caught:
            client.request(API + "SignIn", data)
        self.assertTrue(caught.exception.changed)
        self.assertEqual(len(opener.requests), 2)

    def test_current_config_and_raw_rewards_container_through_real_transport(self):
        cfg = config(kind=128)
        cfg['gm']['2429'].update(rewardId=0, giftName='金币', giftId='PR-Cloud-offline')
        opener = RecordingOpener([session(), info(), cfg,
            {'coinCnt': 400, 'status': 0, 'dayFreePlayCnt': 1},
            {'rewards': deepcopy(REWARDS)}, info(count=1, last=NOW),
            {'coinCnt': 428, 'status': 0, 'dayFreePlayCnt': 1}])
        client = SimpleNamespace(cookie='offline-cookie', uin=12345)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(gold.urllib.request, 'build_opener', return_value=opener):
            result = gold.perform_free_sign_in(client, journal_dir=directory, clock=lambda: NOW)
            self.assertEqual(len(list(Path(directory).glob('*.json'))), 1)
        self.assertEqual(result['state'], 'signed')
        self.assertTrue(result['verified'])
        self.assertEqual(result['readback']['balance_after'], 428)
        self.assertEqual(len(opener.requests), 7)
        writes = [req for req in opener.requests if '/SignIn?' in req.full_url]
        self.assertEqual(len(writes), 1)
        self.assertEqual(json.loads(writes[0].data),
                         {'type': 1, 'rewards': '2429,28', 'ad': None})

    def test_double_reward_ad_proof_and_malformed_reward_strings_never_send(self):
        client, opener = self.client([])
        cases = [{"type": 2}, {"type": True}, {"ad": "proof"}, {"extra": 1}]
        cases += [{"rewards": value} for value in ("", "2429", "2429,0", "2429,-1",
                   "2429,28,1", "2429,28\n", "02429,28", "2429,1.5")]
        for update in cases:
            with self.subTest(update=update), self.assertRaises(gold.GoldenEggError):
                client.request(API + "SignIn", {"type": 1, "rewards": "2429,28", "ad": None, **update})
        self.assertEqual(len(opener.requests), 1)

    def test_redirect_handler_refuses_all_redirect_methods(self):
        handler = gold._NoRedirect()
        for status in (301, 302, 303, 307, 308):
            self.assertIsNone(handler.redirect_request(None, None, status, "redirect",
                                                       Message(), "https://secret.invalid"))

    def test_http_error_sanitized_and_not_replayed(self):
        error = urllib.error.HTTPError("https://secret.invalid?proof=private", 307,
                                       "private-cookie", Message(), BytesIO(b"secret"))
        client, opener = self.client([error])
        data = {"type": 1, "rewards": "2429,28", "ad": None}
        with self.assertRaises(gold.GoldenEggError) as caught:
            client.request(API + "SignIn", data)
        self.assertTrue(caught.exception.changed)
        self.assertEqual(caught.exception.error_code, 307)
        self.assertNotIn("private", str(caught.exception))
        with self.assertRaises(gold.GoldenEggError):
            client.request(API + "SignIn", data)
        self.assertEqual(len(opener.requests), 2)

    def test_transport_bad_json_and_sdk_error_messages_are_sanitized(self):
        for response in (TimeoutError("private-cookie"), b"not-json-secret",
                         {"errCode": 4606, "message": "private-proof"},
                         {"verifyUrl": "https://secret.invalid"}):
            with self.subTest(response_type=type(response).__name__):
                client, opener = self.client([response])
                with self.assertRaises(gold.GoldenEggError) as caught:
                    client.request(API + "SignIn", {"type": 1, "rewards": "2429,28", "ad": None})
                self.assertTrue(caught.exception.changed)
                self.assertNotIn("private", str(caught.exception))
                self.assertNotIn("secret", str(caught.exception))
                self.assertEqual(len(opener.requests), 2)

    def test_perform_uses_existing_cookie_and_dedicated_transport(self):
        class Client:
            cookie = "offline-cookie"
            user_agent = "offline-agent"
        http = FakeHTTP()
        clock = lambda: NOW
        with patch.object(gold, "GoldenEggHTTP", return_value=http) as constructor, \
             patch.object(gold, "claim_free_sign_in", return_value={"state": "unsupported"}) as claim:
            self.assertEqual(gold.perform_free_sign_in(Client(), clock=clock), {"state": "unsupported"})
        constructor.assert_called_once_with("offline-cookie", "offline-agent", clock=clock)
        self.assertIs(claim.call_args.args[0], http)
        self.assertIs(claim.call_args.kwargs['clock'], clock)
        self.assertTrue(callable(claim.call_args.kwargs['reserve']))


class PersistentJournalTests(unittest.TestCase):
    def test_uncertain_write_is_not_replayed_by_another_http_session(self):
        client = SimpleNamespace(cookie='PRIVATE-COOKIE', uin=12345)
        first, second = FakeHTTP(), FakeHTTP()
        first.write_error = TimeoutError('PRIVATE')
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(gold, 'GoldenEggHTTP', side_effect=[first, second]):
                result = gold.perform_free_sign_in(client, journal_dir=directory, clock=lambda: NOW)
                retry = gold.perform_free_sign_in(client, journal_dir=directory, clock=lambda: NOW)
            self.assertTrue(result['changed'])
            self.assertFalse(retry['changed'])
            self.assertEqual(retry['reason'], 'previous_submission_unverified')
            self.assertEqual(len(first.writes()), 1)
            self.assertEqual(second.writes(), [])
            markers = list(Path(directory).glob('*.json'))
            self.assertEqual(len(markers), 1)
            self.assertNotIn('PRIVATE', markers[0].read_text())
            self.assertNotIn('12345', markers[0].name + markers[0].read_text())

    def test_journal_account_and_utc_day_are_independent(self):
        with tempfile.TemporaryDirectory() as directory:
            one, two = SimpleNamespace(uin=12345), SimpleNamespace(uin=67890)
            self.assertTrue(gold._reserve_submission(one, 100, directory))
            self.assertFalse(gold._reserve_submission(one, 100, directory))
            self.assertTrue(gold._reserve_submission(two, 100, directory))
            self.assertTrue(gold._reserve_submission(one, 101, directory))

    def test_account_must_be_verified_before_any_submission(self):
        with tempfile.TemporaryDirectory() as directory:
            client = SimpleNamespace(cookie='PRIVATE', uin='unknown')
            http = FakeHTTP()
            with patch.object(gold, 'GoldenEggHTTP', return_value=http):
                result = gold.perform_free_sign_in(client, journal_dir=directory, clock=lambda: NOW)
            self.assertEqual(result['reason'], 'submission_journal_unverified')
            self.assertEqual(http.writes(), [])
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_unknown_reward_does_not_reserve_a_future_valid_claim(self):
        with tempfile.TemporaryDirectory() as directory:
            client = SimpleNamespace(cookie='PRIVATE', uin=12345)
            http = FakeHTTP()
            http.config = config(kind=128)
            with patch.object(gold, 'GoldenEggHTTP', return_value=http):
                result = gold.perform_free_sign_in(client, journal_dir=directory, clock=lambda: NOW)
            self.assertEqual(result['state'], 'unsupported')
            self.assertEqual(http.writes(), [])
            self.assertEqual(list(Path(directory).iterdir()), [])


class CoinBalanceTests(unittest.TestCase):
    def test_reads_coin_count_without_assuming_golden_egg_daily_state(self):
        http = FakeHTTP()
        http.status_before = {"coinCnt": "250", "status": 3, "dayFreePlayCnt": 0}
        self.assertEqual(gold.read_coin_balance(http), 250)
        self.assertEqual(http.calls, [("Status", {"st": 0})])
        self.assertFalse(http.submitted)

    def test_coercion_rules_apply_to_coin_count(self):
        for bad in ("-1", True, 1.5, None):
            http = FakeHTTP()
            http.status_before = {"coinCnt": bad, "status": 0, "dayFreePlayCnt": 1}
            with self.subTest(bad=bad), self.assertRaises(gold.GoldenEggError):
                gold.read_coin_balance(http)


class CoreDispatchTests(unittest.TestCase):
    def execute(self, response, *, automatic=True, cookie='offline'):
        from modules.qq_tasks import core
        cfg = {**core.DEFAULT_MUSIC, 'cookie': cookie, 'auto_all_free': automatic,
               'sign_enable': False, 'moneytree_enable': False, 'medal_enable': False,
               'card_pool_enable': False, 'lottery_enable': False,
               'redpack_enable': False, 'family_enable': False}
        saved = deepcopy(cfg)
        job = core.Task()
        with (patch.object(job, '_run_redpacket_rain', return_value={'state': 'quota_exhausted'}),
              patch.object(job, '_run_luckgod', return_value={'state': 'completed'}),
              patch.object(job, '_run_golden_egg', return_value=response) as claim,
              patch.object(core, 'load_state', return_value={}), patch.object(core, 'save_state')):
            job._run_locked(cfg)
        self.assertEqual(cfg, saved)
        return job, claim

    def test_all_free_entry_credits_only_independently_verified_signin(self):
        for state, verified, done, fail in (('signed', True, 1, 0), ('signed', False, 0, 0),
                                          ('unconfirmed', False, 0, 1), ('error', False, 0, 1),
                                          ('already_signed', True, 0, 0), ('all_days_signed', True, 0, 0)):
            with self.subTest(state=state, verified=verified):
                job, claim = self.execute({'state': state, 'verified': verified,
                    'readback': {'expected_coin_increase': 28}})
                claim.assert_called_once_with('offline')
                self.assertEqual(job.summary['done'], done)
                self.assertEqual(job.summary['fail'], fail)
                self.assertIn('golden_egg', job.summary)

    def test_manual_mode_or_missing_cookie_never_claims(self):
        for automatic, cookie in ((False, 'offline'), (True, ''), (False, '')):
            with self.subTest(automatic=automatic, cookie=cookie):
                job, claim = self.execute({}, automatic=automatic, cookie=cookie)
                claim.assert_not_called()
                self.assertNotIn('golden_egg', job.summary)

    def test_wrapper_sanitizes_transport_errors(self):
        from modules.qq_tasks import core
        with (patch.object(core, 'MusicClient'),
              patch.object(gold, 'perform_free_sign_in',
                           side_effect=gold.GoldenEggError('PRIVATE', changed=True))):
            result = core.Task()._run_golden_egg('PRIVATE')
        self.assertEqual(result['state'], 'error')
        self.assertTrue(result['changed'])
        self.assertNotIn('PRIVATE', str(result))


if __name__ == "__main__":
    unittest.main()
