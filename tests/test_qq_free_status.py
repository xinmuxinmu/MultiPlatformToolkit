"""Free status preserves inner stages, unknown rows and zero-total games."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from modules.qq_tasks import blind_box, card_tasks, core, free_status


def row(kind, finish=0, need=1):
    return {'TaskType': kind, 'Title': f'任务{kind}', 'AchievedTimes': finish, 'TotalTimes': need}


BOX_URL = 'https://y.qq.com/m/client/medal_blind_box/index.html?medal_id=123&singer_id=456'


def box_entry(url=BOX_URL):
    return [{'type': 'watch_ads_blind_box_singer', 'url': url}]


def ladder_data(finishes=(0, 0, 0, 0)):
    return {'Ret': 0, 'Info': {'Status': 1, 'Ladders': [
        {'Status': 1 if index == 0 else 0, 'Conditions': [
            {'Type': 'watch_ads_blind_box_singer', 'AchievedTimes': finish, 'TotalTimes': 1,
             'Ext': {'private': 'DO_NOT_EXPOSE'}}]} for index, finish in enumerate(finishes)]}}


class MedalBoxStatusTests(unittest.TestCase):
    def setUp(self):
        self.read = patch.object(blind_box, '_call', return_value=ladder_data()).start()
        self.addCleanup(patch.stopall)

    def snapshot(self, tasks=None):
        return free_status.medal_box_task_status(object(), '123', box_entry() if tasks is None else tasks)

    def test_four_stages_are_visible_without_exposing_source_identifiers(self):
        status = self.snapshot()
        self.assertEqual((status['finish'], status['need']), (0, 4))
        self.assertTrue(status['verified'])
        self.assertFalse(status['all_stages_done'])
        self.assertFalse(status['reward_verified'])
        self.assertIn('内部阶段 0/4', status['msg'])
        self.assertNotIn('DO_NOT_EXPOSE', str(status))
        self.assertNotIn('singer_id', str(status))
        self.read.assert_called_once()
        self.assertEqual(self.read.call_args.args[1:], ('music.medalHall.MedalTaskSrv',
            'GetLadderTaskInfo', {'MedalID': '123', 'From': 3, 'GroupKeyType': 0, 'GroupKey': '456'}))

    def test_active_stage_status_one_is_not_completion(self):
        self.assertFalse(self.snapshot()['stages'][0]['done'])

    def test_partial_and_all_stages_use_condition_counts(self):
        for finishes in ((1, 0, 0, 0), (1, 1, 1, 1)):
            with self.subTest(finishes=finishes):
                self.read.return_value = ladder_data(finishes)
                status = self.snapshot()
                self.assertEqual(status['finish'], sum(finishes))
                self.assertEqual(status['all_stages_done'], all(finishes))
                self.assertFalse(status['reward_verified'])

    def test_every_condition_must_be_known_and_complete(self):
        data = ladder_data((1,))
        data['Info']['Ladders'][0]['Conditions'].append(
            {'Type': 'future_condition', 'AchievedTimes': 1, 'TotalTimes': 1})
        self.read.return_value = data
        status = self.snapshot()
        self.assertFalse(status['verified'])
        self.assertEqual((status['finish'], status['need']), (0, 1))
        self.assertFalse(status['all_stages_done'])
        self.assertIsNone(status['stages'][0]['conditions'][1]['type'])

    def test_invalid_or_zero_counts_remain_unknown(self):
        for finish, need in ((True, 1), (0, True), (None, 1), (1, 0), (2, 1), ('1', 1), (0, None)):
            with self.subTest(finish=finish, need=need):
                data = ladder_data((0,))
                data['Info']['Ladders'][0]['Conditions'][0].update(AchievedTimes=finish, TotalTimes=need)
                self.read.return_value = data
                status = self.snapshot()
                self.assertFalse(status['verified'])
                self.assertFalse(status['all_stages_done'])
                self.assertEqual(status['finish'], 0)

    def test_missing_or_duplicate_source_does_not_make_rpc(self):
        for tasks in ([], box_entry() * 2, [{'type': 'another'}], 'bad'):
            with self.subTest(tasks=tasks):
                with self.assertRaises(blind_box.BlindBoxError):
                    free_status.medal_box_task_status(object(), '123', tasks)
        self.read.assert_not_called()

    def test_entry_requires_https_official_path_and_current_medal(self):
        for url in (BOX_URL.replace('https:', 'http:'), BOX_URL.replace('y.qq.com', 'evil.example'),
                    BOX_URL.replace('medal_id=123', 'medal_id=124'),
                    BOX_URL + '&medal_id=123', BOX_URL + '&singer_id=456', BOX_URL + '#extra',
                    BOX_URL.replace('singer_id=456', 'singer_id='),
                    BOX_URL.replace('/medal_blind_box/', '/other/'), None,
                    BOX_URL.replace('y.qq.com', 'user:pass@y.qq.com'),
                    BOX_URL.replace('y.qq.com', 'y.qq.com:123')):
            with self.subTest(url=url):
                with self.assertRaises(blind_box.BlindBoxError):
                    self.snapshot(box_entry(url))
        self.read.assert_not_called()

    def test_malformed_ladders_are_unknown_not_zero_completed(self):
        for data in ({}, {'Ret': True, 'Info': {}}, {'Ret': 1, 'Info': {}},
                     {'Ret': 0, 'Info': {'Ladders': []}},
                     {'Ret': 0, 'Info': {'Ladders': [None]}},
                     {'Ret': 0, 'Info': {'Ladders': [{'Conditions': []}]}},
                     {'Ret': 0, 'Info': {'Ladders': [{'Conditions': [None]}]}}):
            with self.subTest(data=data):
                self.read.return_value = data
                with self.assertRaises(blind_box.BlindBoxError):
                    self.snapshot()

    def test_legacy_tasktype_field_cannot_replace_condition_type(self):
        data = ladder_data((1,))
        condition = data['Info']['Ladders'][0]['Conditions'][0]
        condition['TaskType'] = condition.pop('Type')
        self.read.return_value = data
        self.assertFalse(self.snapshot()['verified'])

    def test_one_click_logs_inner_progress_and_independently_claims(self):
        self._check_one_click(failed=False)

    def test_failed_inner_read_does_not_hide_independent_ticket_claim(self):
        self._check_one_click(failed=True)

    def _check_one_click(self, failed):
        class Client:
            def medals(self): return [{'id': '123', 'name': '所选歌手'}]
            def medal_status(self, mid): return {'signed': True}
            def task_list(self, mid):
                return [{'TaskID': 1, 'TaskType': 'watch_ads_blind_box_singer', 'Title': '盲盒',
                         'BtnJumpURL': BOX_URL, 'AchievedTimes': 0, 'TotalTimes': 1, 'Status': 0}]
            def extra_tasks(self, mid): return []
        if failed:
            self.read.side_effect = blind_box.BlindBoxError('PRIVATE')
        with (patch.object(core, 'MusicClient', return_value=Client()),
              patch.object(core, 'load_state', return_value={}),
              patch.object(core, 'load_music', return_value={}),
              patch.object(core.time, 'sleep'),
              patch.object(free_status, 'daily_guard_status', return_value={'msg': 'daily'}),
              patch.object(blind_box, 'claim_free_medal_box', return_value={
                  'ok': True, 'claimed': False, 'msg': 'zero tickets'}) as claim):
            job = core.Task()
            result = job._run_medals('offline', monthly_rewards=True)
        activity = result['medals'][0]['free_activity']
        claim.assert_called_once()
        self.assertEqual(activity['blind_progress']['verified'], not failed)
        self.assertFalse(activity['blind']['claimed'])
        self.assertEqual(result['done'], 0)
        self.assertIn('内部阶段回读失败' if failed else '内部阶段 0/4', str(job.logs))
        self.assertNotIn('PRIVATE', str(result) + str(job.logs))


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.home = patch.object(card_tasks, '_home', return_value=642).start()
        self.tasks = patch.object(card_tasks, '_tasks', return_value=[]).start()
        self.read = patch.object(blind_box, '_call', return_value={
            'Progress': 64, 'Total': 64, 'TaskList': []}).start()
        self.addCleanup(patch.stopall)

    def snapshot(self):
        return free_status.card_pool_status(object(), '123-1', inspect_games=False)

    def test_all_rows_including_unrecognized_free_types_are_retained(self):
        self.tasks.return_value = [row(1), row(2, 8, 8), row(3, 0, 10), row(5, 0, 100),
                                   row(6, 1), row(15, 0, 0), row(16, 0, 0), row(99)]
        status = self.snapshot()
        self.assertEqual(len(status['tasks']), 8)
        self.assertEqual((status['free_total'], status['free_done'], status['free_remaining']), (7, 2, 5))
        self.assertFalse(status['all_free_done'])
        self.assertTrue(all(not v['done'] for v in status['tasks'] if v['type'] in (15, 16)))

    def test_outer_blind_completion_cannot_hide_unfinished_inner_tasks(self):
        self.tasks.return_value = [row(7, 1)]
        with patch.object(blind_box, 'card_box_state', return_value=(
                {'tickets': 0, 'drawn_today': False, 'finish': 0, 'need': 4}, 'private')):
            status = self.snapshot()
        self.assertEqual(status['free_remaining'], 1)
        self.assertFalse(status['tasks'][0]['done'])
        self.assertEqual(status['tasks'][0]['blind']['need'], 4)
        self.assertNotIn('private', str(status))

    def test_failed_inner_read_keeps_the_blind_task_unknown(self):
        self.tasks.return_value = [row(7)]
        with patch.object(blind_box, 'card_box_state', side_effect=blind_box.BlindBoxError('PRIVATE')):
            status = self.snapshot()
        self.assertFalse(status['verified'])
        self.assertFalse(status['all_free_done'])
        self.assertEqual(status['tasks'][0]['state'], 'unknown')
        self.assertNotIn('PRIVATE', str(status))

    def test_game_quota_zero_remains_an_unfinished_free_task(self):
        self.tasks.return_value = [row(14, 3, 6), row(15, 0, 0), row(16, 0, 0)]
        with (patch('modules.qq_tasks.flip_games._state', return_value={'free': 0}),
              patch('modules.qq_tasks.match_card_game.MatchCardHTTP'),
              patch('modules.qq_tasks.match_card_game._start_page', return_value={'remaining': 0}),
              patch('modules.qq_tasks.miner_http.MinerHTTP'),
              patch('modules.qq_tasks.miner_http._state', return_value={'energy': 0})):
            status = free_status.card_pool_status(object(), '123-1')
        self.assertEqual(status['free_remaining'], 3)
        self.assertTrue(all(v['state'] == 'quota_exhausted' for v in status['tasks']))

    def test_daily_sign_in_and_ad_bonus_have_independent_completion(self):
        self.read.return_value = {'HasSignIn': 1, 'DoubleADVisitStatus': 0, 'DoubleADVisitFanValue': 6}
        status = free_status.daily_guard_status(object(), '123')
        self.assertTrue(status['signed'])
        self.assertFalse(status['ad_bonus_done'])
        self.assertEqual(status['ad_bonus_value'], 6)
        self.assertFalse(status['reward_verified'])

    def test_invalid_task_counts_cannot_appear_complete(self):
        self.tasks.return_value = [row(3, True, 1)]
        status = self.snapshot()
        self.assertEqual(status['free_remaining'], 1)
        self.assertFalse(status['verified'])

    def test_verified_current_game_results_resolve_zero_total_rows(self):
        self.tasks.return_value = [row(15, 0, 0), row(16, 0, 0)]
        games = {'match': {'played': 1, 'ok': True, 'verified': True, 'cleared': True},
                 'miner': {'played': 1, 'ok': True, 'verified': False, 'settled': True}}
        status = free_status.card_pool_status(object(), '123-1', inspect_games=False, executions=games)
        self.assertEqual(status['free_done'], 1)
        self.assertTrue(status['tasks'][0]['completion_verified'])
        self.assertEqual((status['free_remaining'], status['free_unknown']), (1, 1))

    def test_unclaimed_collect_reward_prevents_all_complete(self):
        self.tasks.return_value = [row(2, 8, 8)]
        self.read.return_value = {'Progress': 64, 'Total': 64, 'TaskList': [{'Status': 2}]}
        status = self.snapshot()
        self.assertEqual(status['collect']['claimable'], 1)
        self.assertFalse(status['all_free_done'])

    def test_run_logs_every_free_pending_card_task(self):
        class Client:
            def card_pool_signin(self, pool): return {'already': True}
            def complete_card_pool_visits(self, pool): return {'ok': True, 'msg': 'checked'}
            def flip_card_challenge(self, pool): return {'ok': True, 'played': 0}
            def match_card_challenge(self, pool): return {'ok': True, 'played': 0}
        self.tasks.return_value = [row(2, 8, 8), row(3, 0, 10), row(5, 0, 100)]
        snapshot = self.snapshot()
        with (patch.object(core, 'MusicClient', return_value=Client()),
              patch.object(core.time, 'sleep'),
              patch.object(blind_box, 'claim_free_card_box', return_value={
                  'ok': True, 'changed': False, 'msg': 'zero tickets'}),
              patch('modules.qq_tasks.card_collect.claim_available', return_value={
                  'ok': True, 'claimed': [], 'pending': 0, 'msg': 'no collect rewards'}),
              patch.object(free_status, 'card_pool_status', return_value=snapshot)):
            task = core.Task()
            result = task._run_card_pools('offline', ['123-1'], play_free_games=True)
        self.assertEqual(result['free_remaining'], 2)
        self.assertEqual(result['done'], 0)
        self.assertIn('任务3', str(task.logs))
        self.assertIn('任务5', str(task.logs))


if __name__ == '__main__':
    unittest.main()
