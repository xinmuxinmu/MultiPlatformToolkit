"""Offline coverage of medal-specific, already-owned deluxe-box access."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from modules.qq_tasks import core


def ad_task(**extra):
    return {'TaskID': 'box-ad', 'TaskType': 'watch_ads_spbox_singer',
            'Title': '福利任务得乐迷值', 'Status': 0, 'AchievedTimes': 0,
            'TotalTimes': 10, 'SuperBoxOnly': True, **extra}


def reader(payloads):
    client = object.__new__(core.MusicClient)
    client._medal_call = Mock(side_effect=[(0, value) for value in payloads])
    return client


class EntitlementTests(unittest.TestCase):
    def test_response_flag_is_bound_to_each_returned_medal_task(self):
        payload = {'SuperBoxEnabled': True, 'Detail': [{'TaskList': [ad_task()]}]}
        original = deepcopy(payload)
        client = reader([payload])
        rows = client.task_list('100')
        self.assertIs(rows[0]['_SuperBoxEnabled'], True)
        self.assertEqual(payload, original)
        self.assertEqual(core._task_capability(rows[0])[0], 'manual')
        self.assertIn('观看视频', core._task_capability(rows[0])[1])
        self.assertTrue(core._task_view(rows[0])['free'])
        client._medal_call.assert_called_once_with(
            'music.medalHall.MedalTaskSrv', 'GetTaskList', {'From': 1, 'MedalID': '100'})

    def test_entitlement_is_not_reused_between_medals_or_reads(self):
        client = reader([{'SuperBoxEnabled': True, 'TaskList': [ad_task()]},
                         {'SuperBoxEnabled': False, 'TaskList': [ad_task()]},
                         {'TaskList': [ad_task()]}])
        first = core._task_view(client.task_list('100')[0])
        second = core._task_view(client.task_list('200')[0])
        unknown = core._task_view(client.task_list('100')[0])
        self.assertTrue(first['free'])
        self.assertFalse(second['free'])
        self.assertTrue(unknown['free'])
        self.assertIn('未确认', unknown['reason'])
        self.assertNotIn('超级会员', str((first, second, unknown)))

    def test_invalid_flags_are_unknown_and_cannot_enable_reports(self):
        for flag in (None, 0, 1, 'true', 'false', [], {}):
            with self.subTest(flag=flag):
                client = reader([{'SuperBoxEnabled': flag, 'TaskList': [ad_task()]}])
                item = client.task_list('100')[0]
                self.assertNotIn('_SuperBoxEnabled', item)
                view = core._task_view(item)
                self.assertEqual(view['capability'], 'manual')
                self.assertIn('未确认', view['reason'])
                self.assertFalse(core._attempt_report_only(item))

    def test_task_local_flag_cannot_override_response_or_fill_missing_status(self):
        for response_flag in (False, None):
            with self.subTest(response_flag=response_flag):
                payload = {'TaskList': [ad_task(_SuperBoxEnabled=True)]}
                if response_flag is not None:
                    payload['SuperBoxEnabled'] = response_flag
                item = reader([payload]).task_list('100')[0]
                self.assertIsNot(item.get('_SuperBoxEnabled'), True)
                self.assertNotEqual(core._task_capability(item)[0], 'auto')

    def test_unrelated_tasks_do_not_receive_an_entitlement_flag(self):
        task = ad_task(TaskType='watch_ads_new', SuperBoxOnly=False, _SuperBoxEnabled=True)
        client = reader([{'SuperBoxEnabled': True, 'TaskList': [task]}])
        item = client.task_list('100')[0]
        self.assertNotIn('_SuperBoxEnabled', item)
        self.assertEqual(core._task_capability(item)[0], 'manual')

    def test_existing_access_does_not_create_an_ad_playback_implementation(self):
        for enabled in (True, False, None):
            with self.subTest(enabled=enabled):
                row = ad_task()
                if enabled is not None:
                    row['_SuperBoxEnabled'] = enabled
                client = Mock(spec=core.MusicClient)
                client.task_list.side_effect = lambda _mid: [deepcopy(row)]
                client.extra_tasks.return_value = []
                with patch.object(core.time, 'sleep'):
                    out = core.complete_medal_tasks(client, '100')
                self.assertEqual((out['auto'], out['fail']), (0, 0))
                self.assertEqual(out['free_pending']['total'], int(enabled is not False))
                client.report_task.assert_not_called()
                client.report_share.assert_not_called()
                client.visit_task.assert_not_called()


if __name__ == '__main__':
    unittest.main()
