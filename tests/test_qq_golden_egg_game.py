"""Golden-egg first-prize free game contracts, using no real account or network."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from modules.qq_tasks import golden_egg as gold, golden_egg_game as game
from test_qq_golden_egg import NOW, RecordingOpener, info, session

API = gold._API
REWARD = {'level': 1, 'rewardId': 2429, 'rewardCnt': 5, 'st': 1}

def config():
    return {'skinVersion': 8,
            'ctg': {'beginOptList': [{'gear': -2, 'coin_price': 0},
                                    {'gear': -1, 'coin_price': 1000}],
                    'levelOpt': {'total': 15}},
            'gm': {'2429': {'rewardId': 0, 'giftPlatType': 128, 'giftNum': 1,
                           'giftName': '金币', 'giftId': 'PR-Cloud-offline'}}}

def status(stage='before'):
    data = {'coinCnt': 428, 'status': 0, 'level': 0, 'dayFreePlayCnt': 1,
            'abDisplay': 2, 'rewards': [], 'playInfo': None, 'boomInfo': None}
    if stage in ('started', 'smashed', 'bomb'):
        data.update(status=1, level=1, dayFreePlayCnt=0, playInfo={'gear': -1})
    if stage == 'smashed':
        data.update(level=2, rewards=[deepcopy(REWARD)])
    if stage == 'bomb':
        data.update(status=3, boomInfo={'site': 0})
    if stage == 'claimed':
        data.update(coinCnt=433, dayFreePlayCnt=0)
    return data

class FakeHTTP:
    def __init__(self):
        self.now = NOW
        self.config = config()
        self.statuses = [status(x) for x in ('before','started','smashed','claimed')]
        self.smash = {'smashRes': deepcopy(REWARD), 'smashOth': 'must-not-be-consumed'}
        self.fail = None
        self.calls = []
        self.read_count = 0
    def request(self, path, data):
        method = path.rsplit('/',1)[-1]
        self.calls.append((method, deepcopy(data)))
        if self.fail == method:
            raise TimeoutError('PRIVATE')
        if method == 'SignInInfo':
            return info(ts=self.now)
        if method == 'Cfg':
            return deepcopy(self.config)
        if method == 'Status':
            index = min(self.read_count, len(self.statuses)-1)
            self.read_count += 1
            return deepcopy(self.statuses[index])
        if method == 'Ticket':
            return {'tid': 'PRIVATE-TICKET'}
        if method == 'FreePlay':
            return {'status': 20}
        if method == 'Smash':
            return deepcopy(self.smash)
        if method == 'ReceiveAwards':
            return {}
        raise AssertionError('unexpected endpoint')
    def run(self, reserve=lambda day: True, choose=lambda bound: 0):
        return game.play_free_game(self, reserve=reserve, clock=lambda: self.now,
                                   sleep=lambda seconds: None, choose=choose)
    def writes(self):
        return [method for method,_ in self.calls if method in ('FreePlay','Smash','ReceiveAwards')]

class FlowTests(unittest.TestCase):
    def test_first_reward_is_cashed_out_with_exact_balance_and_quota_readback(self):
        http = FakeHTTP()
        result = http.run()
        self.assertEqual(result['state'], 'claimed')
        self.assertTrue(result['verified'])
        self.assertEqual((result['played'], result['claimed'], result['reward']), (1,1,5))
        self.assertEqual(http.writes(), ['FreePlay','Smash','ReceiveAwards'])
        self.assertEqual([m for m,_ in http.calls], ['SignInInfo','Status','Cfg','Ticket',
            'FreePlay','Status','Smash','Status','ReceiveAwards','Status'])
        self.assertIn(('Smash', {'level':1,'site':0,'skin_version':8}), http.calls)
        self.assertEqual(result['readback']['after_claim']['balance'],433)
        self.assertNotIn('PRIVATE',str(result))
        self.assertNotIn('must-not-be-consumed',str(result))
    def test_zero_quota_or_existing_game_is_readonly(self):
        for current, expected in (({**status(),'dayFreePlayCnt':0},'quota_exhausted'),
                                  (status('started'),'existing_game'),
                                  (status('smashed'),'existing_game')):
            with self.subTest(expected=expected):
                http=FakeHTTP(); http.statuses=[current]
                self.assertEqual(http.run()['state'],expected)
                self.assertEqual(http.writes(),[])
                self.assertNotIn('Ticket',[m for m,_ in http.calls])
    def test_choice_response_has_no_level_but_independent_reward_has_level(self):
        http=FakeHTTP(); http.smash['smashRes'].pop('level')
        self.assertEqual(http.run()['state'],'claimed')
        http=FakeHTTP(); http.statuses[2]['rewards'][0].pop('level')
        self.assertEqual(http.run()['state'],'unconfirmed')
        self.assertNotIn('ReceiveAwards',http.writes())
    def test_free_configuration_rejects_paid_unknown_and_conflicting_definitions(self):
        variants=[]
        for price in (1,-1,None,False,'0'):
            data=config(); data['ctg']['beginOptList'][0]['coin_price']=price; variants.append(data)
        data=config(); data['ctg']['beginOptList'][0]['gear']=-1; variants.append(data)
        data=config(); data['ctg']['beginOptList']*=2; variants.append(data)
        for field,value in (('giftName','券'),('giftPlatType',4),('giftId','unknown'),
                            ('rewardId',2446),('giftNum',0)):
            data=config(); data['gm']['2429'][field]=value; variants.append(data)
        for data in variants:
            with self.subTest(data=data):
                http=FakeHTTP(); http.config=data
                self.assertEqual(http.run()['state'],'unsupported')
                self.assertEqual(http.writes(),[])
    def test_reservation_denied_or_failed_never_starts_game(self):
        for reserve in (lambda day:False,lambda day:1,
                        lambda day:(_ for _ in ()).throw(OSError('PRIVATE'))):
            with self.subTest(reserve=reserve):
                http=FakeHTTP(); result=http.run(reserve)
                self.assertFalse(result['changed'])
                self.assertEqual(http.writes(),[])
    def test_start_requires_independent_free_gear_and_unchanged_balance(self):
        for change in ({'coinCnt':427},{'playInfo':{'gear':-2}}, {'status':0},
                       {'dayFreePlayCnt':3},{'level':2},{'rewards':[REWARD]}):
            with self.subTest(change=change):
                http=FakeHTTP(); http.statuses[1].update(change)
                result=http.run()
                self.assertEqual(result['state'],'unconfirmed')
                self.assertEqual(http.writes(),['FreePlay'])
    def test_start_requires_actual_free_quota_consumption(self):
        http=FakeHTTP(); http.statuses[1]['dayFreePlayCnt']=1
        self.assertEqual(http.run()['state'],'unconfirmed')
        self.assertEqual(http.writes(),['FreePlay'])
    def test_no_replay_after_each_uncertain_write(self):
        for method, count in (('FreePlay',1),('Smash',2),('ReceiveAwards',3)):
            with self.subTest(method=method):
                http=FakeHTTP(); http.fail=method
                result=http.run()
                self.assertEqual(result['state'],'unconfirmed')
                self.assertEqual(len(http.writes()),count)
                self.assertEqual(http.writes().count(method),1)
                self.assertNotIn('PRIVATE',str(result))
    def test_bomb_preserves_game_for_real_ad_revive_without_abandoning(self):
        http=FakeHTTP(); http.smash={'smashRes':{'st':0,'rewardId':0}}
        http.statuses[2]=status('bomb')
        result=http.run()
        self.assertEqual(result['state'],'awaiting_ad_revive')
        self.assertEqual(result['reward'],0)
        self.assertEqual(http.writes(),['FreePlay','Smash'])
        self.assertTrue(result['verified'])
    def test_choice_and_independent_prize_must_match_before_claim(self):
        for change in ({'rewards':[]},{'rewards':[{**REWARD,'rewardCnt':6}]},
                       {'playInfo':{'gear':-2}},{'coinCnt':400}, {'level':5}):
            with self.subTest(change=change):
                http=FakeHTTP(); http.statuses[2].update(change)
                self.assertEqual(http.run()['state'],'unconfirmed')
                self.assertEqual(http.writes(),['FreePlay','Smash'])
    def test_claim_exact_balance_quota_and_idle_status_are_required(self):
        for change in ({'coinCnt':432},{'coinCnt':434},{'status':1},
                       {'rewards':[REWARD]}, {'dayFreePlayCnt':1}):
            with self.subTest(change=change):
                http=FakeHTTP(); http.statuses[3].update(change)
                result=http.run()
                self.assertEqual(result['state'],'unconfirmed')
                self.assertEqual(result['reward'],0)
                self.assertIn('latest',result['readback'])
    def test_eventually_credited_coins_only_retry_readonly_queries(self):
        http=FakeHTTP()
        http.statuses[3]['coinCnt']=428
        http.statuses.append(status('claimed'))
        result=http.run()
        self.assertEqual(result['state'],'claimed')
        self.assertEqual(len(result['readback']['claim_readbacks']),2)
        self.assertEqual(http.writes(),['FreePlay','Smash','ReceiveAwards'])
    def test_bounded_readbacks_preserve_unconfirmed_balance_without_reclaiming(self):
        http=FakeHTTP(); http.statuses[3]['coinCnt']=428
        result=http.run()
        self.assertEqual(result['state'],'unconfirmed')
        self.assertEqual(len(result['readback']['claim_readbacks']),3)
        self.assertEqual(http.writes().count('ReceiveAwards'),1)
        self.assertEqual(result['readback']['latest']['balance'],428)
    def test_invalid_random_choice_does_not_allocate_or_start(self):
        for value in (-1,4,True,'0'):
            with self.subTest(value=value):
                http=FakeHTTP()
                self.assertEqual(http.run(choose=lambda bound:value)['state'],'unsupported')
                self.assertEqual(http.writes(),[])
    def test_unsupported_quota_preserves_the_available_free_opportunities(self):
        http=FakeHTTP(); http.statuses[0]['dayFreePlayCnt']=2
        self.assertEqual(http.run()['state'],'unsupported')
        self.assertEqual(http.writes(),[])
        self.assertNotIn('Ticket',[method for method,_ in http.calls])
    def test_skin_and_level_config_ranges_are_checked_before_ticket(self):
        for field,value in (('skinVersion',2**31),('skinVersion',False),
                            ('total',0),('total',101),('total',True)):
            with self.subTest(field=field,value=value):
                http=FakeHTTP()
                target=http.config if field=='skinVersion' else http.config['ctg']['levelOpt']
                target[field]=value
                self.assertEqual(http.run()['state'],'unsupported')
                self.assertNotIn('Ticket',[method for method,_ in http.calls])
    def test_bomb_requires_the_independently_recorded_chosen_site(self):
        http=FakeHTTP(); http.smash={'smashRes':{'st':0,'rewardId':0}}
        http.statuses[2]=status('bomb'); http.statuses[2]['boomInfo']['site']=2
        self.assertEqual(http.run()['state'],'unconfirmed')
        self.assertEqual(http.writes(),['FreePlay','Smash'])
    def test_failed_ticket_does_not_reserve_or_start(self):
        http=FakeHTTP(); http.fail='Ticket'; reservations=[]
        result=http.run(reserve=lambda day:reservations.append(day) or True)
        self.assertEqual(result['state'],'unsupported')
        self.assertFalse(result['changed'])
        self.assertEqual(reservations,[])
        self.assertEqual(http.writes(),[])
        self.assertEqual([method for method,_ in http.calls].count('Ticket'),1)
    def test_invalid_ticket_is_rejected_before_reservation(self):
        for ticket in (None,{}, {'tid':''},{'tid':'x'*513},{'tid':'x\n'},
                       {'tid':'凭证'},{'tid':True}):
            with self.subTest(ticket=ticket):
                http=FakeHTTP(); original=http.request; reservations=[]
                def request(path,data):
                    value=original(path,data)
                    return ticket if path==API+'Ticket' else value
                http.request=request
                self.assertEqual(http.run(reserve=lambda day:reservations.append(day) or True)
                                 ['state'],'unsupported')
                self.assertEqual(reservations,[])
                self.assertEqual(http.writes(),[])
    def test_beijing_midnight_is_checked_before_each_resource_action(self):
        midnight=int(datetime(2026,12,29,16,tzinfo=timezone.utc).timestamp())
        for stage,expected in (('before_ticket',[]),('after_ticket',[]),
                               ('before_smash',['FreePlay']),
                               ('before_claim',['FreePlay','Smash'])):
            with self.subTest(stage=stage):
                http=FakeHTTP(); http.now=midnight-1
                original=http.request; reservations=[]; sleeps=[]
                def request(path,data):
                    value=original(path,data)
                    if stage=='after_ticket' and path==API+'Ticket':
                        http.now=midnight+1
                    return value
                def choose(bound):
                    if stage=='before_ticket':http.now=midnight+1
                    return 0
                def sleep(seconds):
                    sleeps.append(seconds)
                    if len(sleeps)==(1 if stage=='before_smash' else 2):
                        http.now=midnight+1
                http.request=request
                result=game.play_free_game(http,
                    reserve=lambda day:reservations.append(day) or True,
                    clock=lambda:http.now,sleep=sleep,choose=choose)
                self.assertEqual(http.writes(),expected)
                self.assertEqual(result['state'],'unconfirmed' if expected else 'unsupported')
                if not expected:self.assertEqual(reservations,[])
    def test_utc_midnight_does_not_change_the_game_business_day(self):
        http=FakeHTTP()
        http.now=int(datetime(2026,12,29,23,59,59,tzinfo=timezone.utc).timestamp())
        expected_day=(http.now+8*3600)//86400; reservations=[]
        def choose(bound):
            http.now+=2
            return 0
        result=http.run(reserve=lambda day:reservations.append(day) or True,choose=choose)
        self.assertEqual(result['state'],'claimed')
        self.assertEqual(reservations,[expected_day])
        self.assertEqual(result['readback']['task_day'],expected_day)
    def test_reservation_crossing_midnight_cannot_start_a_game(self):
        http=FakeHTTP()
        midnight=int(datetime(2026,12,29,16,tzinfo=timezone.utc).timestamp())
        http.now=midnight-1
        def reserve(day):
            http.now=midnight+1
            return True
        result=http.run(reserve=reserve)
        self.assertEqual(result['state'],'unsupported')
        self.assertFalse(result['changed'])
        self.assertEqual(http.writes(),[])
    def test_signin_keeps_its_independent_utc_day(self):
        from test_qq_golden_egg import FakeHTTP as SignInHTTP
        http=SignInHTTP()
        http.now=int(datetime(2026,12,30,0,0,1,tzinfo=timezone.utc).timestamp())
        http.before=info(count=1,last=http.now-2,ts=http.now)
        http.after=info(count=2,last=http.now,ts=http.now)
        result=http.run()
        self.assertEqual(result['state'],'signed')
        self.assertEqual(result['readback']['claim_day'],2)
        self.assertEqual(result['readback']['utc_day'],http.now//86400)

class TransportTests(unittest.TestCase):
    def make(self,responses):
        opener=RecordingOpener([session(),*responses])
        patched=patch.object(gold.urllib.request,'build_opener',return_value=opener)
        patched.start(); self.addCleanup(patched.stop)
        return game.FreeGameHTTP('offline-cookie',clock=lambda:NOW),opener
    def test_exact_official_free_sequence_and_no_automatic_retry(self):
        http,opener=self.make([{'tid':'opaque'}, {'status':20}, {'smashRes':REWARD},{}])
        for method,data in (('Ticket',{}),('FreePlay',{'tid':'opaque'}),
                            ('Smash',{'level':1,'site':3,'skin_version':8}),('ReceiveAwards',{})):
            http.request(API+method,data)
        self.assertEqual(len(opener.requests),5)
        self.assertEqual(opener.requests[1].data,b'{}')
        with self.assertRaises(gold.GoldenEggError):http.request(API+'ReceiveAwards',{})
    def test_payments_ads_reset_signin_and_arbitrary_endpoints_cannot_be_sent(self):
        http,opener=self.make([])
        for method in ('CoinPay','CoinPayRes','CoinRevivePay','GiveUp','ADPlay',
                       'AdCheck','AdRevives','GmSet','Smash','ReceiveAwards','SignIn',
                       'FreePlay','Lottery','Balance'):
            with self.subTest(method=method),self.assertRaises(gold.GoldenEggError):
                http.request(API+method,{})
        self.assertEqual(len(opener.requests),1)
    def test_ordinary_signin_transport_still_rejects_free_game_endpoints(self):
        opener=RecordingOpener([session()])
        with patch.object(gold.urllib.request,'build_opener',return_value=opener):
            http=gold.GoldenEggHTTP('offline-cookie',clock=lambda:NOW)
            for method in ('Ticket','FreePlay','Smash','ReceiveAwards'):
                with self.assertRaises(gold.GoldenEggError):http.request(API+method,{})
        self.assertEqual(len(opener.requests),1)
    def test_persistent_unknown_game_attempt_is_not_replayed_in_a_new_session(self):
        first,second=FakeHTTP(),FakeHTTP(); first.fail='FreePlay'
        client=SimpleNamespace(cookie='PRIVATE',uin=12345)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(game,'FreeGameHTTP',side_effect=[first,second]):
            result=game.perform_free_game(client,journal_dir=directory,clock=lambda:NOW,
                                          sleep=lambda seconds:None,choose=lambda bound:0)
            retry=game.perform_free_game(client,journal_dir=directory,clock=lambda:NOW,
                                         sleep=lambda seconds:None,choose=lambda bound:0)
            self.assertTrue(result['changed'])
            self.assertEqual(retry['state'],'previous_submission')
            self.assertEqual(second.writes(),[])
            paths=list(Path(directory).glob('*.json'))
            self.assertEqual(len(paths),1)
            self.assertNotIn('PRIVATE',paths[0].read_text())
    def test_full_transport_uses_live_response_shapes_and_delayed_readback(self):
        raw_smash={k:v for k,v in REWARD.items() if k!='level'}
        delayed={**status('claimed'),'coinCnt':428}
        responses=[info(),status(),config(),{'tid':'opaque'}, {'status':20},
                   status('started'),{'smashRes':raw_smash},status('smashed'),
                   {},delayed,status('claimed')]
        http,opener=self.make(responses)
        result=game.play_free_game(http,reserve=lambda day:True,clock=lambda:NOW,
                                   sleep=lambda seconds:None,choose=lambda bound:3)
        self.assertEqual(result['state'],'claimed')
        self.assertTrue(result['verified'])
        self.assertEqual(result['reward'],5)
        methods=[req.full_url.split('?')[0].rsplit('/',1)[-1] for req in opener.requests]
        self.assertEqual(methods.count('FreePlay'),1)
        self.assertEqual(methods.count('Smash'),1)
        self.assertEqual(methods.count('ReceiveAwards'),1)
        self.assertEqual(methods.count('Status'),5)
    def test_ticket_requires_object_body_and_the_returned_id_is_used_exactly(self):
        http,opener=self.make([{'tid':'actual'},{'status':20}])
        with self.assertRaises(gold.GoldenEggError):http.request(API+'Ticket',None)
        self.assertEqual(len(opener.requests),1)
        http.request(API+'Ticket',{})
        with self.assertRaises(gold.GoldenEggError):
            http.request(API+'FreePlay',{'tid':'different'})
        self.assertEqual(len(opener.requests),2)
        http.request(API+'FreePlay',{'tid':'actual'})
        self.assertEqual(len(opener.requests),3)
    def test_failed_ticket_is_never_retried_in_the_same_transport(self):
        http,opener=self.make([{'code':123}])
        with self.assertRaises(gold.GoldenEggError):http.request(API+'Ticket',{})
        with self.assertRaises(gold.GoldenEggError):http.request(API+'Ticket',{})
        with self.assertRaises(gold.GoldenEggError):http.request(API+'FreePlay',{'tid':'other'})
        self.assertEqual(len(opener.requests),2)
    def test_failed_ticket_leaves_no_persistent_game_reservation(self):
        first,second=FakeHTTP(),FakeHTTP(); first.fail='Ticket'
        client=SimpleNamespace(cookie='PRIVATE',uin=12345)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(game,'FreeGameHTTP',side_effect=[first,second]):
            result=game.perform_free_game(client,journal_dir=directory,clock=lambda:NOW,
                                          sleep=lambda seconds:None,choose=lambda bound:0)
            self.assertFalse(result['changed'])
            self.assertEqual(list(Path(directory).glob('*.json')),[])
            retry=game.perform_free_game(client,journal_dir=directory,clock=lambda:NOW,
                                         sleep=lambda seconds:None,choose=lambda bound:0)
            self.assertEqual(retry['state'],'claimed')
            self.assertEqual(second.writes(),['FreePlay','Smash','ReceiveAwards'])

class CoreTests(unittest.TestCase):
    def test_wrapper_uses_same_selected_client_and_preserves_signin_result(self):
        from modules.qq_tasks import core
        client=object()
        with (patch.object(core,'MusicClient',return_value=client),
              patch.object(gold,'perform_free_sign_in',return_value={
                  'state':'already_signed','verified':True}) as signin,
              patch.object(game,'perform_free_game',return_value={
                  'state':'claimed','verified':True,'reward':9}) as play):
            result=core.Task()._run_golden_egg('offline')
        signin.assert_called_once_with(client); play.assert_called_once_with(client)
        self.assertEqual(result['state'],'already_signed')
        self.assertEqual(result['game']['reward'],9)
    def test_game_error_is_sanitized_and_does_not_erase_confirmed_signin(self):
        from modules.qq_tasks import core
        with (patch.object(core,'MusicClient'),
              patch.object(gold,'perform_free_sign_in',return_value={
                  'state':'signed','verified':True}),
              patch.object(game,'perform_free_game',side_effect=gold.GoldenEggError('PRIVATE'))):
            result=core.Task()._run_golden_egg('offline')
        self.assertEqual(result['state'],'signed')
        self.assertEqual(result['game']['state'],'error')
        self.assertNotIn('PRIVATE',str(result))
    def test_uncertain_signin_does_not_start_another_resource_action(self):
        from modules.qq_tasks import core
        with (patch.object(core,'MusicClient'),
              patch.object(gold,'perform_free_sign_in',return_value={
                  'state':'unconfirmed','changed':True,'verified':False}),
              patch.object(game,'perform_free_game') as play):
            result=core.Task()._run_golden_egg('offline')
        play.assert_not_called()
        self.assertEqual(result['game']['state'],'signin_unconfirmed')
    def test_all_free_counts_game_reward_separately_from_medal(self):
        from modules.qq_tasks import core
        cfg={**core.DEFAULT_MUSIC,'cookie':'offline','sign_enable':False,
             'medal_enable':False,'card_pool_enable':False,'moneytree_enable':False,
             'family_enable':False,'redpack_enable':False,'lottery_enable':False}
        for state,verified,done,fail in (('claimed',True,1,0),('claimed',False,0,0),
                ('unconfirmed',False,0,1),('quota_exhausted',False,0,0),
                ('awaiting_ad_revive',True,0,0)):
            with self.subTest(state=state,verified=verified):
                task=core.Task()
                with (patch.object(task, '_run_redpacket_rain', return_value={'state': 'quota_exhausted'}),
                      patch.object(task, '_run_luckgod', return_value={'state': 'completed'}),
                      patch.object(task,'_run_golden_egg',return_value={
                        'state':'already_signed','verified':True,
                        'game':{'state':state,'verified':verified,'reward':9}}),
                      patch.object(core,'load_state',return_value={}),
                      patch.object(core,'save_state')):
                    task._run_locked(cfg)
                self.assertEqual(task.summary['done'],done)
                self.assertEqual(task.summary['fail'],fail)
                self.assertNotIn('medal',task.summary)
                self.assertEqual(task.summary['golden_egg_game']['state'],state)

if __name__=='__main__':unittest.main()
