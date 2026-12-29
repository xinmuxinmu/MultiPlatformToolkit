"""Offline collection claims use exact identity, status and draw-balance reads."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from modules.qq_tasks import card_collect as collect, card_tasks, core, free_status


def reward(kind=6, step=1, status=2, draws=2, threshold=10):
    return {'TaskType': kind, 'Step': step, 'Status': status, 'Progress': threshold,
            'RewardInfo': {'Num': draws, 'Url': 'PRIVATE-REWARD-URL'}}


def snapshot(rows=None):
    return {'Progress': 64, 'Total': 64, 'TaskList': [] if rows is None else rows,
            'singerMid': 'PRIVATE-SINGER', 'medalID': 'PRIVATE-MEDAL'}


class Client:
    uin = '12345'
    def __init__(self, rows=None):
        self.state = snapshot(deepcopy(rows or []))
        self.balance = 642
        self.calls = []
        self.claims = 0
        self.on_claim = None
        self.fail_after = False
        self.home_override = None

    def _medal_call(self, module, method, params):
        self.calls.append((module, method, dict(params)))
        if method == 'GetCollectTaskList':
            if self.fail_after and self.claims:
                raise TimeoutError('PRIVATE-READ')
            return 0, deepcopy(self.state)
        if method == 'GetCardHomepage':
            if self.home_override is not None:
                return 0, self.home_override
            return 0, {'SVipPoolInfo': {'SVipPool': False, 'SinglePrice': 0, 'TenPrice': 0},
                       'StatusInfo': {'Status': 0}, 'RemainDraws': self.balance}
        if method == 'GetCollectTaskReward':
            self.claims += 1
            if self.on_claim:
                return self.on_claim(self, params)
            target = next(row for row in self.state['TaskList']
                          if row['TaskType'] == params['TaskType'] and row['Step'] == params['Step'])
            assert target['Status'] == 2
            target['Status'] = 3
            self.balance += target['RewardInfo']['Num']
            return 0, {'Status': 3}
        raise AssertionError(method)


class CollectTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def run_claims(self, client, pool='123-1'):
        return collect.claim_available(client, pool, journal_dir=self.temp.name)

    def test_empty_list_is_verified_without_home_or_write_requests(self):
        client = Client()
        result = self.run_claims(client)
        self.assertTrue(result['ok'])
        self.assertEqual(result['claimed'], [])
        self.assertFalse(result['changed'])
        self.assertFalse(result['reward_verified'])
        self.assertEqual([call[1] for call in client.calls], ['GetCollectTaskList'])

    def test_claim_request_and_independent_status_and_balance(self):
        client = Client([reward()])
        result = self.run_claims(client)
        self.assertEqual((len(result['claimed']), result['reward'], result['balance_after']), (1, 2, 644))
        self.assertTrue(result['reward_verified'])
        self.assertEqual([call[1] for call in client.calls],
                         ['GetCollectTaskList', 'GetCardHomepage', 'GetCollectTaskReward',
                          'GetCollectTaskList', 'GetCardHomepage'])
        self.assertEqual(client.calls[2], (collect._SERVICE, 'GetCollectTaskReward',
                         {'GroupKeyType': 1, 'GroupKey': '123-1', 'TaskType': 6, 'Step': 1}))
        self.assertNotIn('PRIVATE', str(result))
        text = ''.join(path.read_text() for path in Path(self.temp.name).glob('*.json'))
        self.assertNotIn('12345', text)
        self.assertNotIn('PRIVATE', text)

    def test_all_currently_available_rewards_are_claimed(self):
        client = Client([reward(step=1, draws=2), reward(step=2, draws=5)])
        result = self.run_claims(client)
        self.assertEqual((len(result['claimed']), result['reward'], result['balance_after']), (2, 7, 649))
        self.assertEqual(result['after']['claimable'], 0)

    def test_unlocked_free_reward_is_processed_after_readback(self):
        client = Client([reward()])
        def on_claim(c, params):
            target = next(r for r in c.state['TaskList'] if r['Step'] == params['Step'])
            target['Status'] = 3
            c.balance += target['RewardInfo']['Num']
            if params['Step'] == 1:
                c.state['TaskList'].append(reward(step=2, draws=3))
            return 0, {}
        client.on_claim = on_claim
        result = self.run_claims(client)
        self.assertEqual((client.claims, result['reward']), (2, 5))

    def test_locked_completed_and_other_reward_types_are_not_submitted(self):
        rows = [reward(step=1, status=1), reward(step=2, status=3)]
        rows += [reward(kind=kind, step=kind+2) for kind in (1, 2, 3, 4, 5, 7, 99)]
        client = Client(rows)
        result = self.run_claims(client)
        self.assertEqual(client.claims, 0)
        self.assertEqual(result['after']['unsupported_claimable'], 7)
        self.assertEqual(result['after']['unknown'], 1)

    def test_invalid_candidates_remain_unknown_without_claiming(self):
        cases = [reward(draws=True), reward(draws='2'), reward(draws=0), reward(draws=1000001),
                 reward(step=True), reward(status=True), reward(status=4), reward(status=5),
                 reward(threshold=65),
                 {'TaskType': 6, 'Step': 1, 'Status': 2}, None,
                 {**reward(), 'RewardInfo': None}]
        for row in cases:
            with self.subTest(row=row):
                client = Client([row])
                result = self.run_claims(client)
                self.assertEqual(client.claims, 0)
                self.assertFalse(result['after']['verified'])
                self.assertEqual(result['after']['unclaimed'], 1)

    def test_bad_collection_shape_or_duplicate_identity_prevents_writes(self):
        for data in (None, {}, {'Progress': True, 'Total': 64, 'TaskList': []},
                     {'Progress': 65, 'Total': 64, 'TaskList': []},
                     {'Progress': 64, 'Total': 64, 'TaskList': None}, snapshot([reward(), reward()])):
            with self.subTest(data=data):
                with self.assertRaises(collect.CollectError):
                    collect.parse_status(data)

    def test_paid_or_unknown_home_is_checked_before_reserving_or_claiming(self):
        for home in ({}, {'SVipPoolInfo': {'SVipPool': True}, 'RemainDraws': 20}):
            with self.subTest(home=home):
                client = Client([reward()])
                client.home_override = home
                with self.assertRaises(card_tasks.CardTaskError):
                    self.run_claims(client)
                self.assertEqual(client.claims, 0)
                self.assertEqual(list(Path(self.temp.name).glob('*.json')), [])

    def test_account_binding_is_required_for_writes(self):
        client = Client([reward()])
        client.uin = 'unknown'
        result = self.run_claims(client)
        self.assertFalse(result['ok'])
        self.assertEqual(client.claims, 0)

    def test_code_zero_without_progress_or_asset_change_is_not_success(self):
        client = Client([reward()])
        client.on_claim = lambda c, p: (0, {})
        result = self.run_claims(client)
        self.assertFalse(result['ok'])
        self.assertEqual((result['claimed'], result['pending']), ([], 1))
        self.assertFalse(result['reward_verified'])

    def test_status_alone_and_incorrect_balance_delta_are_not_reward_confirmation(self):
        for delta in (0, 1, 3):
            with self.subTest(delta=delta), tempfile.TemporaryDirectory() as directory:
                client = Client([reward()])
                def status_only(c, params):
                    c.state['TaskList'][0]['Status'] = 3
                    c.balance += delta
                    return 0, {}
                client.on_claim = status_only
                result = collect.claim_available(client, '123-1', journal_dir=directory)
                self.assertEqual(result['claimed'], [])
                self.assertEqual(result['pending'], 1)
                self.assertFalse(result['reward_verified'])

    def test_asset_change_without_same_task_status_is_not_confirmation(self):
        client = Client([reward()])
        def assets_only(c, p):
            c.balance += 2
            return 0, {}
        client.on_claim = assets_only
        self.assertEqual(self.run_claims(client)['claimed'], [])

    def test_missing_or_changed_reward_identity_stops_further_claims(self):
        for mutation in ('step', 'draws', 'threshold', 'missing'):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as directory:
                client = Client([reward(), reward(step=2)])
                def changed(c, p):
                    row = c.state['TaskList'][0]
                    row['Status'] = 3
                    c.balance += 2
                    if mutation == 'missing': c.state['TaskList'].pop(0)
                    elif mutation == 'draws': row['RewardInfo']['Num'] = 3
                    elif mutation == 'step': row['Step'] = 3
                    else: row['Progress'] = 11
                    return 0, {}
                client.on_claim = changed
                result = collect.claim_available(client, '123-1', journal_dir=directory)
                self.assertEqual((client.claims, len(result['claimed'])), (1, 0))

    def test_timeout_is_sanitized_and_reserved_across_restarts(self):
        client = Client([reward()])
        def timeout(c, p): raise TimeoutError('PRIVATE-URL')
        client.on_claim = timeout
        first = self.run_claims(client)
        second = self.run_claims(Client([reward()]))
        self.assertFalse(first['ok'])
        self.assertFalse(second['ok'])
        self.assertEqual((first['attempted'], second['attempted']), (1, 0))
        self.assertNotIn('PRIVATE', str(first) + str(second))

    def test_service_rejection_is_not_retried(self):
        client = Client([reward()])
        client.on_claim = lambda c, p: (10008, {})
        result = self.run_claims(client)
        self.assertFalse(result['ok'])
        self.assertEqual((client.claims, result['pending']), (1, 1))
        self.assertEqual(result['error_code'], 10008)
        self.assertIn('10008', result['msg'])
        self.assertEqual([c[1] for c in client.calls][-2:], ['GetCollectTaskList', 'GetCardHomepage'])

    def test_readback_failure_preserves_previous_confirmed_reward(self):
        client = Client([reward(), reward(step=2, draws=5)])
        def on_claim(c, p):
            row = next(r for r in c.state['TaskList'] if r['Step'] == p['Step'])
            row['Status'] = 3
            c.balance += row['RewardInfo']['Num']
            if p['Step'] == 2: c.fail_after = True
            return 0, {}
        client.on_claim = on_claim
        result = self.run_claims(client)
        self.assertEqual((len(result['claimed']), result['reward'], result['pending']), (1, 2, 1))
        self.assertEqual(result['balance_after'], 644)
        self.assertFalse(result['ok'])
        self.assertFalse(result['reward_verified'])
        self.assertTrue(result['claimed'][0]['reward_verified'])

    def test_persistent_reservation_is_bound_to_pool_and_account(self):
        for account, pool in (('12345', '123-1'), ('12345', '123-2'), ('54321', '123-1')):
            client = Client([reward()])
            client.uin = account
            self.assertEqual(self.run_claims(client, pool)['attempted'], 1)
        self.assertEqual(len(list(Path(self.temp.name).glob('*.json'))), 3)

    def test_unknown_collection_rows_prevent_all_free_complete(self):
        with (patch.object(card_tasks, '_home', return_value=642),
              patch.object(card_tasks, '_tasks', return_value=[]),
              patch('modules.qq_tasks.blind_box._call', return_value=snapshot([None]))):
            status = free_status.card_pool_status(object(), '123-1', inspect_games=False)
        self.assertFalse(status['all_free_done'])
        self.assertFalse(status['verified'])
        self.assertFalse(status['collect']['verified'])

    def test_core_credits_only_confirmed_rewards_and_keeps_partial_result(self):
        class PoolClient:
            def card_pool_signin(self, pool): return {'already': True}
            def complete_card_pool_visits(self, pool): return {'ok': True}
            def flip_card_challenge(self, pool): return {'ok': True, 'played': 0}
            def match_card_challenge(self, pool): return {'ok': True, 'played': 0}
        confirmed = {'ok': False, 'claimed': [{'draws': 2, 'reward_verified': True}],
                     'pending': 1, 'msg': '部分奖励已确认'}
        snapshot_result = {'free_done': 0, 'free_total': 0, 'free_remaining': 0,
                           'verified': True, 'tasks': [], 'collect': {}, 'errors': []}
        with (patch.object(core, 'MusicClient', return_value=PoolClient()),
              patch.object(core.time, 'sleep'),
              patch('modules.qq_tasks.blind_box.claim_free_card_box', return_value={'ok': True, 'msg': 'zero'}),
              patch.object(collect, 'claim_available', return_value=confirmed),
              patch.object(free_status, 'card_pool_status', return_value=snapshot_result)):
            job = core.Task()
            result = job._run_card_pools('offline', ['123-1'], play_free_games=True)
        self.assertEqual((result['done'], result['fail'], result['pending']), (1, 1, 1))
        self.assertEqual(result['pools'][0]['collect'], confirmed)
        self.assertTrue(any(log['l'] == 'warn' and '部分奖励已确认' in log['m']
                            for log in job.logs))

    def test_disabled_free_mode_does_not_claim_collection_rewards(self):
        class PoolClient:
            def card_pool_signin(self, pool): return {'already': True}
        with (patch.object(core, 'MusicClient', return_value=PoolClient()),
              patch.object(core.time, 'sleep'), patch.object(collect, 'claim_available') as claim):
            core.Task()._run_card_pools('offline', ['123-1'], play_free_games=False)
        claim.assert_not_called()


if __name__ == '__main__':
    unittest.main()
