"""Offline earned-reward gates and independent electric balance verification."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from modules.qq_tasks import core, promotion_rewards as rewards

ENTRY = {'type': 'mp_reward_light',
         'url': 'https://y.qq.com/tmead/promotion/h5/fans-medal?singerId=456'}


def task(kind=1, status=1, amount=5):
    return {'task_type': kind, 'progress_status': status, 'edition': '20261229',
            'extra': {'round': 1}, 'nodes': [],
            'reward': {'reward_id': 100001, 'reward_num': amount}}


class Server:
    def __init__(self, rows=None):
        self.rows = [task()] if rows is None else rows
        self.balance = 0
        self.calls = []
        self.mode = ''
        self.delta = None

    def call(self, client, method, params):
        self.calls.append((method, deepcopy(params)))
        if method == 'GetUserElectricTasks':
            if self.mode == 'readback_error' and any(c[0] == 'ClaimReward' for c in self.calls):
                raise rewards.Error('PRIVATE', error_source='transport')
            return {'tasks': deepcopy(self.rows), 'private': 'PRIVATE'}
        if method == 'GetUserElectricValue':
            return {'curr_ev': self.balance}
        if method == 'ClaimReward':
            if self.mode == 'rejected':
                raise rewards.Error('PRIVATE', error_source='business', error_code=200004)
            row = next(row for row in self.rows if row['task_type'] == params['task_type'])
            node = next(n for n in row['nodes'] if n['node_id'] == params['node_id']) if row['task_type'] == 2 else row
            node['progress_status'] = 3
            amount = node['reward']['reward_num'] or 33
            self.balance += amount if self.delta is None else self.delta
            if self.mode == 'lost_response':
                raise rewards.Error('PRIVATE', error_source='transport')
            if self.mode == 'round_changed':
                row['extra']['round'] += 1
            return {'reward': {'reward_id': 100001, 'reward_num': amount}, 'token': 'PRIVATE'}
        raise AssertionError(method)

    def writes(self):
        return [params for name, params in self.calls if name == 'ClaimReward']


class RewardTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.client = SimpleNamespace(uin='123', cookie='PRIVATE-COOKIE')

    def run_rewards(self, server, *, client=None):
        with patch.object(rewards, '_call', side_effect=server.call):
            return rewards.claim_earned_rewards(client or self.client, '123', ENTRY,
                                                journal_dir=self.directory.name)

    def test_unfinished_never_claims_or_reports_an_action(self):
        server = Server([task(1), task(3, amount=0), task(8)])
        result = self.run_rewards(server)
        self.assertEqual((result['attempted'], result['claimable']), (0, 0))
        self.assertFalse(result['ad_performed'])
        self.assertFalse(result['medal_verified'])
        self.assertFalse(result['reward_verified'])
        self.assertEqual(server.writes(), [])
        self.assertEqual(list(Path(self.directory.name).iterdir()), [])

    def test_earned_sign_claim_requires_state_and_balance(self):
        server = Server([task(status=2)])
        result = self.run_rewards(server)
        self.assertEqual((result['claimed'], result['credited']), (1, 5))
        self.assertTrue(result['reward_verified'])
        self.assertEqual((result['claimable_before'], result['claimable']), (1, 0))
        self.assertFalse(result['medal_verified'])
        self.assertEqual(server.writes(), [{'task_type': 1, 'node_id': 0, 'singer_id': '456'}])
        self.assertNotIn('PRIVATE', str(result))
        self.assertEqual(len(list(Path(self.directory.name).glob('*.json'))), 1)
        self.assertEqual(list(Path(self.directory.name).glob('*.pending')), [])

    def test_video_node_claim_uses_only_earned_node(self):
        parent = task(2)
        parent['nodes'] = [{'node_id': 4, 'progress_status': 2,
                            'reward': {'reward_id': 100001, 'reward_num': 50}},
                           {'node_id': 5, 'progress_status': 1,
                            'reward': {'reward_id': 100001, 'reward_num': 50}}]
        server = Server([parent])
        result = self.run_rewards(server)
        self.assertEqual(result['credited'], 50)
        self.assertEqual([p['node_id'] for p in server.writes()], [4])

    def test_multiple_earned_rewards_are_independently_verified(self):
        server = Server([task(1, status=2), task(3, status=2, amount=0)])
        result = self.run_rewards(server)
        self.assertEqual((result['claimed'], result['credited']), (2, 38))
        self.assertEqual(len(server.writes()), 2)
        self.assertEqual(result['claimable'], 0)

    def test_later_readback_failure_preserves_prior_confirmed_reward(self):
        server = Server([task(1, status=2), task(3, status=2, amount=0)])
        original = server.call
        def call(client, method, params):
            if method == 'ClaimReward' and params['task_type'] == 3:
                server.mode = 'readback_error'
            return original(client, method, params)
        with patch.object(rewards, '_call', side_effect=call):
            result = rewards.claim_earned_rewards(self.client, '123', ENTRY, journal_dir=self.directory.name)
        self.assertEqual(result['credited'], 5)
        self.assertEqual(result['claimed'], 1)
        self.assertFalse(result['reward_verified'])
        self.assertEqual(result['balance_after'], 5)
        self.assertTrue(result['receipts'][0]['reward_verified'])

    def test_blind_reward_is_verified_from_claim_and_balance(self):
        server = Server([task(3, status=2, amount=0)])
        result = self.run_rewards(server)
        self.assertEqual(result['credited'], 33)
        self.assertTrue(result['reward_verified'])

    def test_rejected_write_is_not_retried_even_if_round_changes(self):
        server = Server([task(status=2)])
        server.mode = 'rejected'
        first = self.run_rewards(server)
        server.rows[0]['extra']['round'] += 1
        second = self.run_rewards(server)
        self.assertEqual(first['receipts'][0]['error_code'], 200004)
        self.assertFalse(first['ok'])
        self.assertFalse(second['ok'])
        self.assertEqual(len(server.writes()), 1)
        self.assertEqual(len(list(Path(self.directory.name).glob('*.pending'))), 1)

    def test_wrong_delta_preserves_claim_and_never_verifies_asset(self):
        server = Server([task(status=2)])
        server.delta = 4
        result = self.run_rewards(server)
        self.assertEqual(result['claimed'], 1)
        self.assertEqual(result['balance_after'], 4)
        self.assertEqual(result['credited'], 0)
        self.assertFalse(result['reward_verified'])

    def test_lost_response_preserves_independently_confirmed_claim(self):
        server = Server([task(status=2)])
        server.mode = 'lost_response'
        result = self.run_rewards(server)
        self.assertEqual(result['claimed'], 1)
        self.assertFalse(result['reward_verified'])
        self.assertEqual(result['credited'], 0)
        self.assertNotIn('PRIVATE', str(result))

    def test_readback_failure_retains_pending_marker_and_previous_balance(self):
        server = Server([task(status=2)])
        server.mode = 'readback_error'
        result = self.run_rewards(server)
        self.assertFalse(result['ok'])
        self.assertEqual(result['balance_after'], 0)
        self.assertFalse(result['reward_verified'])
        self.assertEqual(len(list(Path(self.directory.name).glob('*.pending'))), 1)

    def test_changed_round_is_not_attributed_to_original_claim(self):
        server = Server([task(status=2)])
        server.mode = 'round_changed'
        result = self.run_rewards(server)
        self.assertEqual(result['claimed'], 0)
        self.assertFalse(result['reward_verified'])

    def test_duplicate_receipt_blocks_stale_claimable_state(self):
        server = Server([task(status=2)])
        self.run_rewards(server)
        server.rows[0]['progress_status'] = 2
        second = self.run_rewards(server)
        self.assertFalse(second['ok'])
        self.assertEqual(len(server.writes()), 1)

    def test_pending_record_is_account_and_singer_scoped(self):
        server = Server([task(status=2)])
        server.mode = 'rejected'
        self.run_rewards(server)
        self.run_rewards(server, client=SimpleNamespace(uin='999', cookie='PRIVATE-COOKIE'))
        self.assertEqual(len(server.writes()), 2)

    def test_invalid_target_never_calls_transport(self):
        for url in ('https://other.invalid/', ENTRY['url'] + '&singerId=789',
                    ENTRY['url'] + '#fragment', 'http://y.qq.com/tmead/promotion/h5/fans-medal?singerId=456'):
            with self.subTest(url=url), patch.object(rewards, '_call') as call:
                with self.assertRaises(rewards.Error):
                    rewards.claim_earned_rewards(self.client, '123', {'type': 'mp_reward_light', 'url': url})
                call.assert_not_called()

    def test_invalid_task_states_and_duplicate_nodes_are_rejected(self):
        for field, value in (('task_type', True), ('progress_status', True),
                             ('edition', '20260230'), ('nodes', None)):
            row = task(status=2)
            row[field] = value
            with self.subTest(field=field), self.assertRaises(rewards.Error):
                rewards.parse_tasks({'tasks': [row]})
        with self.assertRaises(rewards.Error):
            rewards.parse_tasks({'tasks': [task(), task()]})

    def test_missing_round_and_boolean_reward_do_not_authorize_claim(self):
        for field, value in (('round', None), ('round', True)):
            row = task(status=2)
            row['extra'][field] = value
            self.assertFalse(rewards.parse_tasks({'tasks': [row]})[0]['claimable'])
        row = task(status=2)
        row['reward']['reward_num'] = True
        self.assertFalse(rewards.parse_tasks({'tasks': [row]})[0]['claimable'])

    def test_unverified_claimable_rewards_remain_visible(self):
        row = task(status=2)
        row['extra'] = {}
        server = Server([row])
        result = self.run_rewards(server)
        self.assertEqual((result['claimable'], result['unsupported_claims']), (0, 1))
        self.assertEqual(server.writes(), [])
        self.assertIn('待核对', result['msg'])

    def test_foreign_asset_never_authorizes_electric_claim(self):
        row = task(status=2)
        row['reward']['reward_id'] = 100002
        server = Server([row])
        result = self.run_rewards(server)
        self.assertEqual(result['unsupported_claims'], 1)
        self.assertEqual(server.writes(), [])

    def test_duplicate_or_boolean_node_identity_is_rejected(self):
        row = task(2)
        node = {'node_id': 1, 'progress_status': 2,
                'reward': {'reward_id': 100001, 'reward_num': 50}}
        row['nodes'] = [node, deepcopy(node)]
        with self.assertRaises(rewards.Error):
            rewards.parse_tasks({'tasks': [row]})
        row['nodes'] = [{**node, 'node_id': True}]
        with self.assertRaises(rewards.Error):
            rewards.parse_tasks({'tasks': [row]})

    def test_transport_has_fixed_allowlist_and_preserves_business_error(self):
        with patch.object(rewards.urllib.request, 'build_opener') as build:
            for method in ('ReportElectricTask', 'GetUserElectricTaskByID', 'ParticipateFreeLight', 'Other'):
                with self.assertRaises(rewards.Error):
                    rewards._call(self.client, method, {})
            build.assert_not_called()
        response = Mock()
        response.status = 200
        response.geturl.return_value = rewards._BASE + 'ClaimReward'
        response.read.return_value = b'{"ret_code":200004,"data":null}'
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener = Mock()
        opener.open.return_value = response
        with patch.object(rewards.urllib.request, 'build_opener', return_value=opener):
            with self.assertRaises(rewards.Error) as caught:
                rewards._call(self.client, 'ClaimReward', {'task_type': 1, 'node_id': 0, 'singer_id': '456'})
        self.assertEqual(caught.exception.error_code, 200004)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, rewards._BASE + 'ClaimReward')
        headers = {k.lower(): v for k, v in request.header_items()}
        self.assertIn('x-mp-traceid', headers)
        self.assertNotIn('x-mp-req-signature', headers)
        self.assertEqual(opener.open.call_count, 1)


class IntegrationTests(unittest.TestCase):
    def run_medals(self, *, selected=None, monthly=True):
        class Client:
            def medals(self): return [{'id': '123', 'name': '所选歌手'}]
            def medal_status(self, mid): return {'signed': True}
            def task_list(self, mid):
                return [{'TaskID': 1, 'TaskType': 'mp_reward_light', 'Title': '推广',
                         'BtnJumpURL': ENTRY['url'], 'AchievedTimes': 0, 'TotalTimes': 2, 'Status': 0}]
            def extra_tasks(self, mid): return []
        with (patch.object(core, 'MusicClient', return_value=Client()),
              patch.object(core, 'load_state', return_value={}),
              patch.object(core, 'load_music', return_value={}),
              patch('modules.qq_tasks.monthly_box.claim_available', return_value={'state': 'skipped'}),
              patch('modules.qq_tasks.free_status.daily_guard_status', return_value={'msg': 'daily'}),
              patch('modules.qq_tasks.free_status.medal_box_task_status', return_value={'verified': True, 'msg': 'blind'}),
              patch('modules.qq_tasks.blind_box.claim_free_medal_box', return_value={'ok': True, 'msg': 'none'}),
              patch.object(rewards, 'claim_earned_rewards', return_value={
                  'ok': True, 'claimed': 1, 'credited': 5, 'reward_verified': True, 'msg': 'verified',
                  'receipts': [{'reward_verified': True}]}) as claim):
            result = core.Task()._run_medals('offline', selected=selected, monthly_rewards=monthly)
        return result, claim

    def test_one_click_preserves_main_progress_and_exposes_resource_result(self):
        result, claim = self.run_medals()
        claim.assert_called_once()
        row = result['medals'][0]
        self.assertEqual(row['task_done'], 0)
        self.assertEqual(row['promotion_rewards']['credited'], 5)
        self.assertFalse(row['tasks'][0]['auto'])
        self.assertFalse(row['tasks'][0]['done'])
        self.assertEqual(result['done'], 1)

    def test_task_selection_and_resource_switch_are_preserved(self):
        for selected, monthly in (([], True), (['share_song'], True), (None, False)):
            with self.subTest(selected=selected, monthly=monthly):
                _, claim = self.run_medals(selected=selected, monthly=monthly)
                claim.assert_not_called()


if __name__ == '__main__':
    unittest.main()
