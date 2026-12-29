"""红包雨 HTTP、独立扣次和官方数值运行的离线测试。"""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from modules.qq_tasks import golden_egg as gold, luckgod, redpacket_rain as rain

NOW = 1798547500


def state(left=6, code=10000):
    return {'Code': code, 'BaseConfig': json.dumps({'session': {'model': '2',
        'timeSegment': [{'status': 2, 'restChance': left, 'maxChance': 6,
                         'timeRangeTs': [1798545600, 1798552799]}]}})}


def award(amount=5):
    return {'Code': 0, 'PrizeInfos': json.dumps({'results': [{'num': 1,
        'info': {'prizeTip': str(amount), 'prizeNum': 1,
                 'thePrize': [{'prizeType': 128, 'sendPrizeNum': amount,
                               'cloudResourceID': 'PR-Cloud-offline'}]}}]})}


def game_result():
    return {'rules_sha256': rain.DIGEST, 'duration_ms': 6005, 'frames': 220,
            'hit_num': 18, 'hit_streak_num': 0, 'taps': 16,
            'trace_sha256': 'a' * 64, 'method': 'official_numerical_rules'}


class FakeHTTP:
    rainkey = 'official-public-key'

    def __init__(self, left=6):
        self.left = left
        self.balance = 755
        self.now = NOW
        self.calls = []
        self.fail = None
        self.response = award()
        self.zero_code = 20001
        self.no_decrement = False

    def request(self, method, data):
        self.calls.append((method, deepcopy(data)))
        if method == 'Raining':
            return state(self.left, 10000 if self.left else self.zero_code)
        if method == 'IncrChance':
            assert data == {'RainKey': self.rainkey, 'IncrType': 2}
            if not self.no_decrement:
                self.left -= 1
            response = {'Code': 0}
        elif method == 'DrawPrizes':
            assert data == {'RainKey': self.rainkey, 'HitNum': 18, 'HitStreakNum': 0}
            self.balance += 5
            response = self.response
        else:
            raise AssertionError('unexpected method')
        if self.fail == method:
            raise TimeoutError('PRIVATE')
        return deepcopy(response)

    def game(self):
        self.now += 6.1
        return game_result()

    def writes(self):
        return [method for method, _ in self.calls if method != 'Raining']

    def run(self, directory, **kwargs):
        return rain.play_free(self, lambda: self.balance, luckgod.Journal(12345, directory),
            self.game, clock=lambda: self.now, sleep=lambda seconds: None, **kwargs)


class FlowTests(unittest.TestCase):
    def test_six_actual_timed_rounds_and_exact_quota_and_coin_readbacks(self):
        http = FakeHTTP()
        with tempfile.TemporaryDirectory() as directory:
            result = http.run(directory)
            self.assertEqual(len(list(Path(directory).rglob('*.json'))), 6, result)
        self.assertEqual(result['state'], 'quota_exhausted')
        self.assertTrue(result['verified'])
        self.assertEqual((result['played'], result['reward'], result['last_balance']), (6, 30, 785))
        self.assertEqual(http.writes(), ['IncrChance', 'DrawPrizes'] * 6)
        self.assertNotIn('PRIVATE', str(result))

    def test_zero_chance_never_starts_or_settles(self):
        http = FakeHTTP(0)
        with tempfile.TemporaryDirectory() as directory:
            result = http.run(directory)
        self.assertEqual(result['state'], 'quota_exhausted')
        self.assertEqual(http.writes(), [])

    def test_first_round_can_be_verified_before_using_remaining_chances(self):
        http = FakeHTTP()
        with tempfile.TemporaryDirectory() as directory:
            result = http.run(directory, max_rounds=1)
        self.assertEqual(result['state'], 'batch_limit')
        self.assertEqual(result['played'], 1)
        self.assertEqual(result['last_confirmed']['left'], 5)

    def test_timeout_after_start_or_settlement_never_replays(self):
        for method in ('IncrChance', 'DrawPrizes'):
            with self.subTest(method=method), tempfile.TemporaryDirectory() as directory:
                http = FakeHTTP()
                http.fail = method
                first = http.run(directory)
                writes = list(http.writes())
                self.assertEqual(first['state'], 'unconfirmed')
                retry = http.run(directory)
                self.assertEqual(retry['state'], 'previous_submission')
                self.assertEqual(http.writes(), writes)
                self.assertEqual(first['last_balance'], http.balance)

    def test_unchanged_quota_does_not_run_game_or_submit_score(self):
        http = FakeHTTP()
        http.no_decrement = True
        with tempfile.TemporaryDirectory() as directory:
            result = http.run(directory)
        self.assertEqual(result['state'], 'unconfirmed')
        self.assertEqual(http.writes(), ['IncrChance'])

    def test_accelerated_clock_or_invented_results_cannot_settle(self):
        for bad in ({'duration_ms': 1}, {'rules_sha256': 'b' * 64},
                    {'hit_num': True}, {'hit_streak_num': 1}):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as directory:
                http = FakeHTTP()
                def game():
                    http.now += 6.1
                    return {**game_result(), **bad}
                http.game = game
                result = http.run(directory)
                self.assertEqual(result['state'], 'unconfirmed')
                self.assertEqual(http.writes(), ['IncrChance'])
        http = FakeHTTP()
        http.game = game_result
        with tempfile.TemporaryDirectory() as directory:
            result = http.run(directory)
        self.assertEqual(http.writes(), ['IncrChance'])

    def test_unknown_asset_preserves_new_balance_without_another_round(self):
        http = FakeHTTP()
        http.response = {'Code': 0, 'PrizeInfos': '{}'}
        with tempfile.TemporaryDirectory() as directory:
            result = http.run(directory)
        self.assertEqual(result['state'], 'unconfirmed')
        self.assertEqual(result['last_balance'], 760)
        self.assertEqual(result['played'], 0)
        self.assertEqual(http.writes(), ['IncrChance', 'DrawPrizes'])

    def test_settled_partial_credit_preserves_pending_reward_and_blocks_further_writes(self):
        http = FakeHTTP(2)
        http.response = award(15)
        with tempfile.TemporaryDirectory() as directory:
            result = http.run(directory)
            markers = [json.loads(p.read_text()) for p in Path(directory).rglob('*.json')]
        self.assertEqual(result['state'], 'unconfirmed')
        self.assertEqual(result['played'], 0)
        self.assertEqual(result['reward'], 0)
        self.assertEqual(result['observed_coin_increase'], 5)
        self.assertEqual(result['pending_coin_increase'], 10)
        self.assertEqual(http.writes(), ['IncrChance', 'DrawPrizes'])
        self.assertTrue(all(row['confirmed'] is False for row in markers))
        self.assertTrue(result['actions'][0]['settled'])

    def test_delayed_grant_can_be_reconciled_in_a_new_run_without_replaying_it(self):
        http = FakeHTTP(3)
        http.response = award(15)
        with tempfile.TemporaryDirectory() as directory:
            first = http.run(directory)
            self.assertEqual(first['state'], 'unconfirmed')
            http.balance += 10
            http.response = award(5)
            retry = http.run(directory, max_rounds=1)
        self.assertEqual(retry['played'], 1)
        self.assertEqual(retry['reward'], 5)
        self.assertEqual(retry['reconciled'][0]['reward'], 15)
        self.assertEqual(http.writes(), ['IncrChance', 'DrawPrizes'] * 2)
        self.assertEqual(retry['last_balance'], 775)

    def test_pending_reward_with_wrong_current_quota_never_reconciles_or_starts(self):
        http = FakeHTTP()
        http.response = award(15)
        with tempfile.TemporaryDirectory() as directory:
            http.run(directory)
            http.balance += 10
            http.left -= 1
            result = http.run(directory)
        self.assertEqual(result['state'], 'previous_submission')
        self.assertEqual(http.writes(), ['IncrChance', 'DrawPrizes'])

    def test_credit_check_retries_only_getters_and_preserves_partial_reads(self):
        values = iter([760, 760, 770])
        slept = []
        result = rain._credit(lambda: next(values), 755, 15, slept.append, 3, 10)
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['balances'], [760, 760, 770])
        self.assertEqual(slept, [10, 10])

    def test_already_verified_rounds_survive_later_game_failure(self):
        http = FakeHTTP()
        original = http.game
        calls = []
        def game():
            calls.append(1)
            if len(calls) > 1:
                raise RuntimeError('PRIVATE')
            return original()
        http.game = game
        with tempfile.TemporaryDirectory() as directory:
            result = http.run(directory)
        self.assertEqual((result['played'], result['reward']), (1, 5))
        self.assertEqual(result['state'], 'unconfirmed')
        self.assertNotIn('PRIVATE', str(result))

    def test_end_of_window_prevents_a_new_start(self):
        http = FakeHTTP()
        http.now = 1798552780
        with tempfile.TemporaryDirectory() as directory:
            result = http.run(directory)
        self.assertEqual(result['state'], 'unsupported')
        self.assertEqual(http.writes(), [])


class ContractTests(unittest.TestCase):
    def test_state_respects_active_slot_chances_and_valid_business_code(self):
        http = FakeHTTP()
        result = rain._state(http, lambda: NOW)
        self.assertEqual(result['left'], 6)
        self.assertEqual(result['start'], 1798545600)
        for changes in ({'Code': 21000}, {'Code': 20010}):
            with patch.object(http, 'request', return_value={**state(), **changes}):
                self.assertEqual(rain._state(http, lambda: NOW)['left'], 0)

    def test_http_rejects_ad_methods_resource_increase_and_foreign_activity(self):
        http = object.__new__(rain.RainHTTP)
        http.rainkey = 'official-key'
        http.client = SimpleNamespace(_medal_call=lambda *args: (0, {'Code': 0}))
        cases = [('WatchVideoReport', {'RainKey': 'official-key'}),
                 ('IncrChance', {'RainKey': 'official-key', 'IncrType': 1}),
                 ('IncrChance', {'RainKey': 'other', 'IncrType': 2}),
                 ('DrawPrizes', {'RainKey': 'official-key', 'HitNum': 30, 'HitStreakNum': 8})]
        for method, data in cases:
            with self.subTest(method=method, data=data), self.assertRaises(gold.GoldenEggError):
                http.request(method, data)

    def test_discovery_uses_only_the_actual_official_floor_link(self):
        from urllib.parse import urlencode
        url = 'https://y.qq.com/m/red_packet_rain_2304/index.html?' + urlencode({'rainkey': 'public-key'})
        client = SimpleNamespace(_medal_call=lambda *args: (0, {'Floors': [{'Link': url}]}))
        self.assertEqual(rain.discover(client), 'public-key')
        client._medal_call = lambda *args: (0, {'Floors': [{'Link': url.replace('y.qq.com', 'other.invalid')}]})
        self.assertIsNone(rain.discover(client))

    def test_runner_requires_pinned_code_and_has_no_browser_dependency(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'unknown.js'
            source.write_text('throw new Error("untrusted")', 'utf-8')
            with self.assertRaises(gold.GoldenEggError):
                rain._run_rules('node', source, 'check')

    def test_reward_requires_coin_type_and_counts_real_server_grants(self):
        self.assertEqual(rain._award_amount(award(5)), 5)
        self.assertEqual(rain._award_amount({'Code': 0, 'PrizeInfos': '{"results":[]}'}), 0)
        for bad in ({'Code': 20555}, {'Code': 0, 'PrizeInfos': '{}'}):
            with self.assertRaises(gold.GoldenEggError):
                rain._award_amount(bad)


class CoreTests(unittest.TestCase):
    def execute(self, response, *, automatic=True, cookie='offline'):
        from modules.qq_tasks import core
        config = {**core.DEFAULT_MUSIC, 'cookie': cookie, 'auto_all_free': automatic,
                  'sign_enable': False, 'moneytree_enable': False, 'medal_enable': False,
                  'card_pool_enable': False, 'lottery_enable': False, 'family_enable': False,
                  'redpack_enable': False}
        saved = deepcopy(config)
        task = core.Task()
        with (patch.object(task, '_run_redpacket_rain', return_value=response) as action,
              patch.object(task, '_run_golden_egg', return_value={'state': 'already_signed'}),
              patch.object(task, '_run_luckgod', return_value={'state': 'completed'}),
              patch.object(core, 'load_state', return_value={}), patch.object(core, 'save_state')):
            task._run_locked(config)
        self.assertEqual(config, saved)
        return task, action

    def test_all_free_counts_only_verified_rounds_and_keeps_medal_separate(self):
        task, action = self.execute({'state': 'quota_exhausted', 'played': 6,
                                    'reward': 60, 'actions': [{'verified': True}] * 6})
        action.assert_called_once_with('offline')
        self.assertEqual(task.summary['done'], 6)
        self.assertEqual(task.summary['fail'], 0)
        self.assertNotIn('medal', task.summary)

    def test_pending_credit_is_one_failure_and_preserves_earlier_verified_reward(self):
        task, _ = self.execute({'state': 'unconfirmed', 'played': 1, 'reward': 10,
            'pending_coin_increase': 10, 'actions': [{'verified': True}, {'verified': False}]})
        self.assertEqual(task.summary['done'], 1)
        self.assertEqual(task.summary['fail'], 1)
        self.assertEqual(task.summary['redpacket_rain']['reward'], 10)

    def test_prior_credit_reconciliation_is_counted_without_claiming_a_new_game(self):
        task, _ = self.execute({'state': 'quota_exhausted', 'played': 0, 'reward': 0,
            'actions': [], 'reconciled': [{'verified': True, 'reward': 15}]})
        self.assertEqual(task.summary['done'], 1)
        self.assertTrue(any('补核验' in row['m'] for row in task.logs))

    def test_manual_mode_or_missing_cookie_never_runs_this_activity(self):
        for automatic, cookie in ((False, 'offline'), (True, ''), (False, '')):
            with self.subTest(automatic=automatic, cookie=cookie):
                task, action = self.execute({}, automatic=automatic, cookie=cookie)
                action.assert_not_called()
                self.assertNotIn('redpacket_rain', task.summary)

    def test_wrapper_reuses_the_selected_account_and_sanitizes_errors(self):
        from modules.qq_tasks import core
        client = object()
        with (patch.object(core, 'MusicClient', return_value=client) as constructor,
              patch.object(rain, 'perform_free_tasks', return_value={'state': 'quota_exhausted'}) as perform):
            result = core.Task()._run_redpacket_rain('offline')
        constructor.assert_called_once_with('offline')
        perform.assert_called_once_with(client)
        self.assertEqual(result['state'], 'quota_exhausted')
        with (patch.object(core, 'MusicClient'), patch.object(rain, 'perform_free_tasks',
                side_effect=gold.GoldenEggError('PRIVATE'))):
            result = core.Task()._run_redpacket_rain('offline')
        self.assertEqual(result['state'], 'error')
        self.assertNotIn('PRIVATE', str(result))


if __name__ == '__main__':
    unittest.main()
