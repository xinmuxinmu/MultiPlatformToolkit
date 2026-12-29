"""迎财神离线契约、真实免费次数、独立余额核验和未知结果防重放。"""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from modules.qq_tasks import golden_egg as gold, luckgod as game
from test_qq_golden_egg import RecordingOpener, session

NOW = 1798546265
COIN = {'id': 'PR-Cloud-offline', 'qua': '18', 'name': '金币', 'rType': 0,
        'pType': '128', 'price': 0}


def reward(amount):
    return {**COIN, 'qua': str(amount)}


def info(free=3, signed=False, score=0, **changes):
    return {'ts': str(NOW), 'refreshTs': '1798560000', 'dayId': 20816,
            'weekId': 2974, 'freeCnt': free, 'adCnt': 30, 'abShow': 3, 'guideOver': True,
            'signStatus': {'today': signed, 'day': int(signed),
                           'todayEndTs': '1798560000'},
            'curTask': {'tid': 1, 'targetScore': '100', 'curScore': str(score),
                        'complete': False, 'maxTid': 13},
            'rules': [{'result': 'DDD', 'qua': 1}],
            'signRewardList': [{'day': n, 'score': '0', 'freeCnt': '0',
                                'rewards': [reward(18)]} for n in range(1, 8)], **changes}


class FakeHTTP:
    ordinary_body = game.LuckGodHTTP.ordinary_body

    def __init__(self, *, signed=False, free=3):
        self.session = {'openid': 'PRIVATE-OPENID'}
        self.current = info(free, signed)
        self.balance = 437
        self.calls = []
        self.fail = None
        self.bad_response = None
        self.info_error = False
        self.draw_prize = 0
        self.draw_outcome = 'ABC'
        self.free_bonus = 0
        self.delay = 0
        self.pending = None
        self.before_write = None
        self.now = NOW

    def request(self, path, data):
        method = path.removeprefix(game.API)
        self.calls.append(method)
        if method == 'Info':
            if self.info_error and self.writes():
                raise TimeoutError('PRIVATE')
            return deepcopy(self.current)
        if self.before_write:
            self.before_write()
        if method == 'SignIn':
            self.current['signStatus'].update(today=True, day=1)
            self.balance += 18
            response = {'day': 1, 'completeTasks': [], 'needUpd': False}
        elif method == 'Lottery':
            self.current['freeCnt'] += self.free_bonus - int(self.current['guideOver'])
            self.current['guideOver'] = True
            self.current['curTask']['curScore'] = str(int(self.current['curTask']['curScore']) + 1)
            self.balance += self.draw_prize
            response = {key: self.current[key] for key in
                        ('ts', 'weekId', 'dayId', 'adCnt', 'freeCnt', 'curTask')}
            response.update(result=self.draw_outcome, score='1', completeTasks=[],
                            rewards=[reward(self.draw_prize)] if self.draw_prize else [])
        else:
            raise AssertionError('unexpected endpoint')
        if self.fail == method:
            raise TimeoutError('PRIVATE')
        return deepcopy(self.bad_response if self.bad_response is not None else response)

    def coins(self):
        if self.pending is not None and self.delay:
            self.delay -= 1
            return self.pending
        return self.balance

    def writes(self):
        return [method for method in self.calls if method != 'Info']

    def run(self, directory, **kwargs):
        return game.run_free(self, self.coins, game.Journal(12345, directory),
                             clock=lambda: self.now, sleep=lambda seconds: None, **kwargs)


class FlowTests(unittest.TestCase):
    def run_http(self, http=None, **kwargs):
        http = http or FakeHTTP()
        with tempfile.TemporaryDirectory() as directory:
            result = http.run(directory, **kwargs)
        self.assertNotIn('PRIVATE', str(result))
        return http, result

    def test_signin_then_all_three_free_draws(self):
        http, result = self.run_http()
        self.assertEqual(result['state'], 'completed')
        self.assertTrue(result['verified'])
        self.assertEqual((result['signed'], result['draws'], result['reward']), (1, 3, 18))
        self.assertEqual(result['last_balance'], 455)
        self.assertEqual(http.writes(), ['SignIn', 'Lottery', 'Lottery', 'Lottery'])
        self.assertEqual(result['last_confirmed']['freeCnt'], 0)

    def test_ad_quota_does_not_enable_any_draw_when_free_is_zero(self):
        http, result = self.run_http(FakeHTTP(signed=True, free=0))
        self.assertEqual(result['state'], 'completed')
        self.assertEqual(http.writes(), [])
        self.assertEqual(result['draws'], 0)

    def test_one_draw_validation_batch_does_not_use_remaining_quota(self):
        http, result = self.run_http(FakeHTTP(signed=True), max_draws=1)
        self.assertEqual(result['state'], 'batch_limit')
        self.assertEqual(result['draws'], 1)
        self.assertEqual(result['last_confirmed']['freeCnt'], 2)

    def test_server_tutorial_turn_does_not_consume_the_three_owned_free_draws(self):
        http = FakeHTTP(signed=True)
        http.current['guideOver'] = False
        _, result = self.run_http(http)
        self.assertTrue(result['verified'])
        self.assertEqual(result['draws'], 4)
        self.assertEqual(result['actions'][0]['readback']['after']['freeCnt'], 3)
        self.assertEqual(result['last_confirmed']['freeCnt'], 0)

    def test_positive_draw_reward_requires_exact_balance_readback(self):
        http = FakeHTTP(signed=True, free=1)
        http.draw_prize = 100
        _, result = self.run_http(http)
        self.assertEqual(result['reward'], 100)
        self.assertEqual(result['last_balance'], 537)
        self.assertTrue(result['verified'])

    def test_unknown_write_blocks_a_second_session_and_preserves_real_balance(self):
        for method in ('SignIn', 'Lottery'):
            with self.subTest(method=method), tempfile.TemporaryDirectory() as directory:
                http = FakeHTTP(signed=method == 'Lottery')
                http.fail = method
                result = http.run(directory)
                self.assertEqual(result['state'], 'unconfirmed')
                self.assertEqual(len(http.writes()), 1)
                retry = http.run(directory)
                self.assertEqual(retry['state'], 'previous_submission')
                self.assertEqual(len(http.writes()), 1)
                self.assertEqual(result['last_balance'], http.balance)

    def test_malformed_response_still_queries_task_and_balance(self):
        for response in ({}, {'completeTasks': []}, {'day': 2, 'completeTasks': []}):
            with self.subTest(response=response):
                http = FakeHTTP()
                http.bad_response = response
                _, result = self.run_http(http)
                self.assertEqual(result['state'], 'unconfirmed')
                self.assertEqual(result['last_balance'], 455)
                self.assertTrue(result['latest']['signed'])
                self.assertEqual(http.writes(), ['SignIn'])

    def test_info_failure_does_not_skip_independent_balance(self):
        http = FakeHTTP()
        http.info_error = True
        _, result = self.run_http(http)
        self.assertEqual(result['state'], 'unconfirmed')
        self.assertEqual(result['last_balance'], 455)
        self.assertEqual(result['signed'], 0)

    def test_invalid_eligibility_never_submits(self):
        for changes in ({'freeCnt': True}, {'ts': str(NOW - 301)},
                        {'refreshTs': str(NOW)}, {'adCnt': '-1'}, {'dayId': None}):
            with self.subTest(changes=changes):
                http = FakeHTTP()
                http.current.update(changes)
                _, result = self.run_http(http)
                self.assertEqual(result['state'], 'unsupported')
                self.assertEqual(http.writes(), [])

    def test_unknown_signin_asset_and_score_chain_do_not_block_owned_free_draws(self):
        for key, value in (('score', '5'), ('rewards', [{**COIN, 'name': '付费币'}])):
            http = FakeHTTP()
            http.current['signRewardList'][0][key] = value
            _, result = self.run_http(http)
            self.assertEqual(result['state'], 'partial')
            self.assertEqual(http.writes(), ['Lottery'] * 3)
            self.assertEqual(result['draws'], 3)
            self.assertEqual(result['signed'], 0)
            self.assertEqual(result['pending'], ['ordinary_signin_reward_chain_unverified'])

    def test_server_day_and_quota_mismatch_stop_remaining_draws(self):
        for key, value in (('freeCnt', 3), ('dayId', 20817), ('adCnt', 29)):
            http = FakeHTTP(signed=True)
            original = http.request
            def request(path, data):
                response = original(path, data)
                if path.endswith('/Lottery'):
                    http.current[key] = value
                return response
            http.request = request
            _, result = self.run_http(http)
            self.assertEqual(result['state'], 'unconfirmed')
            self.assertEqual(http.writes(), ['Lottery'])

    def test_verified_earlier_rewards_survive_later_failure(self):
        http = FakeHTTP()
        http.fail = 'Lottery'
        _, result = self.run_http(http)
        self.assertEqual((result['signed'], result['reward']), (1, 18))
        self.assertEqual(result['state'], 'unconfirmed')
        self.assertEqual(http.writes(), ['SignIn', 'Lottery'])

    def test_delayed_coin_credit_only_retries_getters(self):
        http = FakeHTTP()
        calls = []
        def coins():
            calls.append(1)
            return 437 if len(calls) <= 2 else http.balance
        with tempfile.TemporaryDirectory() as directory:
            result = game.run_free(http, coins, game.Journal(12345, directory),
                clock=lambda: NOW, sleep=lambda seconds: None, max_draws=0)
        self.assertTrue(result['verified'])
        self.assertEqual(http.writes(), ['SignIn'])
        self.assertEqual(len(calls), 3)

    def test_unchanged_balance_for_positive_reward_is_unconfirmed(self):
        http = FakeHTTP()
        with tempfile.TemporaryDirectory() as directory:
            result = game.run_free(http, lambda: 437, game.Journal(12345, directory),
                clock=lambda: NOW, sleep=lambda seconds: None)
        self.assertEqual(result['state'], 'unconfirmed')
        self.assertEqual(http.writes(), ['SignIn'])

    def test_signin_marker_and_draw_markers_are_distinct_and_private(self):
        http = FakeHTTP()
        with tempfile.TemporaryDirectory() as directory:
            result = http.run(directory)
            markers = list(Path(directory).rglob('*.json'))
            self.assertEqual(len(markers), 4)
            for path in markers:
                self.assertTrue(json.loads(path.read_text())['confirmed'])
                self.assertNotIn('12345', str(path.relative_to(directory)))
                self.assertNotIn('PRIVATE', path.read_text())
            self.assertEqual(list(Path(directory).rglob('*.lock')), [])
        self.assertTrue(result['verified'])

    def test_other_account_and_server_day_have_separate_journals(self):
        with tempfile.TemporaryDirectory() as directory:
            before = game._info(info(), lambda: NOW)
            journal = game.Journal(12345, directory)
            self.assertIsNotNone(journal.reserve(before, 'SignIn'))
            self.assertIsNone(game.Journal(12345, directory).reserve(before, 'Lottery'))
            other = game.Journal(67890, directory)
            self.assertIsNotNone(other.reserve(before, 'SignIn'))
            other.close()
            journal.close()
            self.assertIsNone(journal.reserve(before, 'Lottery'))
            journal.close()
            self.assertIsNotNone(journal.reserve({**before, 'dayId': 20817}, 'SignIn'))
            journal.close()

    def test_boundary_after_reservation_cannot_submit(self):
        http = FakeHTTP()
        with tempfile.TemporaryDirectory() as directory:
            journal = game.Journal(12345, directory)
            reserve = journal.reserve
            def crossing(before, kind):
                marker = reserve(before, kind)
                http.now = int(http.current['refreshTs'])
                return marker
            journal.reserve = crossing
            result = game.run_free(http, http.coins, journal, clock=lambda: http.now,
                                    sleep=lambda seconds: None)
        self.assertFalse(result['changed'])
        self.assertEqual(http.writes(), [])


class JournalWriteTests(unittest.TestCase):
    def test_transient_windows_replace_denial_retries_local_write_only(self):
        for method in ('confirm', 'write_evidence'):
            with self.subTest(method=method), tempfile.TemporaryDirectory() as directory:
                before = game._info(info(), lambda: NOW)
                journal = game.Journal(12345, directory)
                marker = journal.reserve(before, 'Lottery')
                original = Path.replace
                calls = []
                def replace(path, target):
                    calls.append(1)
                    if len(calls) == 1:
                        exc = PermissionError('temporary_local_file_lock')
                        exc.winerror = 5
                        raise exc
                    return original(path, target)
                with (patch.object(Path, 'replace', replace),
                      patch.object(game.time, 'sleep') as sleep):
                    getattr(journal, method)(marker, 'Lottery', evidence={'settled': True})
                record = json.loads(marker.read_text())
                self.assertEqual(record['confirmed'], method == 'confirm')
                self.assertEqual(record['evidence'], {'settled': True})
                self.assertEqual(len(calls), 2)
                sleep.assert_called_once_with(0.025)
                journal.close()

    def test_persistent_windows_denial_preserves_pending_marker_and_blocks_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            before = game._info(info(), lambda: NOW)
            journal = game.Journal(12345, directory)
            marker = journal.reserve(before, 'Lottery')
            exc = PermissionError('persistent_local_file_lock')
            exc.winerror = 32
            with (patch.object(Path, 'replace', side_effect=exc) as replace,
                  patch.object(game.time, 'sleep') as sleep, self.assertRaises(PermissionError)):
                journal.confirm(marker, 'Lottery')
            self.assertEqual(replace.call_count, 5)
            self.assertEqual(sleep.call_count, 4)
            self.assertFalse(json.loads(marker.read_text())['confirmed'])
            self.assertIsNone(journal.reserve(before, 'Lottery'))
            journal.close()

    def test_other_permission_errors_fail_without_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            before = game._info(info(), lambda: NOW)
            journal = game.Journal(12345, directory)
            marker = journal.reserve(before, 'Lottery')
            with (patch.object(Path, 'replace', side_effect=PermissionError('denied')) as replace,
                  patch.object(game.time, 'sleep') as sleep, self.assertRaises(PermissionError)):
                journal.confirm(marker, 'Lottery')
            replace.assert_called_once()
            sleep.assert_not_called()
            self.assertFalse(json.loads(marker.read_text())['confirmed'])
            journal.close()


class TransportTests(unittest.TestCase):
    def make(self, responses):
        opener = RecordingOpener([session(), *responses])
        self.enterContext(patch.object(gold.urllib.request, 'build_opener', return_value=opener))
        return game.LuckGodHTTP('PRIVATE-COOKIE', clock=lambda: NOW), opener

    def test_fixed_app_and_referer_with_unchanged_existing_transport(self):
        http, opener = self.make([info()])
        http.request(game.API + 'Info', {})
        self.assertEqual(json.loads(opener.requests[0].data)['appid'], '30000025')
        self.assertEqual(opener.requests[1].get_header('X-gopen-app-id'), '30000025')
        self.assertEqual(opener.requests[1].get_header('Referer'), game.LuckGodHTTP.REFERER)
        self.assertEqual(gold._APP_ID, '30000038')
        self.assertNotIn('PRIVATE', repr(http.ordinary_body('SignIn')) .replace('PRIVATE-OPENID', ''))

    def test_ad_paid_settlement_and_unverified_methods_cannot_be_sent(self):
        http, opener = self.make([])
        for method in ('Settle', 'DayTaskGet', 'TempDelGuide', 'AdvertReport', 'SignIn', 'Lottery'):
            with self.subTest(method=method), self.assertRaises(gold.GoldenEggError):
                http.request(game.API + method, {})
        for update in ({'signType': 2}, {'signType': True}, {'adToken': 'fake'},
                       {'adPosId': '30204501'}, {'extra': 1}):
            with self.subTest(update=update), self.assertRaises(gold.GoldenEggError):
                http.request(game.API + 'SignIn', {**http.ordinary_body('SignIn'), **update})
        self.assertEqual(len(opener.requests), 1)

    def test_exact_empty_metadata_and_real_session_uuid_only(self):
        http, opener = self.make([{}])
        http.request(game.API + 'Lottery', http.ordinary_body('Lottery'))
        body = json.loads(opener.requests[1].data)
        self.assertEqual(body['adToken'], '')
        self.assertEqual(body['adPosId'], '30204501')
        self.assertEqual(body['device']['uuid'], http.session['openid'])
        self.assertEqual(body['device']['mobileFlag'], 0)
        for key, value in body['device'].items():
            if key not in ('mobileFlag', 'uuid'):
                self.assertEqual(value, '')

    def test_live_signin_tutorial_bonus_draw_and_multi_task_reward_shapes(self):
        current = info(guideOver=False)
        current['curTask'].update(targetScore='15')
        responses = [deepcopy(current)]
        current['signStatus'].update(today=True, day=1)
        responses += [{'day': 1, 'completeTasks': [], 'needUpd': False},
                      deepcopy(current), deepcopy(current)]
        for outcome, score, free, tid, target, progress, prizes in (
                ('ABC', 9, 3, 1, 15, 9, []), ('BGF', 3, 2, 1, 15, 12, []),
                ('ADG', 1, 1, 1, 15, 13, []), ('DDD', 0, 1, 1, 15, 13, []),
                ('CCC', 100, 0, 3, 120, 48, [100, 200])):
            current.update(freeCnt=free, guideOver=True)
            current['curTask'].update(tid=tid, targetScore=str(target), curScore=str(progress))
            response = {key: deepcopy(current[key]) for key in
                        ('ts', 'weekId', 'dayId', 'adCnt', 'freeCnt', 'curTask')}
            response.update(result=outcome, score=str(score), rewards=[],
                            completeTasks=[{'rewards': [reward(n)]} for n in prizes])
            responses += [response, deepcopy(current)]
            if free:
                responses.append(deepcopy(current))
        http, opener = self.make(responses)
        balances = iter([437, 455, 455, 455, 455, 455, 755])
        with tempfile.TemporaryDirectory() as directory:
            result = game.run_free(http, lambda: next(balances), game.Journal(12345, directory),
                                   clock=lambda: NOW, sleep=lambda seconds: None)
            self.assertEqual(len(list(Path(directory).rglob('*.json'))), 6)
        self.assertEqual(result['state'], 'completed')
        self.assertTrue(result['verified'])
        self.assertEqual((result['signed'], result['draws'], result['reward']), (1, 5, 318))
        self.assertEqual(result['last_balance'], 755)
        methods = [request.full_url.split('?')[0].rsplit('/', 1)[-1] for request in opener.requests]
        self.assertEqual(methods.count('SignIn'), 1)
        self.assertEqual(methods.count('Lottery'), 5)


class CoreTests(unittest.TestCase):
    def execute(self, response, *, automatic=True, cookie='offline'):
        from modules.qq_tasks import core
        config = {**core.DEFAULT_MUSIC, 'cookie': cookie, 'auto_all_free': automatic,
                  'sign_enable': False, 'moneytree_enable': False, 'medal_enable': False,
                  'card_pool_enable': False, 'lottery_enable': False, 'family_enable': False,
                  'redpack_enable': False}
        saved = deepcopy(config)
        task = core.Task()
        with (patch.object(task, '_run_luckgod', return_value=response) as action,
              patch.object(task, '_run_redpacket_rain', return_value={'state': 'quota_exhausted'}),
              patch.object(task, '_run_golden_egg', return_value={'state': 'already_signed'}),
              patch.object(core, 'load_state', return_value={}), patch.object(core, 'save_state')):
            task._run_locked(config)
        self.assertEqual(config, saved)
        return task, action

    def test_free_entry_counts_only_verified_actions_separately_from_medal(self):
        task, action = self.execute({'state': 'completed', 'signed': 1, 'draws': 5,
            'reward': 318, 'actions': [{'verified': True}] * 6})
        action.assert_called_once_with('offline')
        self.assertEqual(task.summary['done'], 6)
        self.assertEqual(task.summary['fail'], 0)
        self.assertNotIn('medal', task.summary)

    def test_partial_confirmed_reward_is_kept_when_next_action_is_unknown(self):
        task, _ = self.execute({'state': 'unconfirmed', 'signed': 1, 'draws': 0,
            'reward': 18, 'actions': [{'verified': True}, {'verified': False}]})
        self.assertEqual(task.summary['done'], 1)
        self.assertEqual(task.summary['fail'], 1)
        self.assertEqual(task.summary['luckgod']['reward'], 18)

    def test_manual_mode_or_missing_cookie_never_dispatched(self):
        for automatic, cookie in ((False, 'offline'), (True, ''), (False, '')):
            with self.subTest(automatic=automatic, cookie=cookie):
                task, action = self.execute({}, automatic=automatic, cookie=cookie)
                action.assert_not_called()
                self.assertNotIn('luckgod', task.summary)

    def test_wrapper_uses_selected_client_and_sanitizes_errors(self):
        from modules.qq_tasks import core
        client = object()
        with (patch.object(core, 'MusicClient', return_value=client) as constructor,
              patch.object(game, 'perform_free_tasks', return_value={'state': 'completed'}) as perform):
            result = core.Task()._run_luckgod('offline')
        constructor.assert_called_once_with('offline')
        perform.assert_called_once_with(client)
        self.assertEqual(result['state'], 'completed')
        with (patch.object(core, 'MusicClient'), patch.object(game, 'perform_free_tasks',
                side_effect=gold.GoldenEggError('PRIVATE'))):
            result = core.Task()._run_luckgod('offline')
        self.assertEqual(result['state'], 'error')
        self.assertNotIn('PRIVATE', str(result))


if __name__ == '__main__':
    unittest.main()
