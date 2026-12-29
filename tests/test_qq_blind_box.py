"""Offline blind-box eligibility, single submission and independent readback."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from modules.qq_tasks import blind_box as box, card_tasks


class FakeClient:
    uin = '123'

    def __init__(self, tickets=0, *, drawn=False):
        self.tickets, self.drawn = tickets, drawn
        self.balance = 42
        self.award = 4
        self.actual_award = 4
        self.error = None
        self.advance = True
        self.batch_id = 7
        self.pool_paid = False
        self.calls = []

    def _medal_call(self, module, method, params):
        self.calls.append((module, method, deepcopy(params)))
        if method == 'GetBlindBoxLotteryInfo':
            return 0, {'HasDrawedToday': self.drawn,
                       'BlindBoxTicket': {'Cnt': self.tickets, 'PlayID': 'PRIVATE-PLAY'}}
        if method == 'GetCardHomepage':
            return 0, {'SVipPoolInfo': {'SVipPool': self.pool_paid, 'SinglePrice': 0, 'TenPrice': 0},
                       'StatusInfo': {'Status': 0}, 'RemainDraws': self.balance}
        if method == 'GetTaskList':
            return 0, {'Svip': False, 'TaskList': [
                {'TaskType': 7, 'TaskID': 7, 'UniqueID': 'PRIVATE-UNIQUE',
                 'Title': '盲盒', 'AchievedTimes': int(self.drawn), 'TotalTimes': 1}]}
        if method == 'GetTaskInfoBatch':
            return 0, {'TaskList': [{'TaskID': self.batch_id, 'AchievedTimes': 0, 'TotalTimes': 4,
                                    'Lottery': {'LotteryID': 'PRIVATE-LOTTERY'}}]}
        if method == 'GetLotteryInfo':
            return 0, {'HasDrawedToday': self.drawn, 'LeftTicketNum': self.tickets}
        if method == 'GenerateBillNo':
            return 0, {'BillNo': 'PRIVATE-BILL'}
        if method in ('DrawBlindBoxLottery', 'DrawLottery'):
            if self.advance:
                self.tickets -= 1
                self.drawn = True
                self.balance += self.actual_award
            if self.error == 'timeout':
                raise TimeoutError('PRIVATE-URL PRIVATE-COOKIE')
            if self.error == 'rejected':
                return 20555, None
            return 0, {'AwardList': [{'Num': self.award}], 'PrizeList': [{'Desc': 'PRIVATE-PRIZE'}]}
        raise AssertionError(method)


class BlindBoxTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def run_box(self, client, *, card=False):
        fn = box.claim_free_card_box if card else box.claim_free_medal_box
        return fn(client, '123-1' if card else '123', journal_dir=self.directory.name)

    def writes(self, client):
        return [c for c in client.calls if c[1] in ('GenerateBillNo', 'DrawBlindBoxLottery', 'DrawLottery')]

    def test_zero_tickets_does_not_create_order_or_report_ads(self):
        for card in (False, True):
            client = FakeClient()
            result = self.run_box(client, card=card)
            self.assertFalse(result['changed'])
            self.assertFalse(result['claimed'])
            self.assertEqual(self.writes(client), [])

    def test_already_drawn_never_consumes_another_ticket(self):
        for card in (False, True):
            client = FakeClient(1, drawn=True)
            result = self.run_box(client, card=card)
            self.assertFalse(result['changed'])
            self.assertEqual(self.writes(client), [])

    def test_medal_claim_checks_ticket_and_drawn_state_without_claiming_asset_verification(self):
        client = FakeClient(1)
        result = self.run_box(client)
        self.assertTrue(result['claim_verified'])
        self.assertFalse(result['reward_verified'])
        self.assertEqual(result['after']['tickets'], 0)
        draw = self.writes(client)[1]
        self.assertEqual(draw[1], 'DrawBlindBoxLottery')
        self.assertEqual(draw[2], {'MedalID': '123', 'PlayID': 'PRIVATE-PLAY', 'BillNo': 'PRIVATE-BILL'})
        self.assertNotIn('PRIVATE-', str(result))

    def test_card_claim_checks_the_separate_balance_delta(self):
        client = FakeClient(1)
        result = self.run_box(client, card=True)
        self.assertTrue(result['reward_verified'])
        self.assertEqual((result['balance_before'], result['balance_after']), (42, 46))
        self.assertEqual(result['reward'], 4)
        self.assertEqual(self.writes(client)[1][2],
                         {'LotteryID': 'PRIVATE-LOTTERY', 'PoolID': '123-1', 'BillNo': 'PRIVATE-BILL'})
        self.assertNotIn('PRIVATE-', str(result))

    def test_card_wrong_asset_delta_preserves_confirmed_claim(self):
        client = FakeClient(1)
        client.actual_award = 3
        result = self.run_box(client, card=True)
        self.assertTrue(result['claimed'])
        self.assertFalse(result['reward_verified'])
        self.assertFalse(result['ok'])
        self.assertIsNone(result['reward'])

    def test_lost_response_still_reads_back_confirmed_medal_claim(self):
        client = FakeClient(1)
        client.error = 'timeout'
        result = self.run_box(client)
        self.assertTrue(result['claim_verified'])
        self.assertEqual(len(self.writes(client)), 2)
        self.assertNotIn('PRIVATE-', str(result))

    def test_uncertain_submission_is_not_replayed_on_next_invocation(self):
        for card in (False, True):
            client = FakeClient(1)
            client.error, client.advance = 'timeout', False
            first = self.run_box(client, card=card)
            second = self.run_box(client, card=card)
            self.assertFalse(first['claim_verified'])
            self.assertFalse(second['claim_verified'])
            self.assertEqual(len(self.writes(client)), 2)
            self.assertNotIn('PRIVATE-', str(first))

    def test_boolean_or_missing_ticket_count_is_unknown(self):
        for count in (None, True, -1, '1'):
            with self.subTest(count=count):
                client = FakeClient(count)
                with self.assertRaises(box.BlindBoxError):
                    self.run_box(client)
                self.assertEqual(self.writes(client), [])

    def test_card_batch_must_belong_to_the_original_task(self):
        client = FakeClient(1)
        client.batch_id = 8
        with self.assertRaises(box.BlindBoxError):
            self.run_box(client, card=True)
        self.assertEqual(self.writes(client), [])

    def test_paid_card_pool_is_not_submitted(self):
        client = FakeClient(1)
        client.pool_paid = True
        with self.assertRaises(card_tasks.CardTaskError):
            self.run_box(client, card=True)
        self.assertEqual(self.writes(client), [])

    def test_missing_account_does_not_create_order(self):
        client = FakeClient(1)
        client.uin = ''
        with self.assertRaises(box.BlindBoxError):
            self.run_box(client)
        self.assertEqual(self.writes(client), [])

    def test_no_ad_or_card_draw_endpoints_are_called(self):
        for card in (False, True):
            client = FakeClient(1)
            self.run_box(client, card=card)
            self.assertFalse(any(c[1] in ('CgiTaskReport', 'CgiReportCondition', 'DrawCard')
                                 for c in client.calls))


if __name__ == '__main__':
    unittest.main()
