"""红包雨免费时段，通过 HTTP 和官方数值规则进行真实时长游戏。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
import urllib.request
from urllib.parse import parse_qs, urlsplit

from . import golden_egg as gold
from .luckgod import Journal

MODULE = 'music.actCenter.RedPacketRainSvr'
SOURCE = 'https://y.qq.com/m/red_packet_rain_2304/index.540028c04.js?max_age=604800'
DIGEST = 'ab6b66b3623e263877ba91cdb65705249a1330a5fa778150e1d3a150b61544cf'
RUNNER = Path(__file__).with_name('rain_runner.js')


def discover(client):
    code, data = client._medal_call('music.activeCenter.ActiveCenterZoneSvr', 'GetFloors',
                                  {'release': 1, 'withDuiba': True, 'kk': 'Zt0DV0'})
    if code != 0 or not isinstance(data, dict):
        raise gold.GoldenEggError('红包雨官方入口未确认')
    found = set()

    def walk(value):
        if isinstance(value, str):
            if value[:1] in '[{':
                try:
                    walk(json.loads(value))
                except ValueError:
                    pass
            if 'red_packet_rain_2304' in value:
                url = urlsplit(value)
                keys = parse_qs(url.query).get('rainkey', [])
                if (url.scheme == 'https' and url.hostname == 'y.qq.com'
                        and url.path == '/m/red_packet_rain_2304/index.html'
                        and len(keys) == 1 and re.fullmatch(r'[A-Za-z0-9_-]{1,150}', keys[0])):
                    found.add(keys[0])
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    walk(data.get('Floors', []))
    if len(found) > 1:
        raise gold.GoldenEggError('红包雨存在多个入口，未猜选活动')
    return next(iter(found), None)


class RainHTTP:
    def __init__(self, client, rainkey):
        from .core import MusicClient
        if not isinstance(rainkey, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,150}', rainkey):
            raise gold.GoldenEggError('红包雨活动标识未确认')

        class RainClient(MusicClient):
            def _comm(self):
                return {**super()._comm(), 'mesh_devops': 'Devops126767565'}
        self.client = RainClient(client.cookie)
        self.rainkey = rainkey

    def request(self, method, data):
        valid = type(data) is dict and data.get('RainKey') == self.rainkey
        if method == 'Raining':
            valid = valid and data == {'RainKey': self.rainkey}
        elif method == 'IncrChance':
            valid = valid and data == {'RainKey': self.rainkey, 'IncrType': 2} and type(data['IncrType']) is int
        elif method == 'DrawPrizes':
            valid = (valid and set(data) == {'RainKey', 'HitNum', 'HitStreakNum'}
                     and type(data['HitNum']) is int and 1 <= data['HitNum'] <= 1000
                     and type(data['HitStreakNum']) is int and data['HitStreakNum'] == 0)
        else:
            valid = False
        if not valid:
            raise gold.GoldenEggError('红包雨接口或参数未核实')
        code, response = self.client._medal_call(MODULE, method, data)
        if type(code) is not int or code != 0 or not isinstance(response, dict):
            raise gold.GoldenEggError('红包雨接口响应未确认', changed=method != 'Raining',
                                      error_source='api', error_code=code if type(code) is int else None)
        return response


def _object(value):
    if not isinstance(value, str) or len(value) > 300000:
        raise gold.GoldenEggError('红包雨配置结构未确认')
    return json.loads(value)


def _state(http, clock):
    raw = http.request('Raining', {'RainKey': http.rainkey})
    code = gold._number(raw.get('Code'))
    if code not in (10000, 20001):
        return {'code': code, 'left': 0}
    config = _object(raw.get('BaseConfig'))
    session = config.get('session') if isinstance(config, dict) else None
    if not isinstance(session, dict) or session.get('model') != '2':
        raise gold.GoldenEggError('红包雨时段规则尚未核实')
    rows = session.get('timeSegment')
    if not isinstance(rows, list) or not 1 <= len(rows) <= 24:
        raise gold.GoldenEggError('红包雨时段未确认')
    active = [row for row in rows if isinstance(row, dict) and type(row.get('status')) is int and row['status'] == 2]
    if len(active) != 1:
        raise gold.GoldenEggError('红包雨当前免费时段未确认')
    row = active[0]
    bounds = row.get('timeRangeTs')
    if not isinstance(bounds, list) or len(bounds) != 2:
        raise gold.GoldenEggError('红包雨时段边界未确认')
    start, end = (gold._number(value, positive=True) for value in bounds)
    now = gold._now(clock)
    left, maximum = gold._number(row.get('restChance')), gold._number(row.get('maxChance'))
    if not start <= now < end or not 0 <= left <= maximum <= 36:
        raise gold.GoldenEggError('红包雨免费次数或当前时间未确认')
    return {'code': code, 'left': left, 'start': start, 'end': end}


def _run_rules(node, source, mode):
    try:
        process = subprocess.run([str(node), str(RUNNER), mode, str(source)],
            capture_output=True, text=True, timeout=15, check=False,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if process.returncode != 0 or len(process.stdout) > 8000:
            raise ValueError
        data = json.loads(process.stdout)
        if not isinstance(data, dict) or data.get('rules_sha256') != DIGEST:
            raise ValueError
        if mode == 'check':
            if data.get('verified') is not True:
                raise ValueError
        else:
            if (data.get('method') != 'official_numerical_rules'
                    or not 6000 <= gold._number(data.get('duration_ms')) <= 12000
                    or not 100 <= gold._number(data.get('frames')) <= 1000
                    or not 1 <= gold._number(data.get('taps')) <= 100
                    or not 1 <= gold._number(data.get('hit_num')) <= 1000
                    or type(data.get('hit_streak_num')) is not int or data['hit_streak_num'] != 0
                    or not re.fullmatch(r'[0-9a-f]{64}', data.get('trace_sha256', ''))):
                raise ValueError
        return data
    except Exception:
        raise gold.GoldenEggError('红包雨本地数值规则运行未确认，未编造成绩') from None


def prepare_rules(directory=None):
    node = shutil.which('node')
    if not node or not RUNNER.is_file():
        raise gold.GoldenEggError('红包雨缺少本地数值运行环境')
    if directory is None:
        from app.paths import DATA_ROOT
        directory = DATA_ROOT / 'qq_tasks' / 'rain_assets'
    source = Path(directory) / (DIGEST + '.js')
    if not source.is_file():
        request = urllib.request.Request(SOURCE, headers={'User-Agent': gold._UA})
        with urllib.request.build_opener(gold._NoRedirect()).open(request, timeout=20) as response:
            raw = response.read(250001)
        if len(raw) > 250000 or hashlib.sha256(raw).hexdigest() != DIGEST:
            raise gold.GoldenEggError('红包雨官方数值规则版本未确认')
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(raw)
    if hashlib.sha256(source.read_bytes()).hexdigest() != DIGEST:
        raise gold.GoldenEggError('红包雨缓存规则版本未确认')
    _run_rules(node, source, 'check')
    return lambda: _run_rules(node, source, 'play')


def _award_amount(response):
    if not isinstance(response, dict) or gold._number(response.get('Code')) != 0:
        raise gold.GoldenEggError('红包雨结算未成功')
    prizes = _object(response.get('PrizeInfos'))
    rows = prizes.get('results') if isinstance(prizes, dict) else None
    if not isinstance(rows, list) or len(rows) > 50:
        raise gold.GoldenEggError('红包雨结算奖励清单未确认')
    total = 0
    for row in rows:
        info = row.get('info') if isinstance(row, dict) else None
        gifts = info.get('thePrize') if isinstance(info, dict) else None
        if (not isinstance(gifts, list) or len(gifts) != 1 or not isinstance(gifts[0], dict)
                or gold._number(gifts[0].get('prizeType')) != 128
                or not isinstance(gifts[0].get('cloudResourceID'), str)
                or not re.fullmatch(r'PR-Cloud-[A-Za-z0-9-]{1,100}', gifts[0]['cloudResourceID'])):
            raise gold.GoldenEggError('红包雨奖励资产类型未确认')
        amount = gold._number(gifts[0].get('sendPrizeNum'))
        if amount != gold._number(info.get('prizeTip')):
            raise gold.GoldenEggError('红包雨奖励数量与展示配置冲突')
        total += (gold._number(row.get('num')) * amount
                  * gold._number(info.get('prizeNum')))
    return gold._number(total)


def _credit(read_coin, baseline, amount, sleep, checks, interval):
    reads = {'confirmed': False, 'balances': [], 'errors': []}
    for attempt in range(checks):
        try:
            current = gold._number(read_coin())
            reads['balances'].append(current)
            reads['confirmed'] = current == baseline + amount
            if reads['confirmed'] or not baseline <= current <= baseline + amount:
                break
        except Exception as exc:
            reads['errors'].append(gold._safe_error(exc, 'coin_readback'))
        if attempt + 1 < checks:
            sleep(interval)
    return reads


def play_free(http, read_coin, journal, game, *, clock=time.time, sleep=time.sleep, max_rounds=36,
              credit_checks=3, credit_interval=1):
    result = {'state': 'unsupported', 'changed': False, 'verified': False,
              'played': 0, 'reward': 0, 'observed_coin_increase': 0,
              'pending_coin_increase': 0, 'reconciled': [], 'actions': [], 'errors': []}
    stage = 'eligibility'
    try:
        if type(max_rounds) is not int or not 1 <= max_rounds <= 36:
            raise gold.GoldenEggError('红包雨执行批次未确认')
        if (type(credit_checks) is not int or not 1 <= credit_checks <= 31
                or type(credit_interval) is not int or not 1 <= credit_interval <= 10):
            raise gold.GoldenEggError('红包雨到账核验范围未确认')
        before = _state(http, clock)
        result['before'] = result['last_confirmed'] = before
        balance = gold._number(read_coin())
        result['balance_before'] = result['last_balance'] = balance
        if before['code'] in (10000, 20001):
            binding = {'weekId': before['start'], 'dayId': before['end']}
            if journal.begin(binding) is not True:
                result['state'] = 'previous_submission'
                return result
            pending = journal.pending(binding)
            if pending:
                stage = 'previous_settlement_readback'
                if len(pending) != 1:
                    result['state'] = 'previous_submission'
                    return result
                marker, record = pending[0]
                evidence = record.get('evidence', {})
                if (evidence.get('settled') is not True
                        or evidence.get('window_start') != before['start']
                        or evidence.get('window_end') != before['end']
                        or evidence.get('left_after') != before['left']):
                    result['state'] = 'previous_submission'
                    return result
                baseline = gold._number(evidence.get('balance_before'))
                expected = gold._number(evidence.get('expected_coin_increase'))
                reads = _credit(read_coin, baseline, expected, sleep, credit_checks, credit_interval)
                result['previous_credit_readback'] = reads
                if reads['balances']:
                    result['last_balance'] = reads['balances'][-1]
                if not reads['confirmed']:
                    result['state'] = 'previous_submission'
                    return result
                fresh = _state(http, clock)
                if fresh != before:
                    result['state'] = 'previous_submission'
                    return result
                journal.confirm(marker, 'Lottery', evidence={**evidence, 'reward_verified': True})
                result['reconciled'].append({'verified': True, 'reward': expected,
                    'balance_before': baseline, 'balance_after': reads['balances'][-1]})
                balance = reads['balances'][-1]
        while before['code'] == 10000 and before['left'] > 0 and result['played'] < max_rounds:
            if gold._now(clock) + 45 >= before['end']:
                raise gold.GoldenEggError('红包雨临近时段结束，未开新局')
            stage = 'submission_journal'
            marker = journal.reserve({'weekId': before['start'], 'dayId': before['end']}, 'Lottery')
            if marker is None:
                result['state'] = 'previous_submission'
                return result
            if gold._now(clock) + 45 >= before['end']:
                raise gold.GoldenEggError('红包雨提交前已临近时段边界，未开局')
            action = {'verified': False, 'before': before, 'balance_before': balance, 'errors': []}
            result['actions'].append(action)
            stage = 'start'
            result['changed'] = True
            start = http.request('IncrChance', {'RainKey': http.rainkey, 'IncrType': 2})
            action['start_code'] = gold._number(start.get('Code'))
            stage = 'start_readback'
            started = _state(http, clock)
            action['after_start'] = result['latest'] = started
            if (action['start_code'] != 0 or started['code'] not in (10000, 20001)
                    or any(started[key] != before[key] for key in ('start', 'end'))
                    or started['left'] != before['left'] - 1):
                raise gold.GoldenEggError('红包雨免费开局扣次未独立确认')
            stage = 'actual_game'
            began = gold._now(clock)
            gameplay = game()
            action['gameplay'] = gameplay
            if (gold._now(clock) - began < 6 or gold._now(clock) + 5 >= before['end']
                    or type(gameplay) is not dict or gameplay.get('rules_sha256') != DIGEST
                    or gold._number(gameplay.get('duration_ms')) < 6000
                    or not 1 <= gold._number(gameplay.get('hit_num')) <= 1000
                    or type(gameplay.get('hit_streak_num')) is not int or gameplay['hit_streak_num'] != 0):
                raise gold.GoldenEggError('红包雨真实游戏时长或计数未确认')
            stage = 'settlement'
            response = http.request('DrawPrizes', {'RainKey': http.rainkey,
                'HitNum': gameplay['hit_num'], 'HitStreakNum': gameplay['hit_streak_num']})
            # Parse errors still proceed to independent readbacks, preserving assets.
            amount = None
            try:
                amount = _award_amount(response)
                action['expected_coin_increase'] = amount
            except Exception as exc:
                action['errors'].append(gold._safe_error(exc, 'reward_response'))
            stage = 'settlement_readback'
            after = None
            try:
                after = _state(http, clock)
                action['after'] = result['latest'] = after
            except Exception as exc:
                action['errors'].append(gold._safe_error(exc, 'state_readback'))
            valid = (after is not None and after['code'] in (10000, 20001)
                     and all(after[key] == started[key] for key in ('start', 'end', 'left')))
            evidence = {'settled': True, 'reward_verified': False,
                'window_start': before['start'], 'window_end': before['end'],
                'left_after': started['left'], 'balance_before': balance,
                'expected_coin_increase': amount}
            if valid and amount is not None and type(response) is dict and response.get('Code') == 0:
                # Save enough independently read state to verify delayed rewards
                # in a later run without replaying start or settlement.
                journal.write_evidence(marker, 'Lottery', evidence)
            if amount is not None:
                reads = _credit(read_coin, balance, amount, sleep, credit_checks, credit_interval)
            else:
                reads = _credit(read_coin, balance, 0, sleep, 1, credit_interval)
                reads['confirmed'] = False
            action['credit_readback'] = reads
            if reads['balances']:
                current = reads['balances'][-1]
                action['balance_after'] = result['last_balance'] = current
            credited = reads['confirmed']
            # Credit may arrive minutes later. Re-check the same slot and quota
            # before confirming or starting any following round.
            try:
                fresh_after = _state(http, clock)
                action['after_credit'] = result['latest'] = fresh_after
                valid = bool(valid and fresh_after == after)
            except Exception as exc:
                action['errors'].append(gold._safe_error(exc, 'state_after_credit'))
                valid = False
            action['verified'] = bool(credited and valid)
            action['settled'] = bool(valid and type(response) is dict and response.get('Code') == 0)
            if (amount is not None and 'balance_after' in action
                    and balance <= action['balance_after'] <= balance + amount):
                observed = action['balance_after'] - balance
                action['observed_coin_increase'] = observed
                result['observed_coin_increase'] += observed
                result['pending_coin_increase'] += amount - observed
            if not action['verified']:
                # A prior delayed grant could otherwise be misattributed to the
                # following game. Resolve this account balance before new writes.
                result['state'] = 'unconfirmed'
                return result
            result['played'] += 1
            result['reward'] += amount
            result['last_confirmed'] = after
            journal.confirm(marker, 'Lottery', evidence={
                **evidence, 'reward_verified': True, 'observed_coin_increase': observed})
            before, balance = after, current
            if before['left'] and result['played'] < max_rounds:
                sleep(1)
                fresh = _state(http, clock)
                if fresh != before:
                    raise gold.GoldenEggError('红包雨接续前状态变化，未继续开局')
                before = fresh
        result.update(state='quota_exhausted' if before['code'] in (10000, 20001) and not before['left']
                      else 'batch_limit' if before['code'] == 10000 else 'not_available', verified=True)
        return result
    except Exception as exc:
        result['errors'].append(gold._safe_error(exc, stage))
        result['state'] = 'unconfirmed' if result['changed'] else 'unsupported'
        if result['changed']:
            try:
                result['latest'] = _state(http, clock)
            except Exception as read_error:
                result['errors'].append(gold._safe_error(read_error, 'final_state'))
            try:
                result['last_balance'] = gold._number(read_coin())
            except Exception as read_error:
                result['errors'].append(gold._safe_error(read_error, 'final_balance'))
        return result
    finally:
        try:
            journal.close()
        except OSError as exc:
            result['errors'].append(gold._safe_error(exc, 'journal_close'))
            result.update(state='unconfirmed' if result['changed'] else 'unsupported', verified=False)


def perform_free_tasks(client, *, journal_dir=None, asset_dir=None, clock=time.time, sleep=time.sleep,
                       max_rounds=36, credit_checks=31, credit_interval=10):
    key = discover(client)
    if key is None:
        return {'state': 'not_available', 'changed': False, 'verified': True,
                'played': 0, 'reward': 0, 'actions': []}
    http = RainHTTP(client, key)
    before = _state(http, clock)
    if before['code'] not in (10000, 20001):
        return {'state': 'not_available' if before['code'] != 10000 else 'quota_exhausted',
                'changed': False, 'verified': True, 'played': 0, 'reward': 0,
                'actions': [], 'before': before}
    game = prepare_rules(asset_dir) if before['left'] else lambda: None
    coin = gold.GoldenEggHTTP(client.cookie, getattr(client, 'user_agent', gold._UA), clock=clock)
    if journal_dir is None:
        from app.paths import DATA_ROOT
        journal_dir = DATA_ROOT / 'qq_tasks' / 'rain_runs'
    namespace = hashlib.sha256(key.encode()).hexdigest()
    return play_free(http, lambda: gold.read_coin_balance(coin),
        Journal(client.uin, Path(journal_dir) / namespace), game,
        clock=clock, sleep=sleep, max_rounds=max_rounds,
        credit_checks=credit_checks, credit_interval=credit_interval)
