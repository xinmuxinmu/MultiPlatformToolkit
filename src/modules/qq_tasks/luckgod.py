"""迎财神普通签到和服务端免费抽取，不请求广告或消耗金币。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import time

from . import golden_egg as gold

API = '/xian_gglb.Api/'
_PLACEMENT = '30204501'


def _device(openid):
    # Official getDeviceInfo defaults when no native bridge supplies hardware data.
    return {**dict.fromkeys(('ip', 'mac', 'imei', 'idfa', 'idfv', 'mobleQUA',
                             'udid', 'qimei36', 'deviceInfo'), ''),
            'mobileFlag': 0, 'uuid': openid}


class LuckGodHTTP(gold.GoldenEggHTTP):
    APP_ID = '30000025'
    REFERER = 'https://game.y.qq.com/tmegames/luckgodqm/index.html'

    def request(self, path, data):
        method = path.removeprefix(API) if isinstance(path, str) else ''
        valid = type(data) is dict and path == API + method
        if method in ('Info', 'TaskList'):
            valid = valid and data == {}
        elif method in ('SignIn', 'Lottery'):
            expected = {'adToken': '', 'adPosId': '' if method == 'SignIn' else _PLACEMENT,
                        'device': _device(self.session['openid'])}
            if method == 'SignIn':
                expected['signType'] = 1
            valid = valid and data == expected and (method != 'SignIn'
                        or type(data.get('signType')) is int)
            valid = valid and type(data.get('device', {}).get('mobileFlag')) is int
        else:
            valid = False
        if not valid:
            raise gold.GoldenEggError('迎财神接口或参数不在已核实范围')
        return self._authenticated_post(path, data, changed=method in ('SignIn', 'Lottery'))

    def ordinary_body(self, method):
        body = {'adToken': '', 'adPosId': '' if method == 'SignIn' else _PLACEMENT,
                'device': _device(self.session['openid'])}
        if method == 'SignIn':
            body['signType'] = 1
        return body


def _task(data):
    if not isinstance(data, dict) or type(data.get('complete')) is not bool:
        raise gold.GoldenEggError('迎财神内部任务状态未确认')
    return {key: gold._number(data.get(key))
            for key in ('tid', 'targetScore', 'curScore', 'maxTid')} | {
                'complete': data['complete']}


def _info(data, clock):
    if not isinstance(data, dict):
        raise gold.GoldenEggError('迎财神状态未确认')
    now = gold._now(clock)
    out = {key: gold._number(data.get(key)) for key in
           ('ts', 'refreshTs', 'weekId', 'dayId', 'freeCnt', 'adCnt', 'abShow')}
    sign = data.get('signStatus')
    if (abs(out['ts'] - now) > 300 or not now < out['refreshTs'] <= now + 90000
            or not isinstance(sign, dict) or type(sign.get('today')) is not bool):
        raise gold.GoldenEggError('迎财神任务日或签到状态未确认')
    out['sign_day'] = gold._number(sign.get('day'))
    out['signed'] = sign['today']
    if type(data.get('guideOver')) is not bool:
        raise gold.GoldenEggError('迎财神新手状态未确认')
    out['guideOver'] = data['guideOver']
    if out['sign_day'] > 7 or gold._number(sign.get('todayEndTs')) != out['refreshTs']:
        raise gold.GoldenEggError('迎财神签到日期未确认')
    out['task'] = _task(data.get('curTask'))
    return out


def _coins(rows):
    if not isinstance(rows, list) or len(rows) > 100:
        raise gold.GoldenEggError('迎财神奖励清单未确认')
    total = 0
    for row in rows:
        if (not isinstance(row, dict) or row.get('name') != '金币'
                or not isinstance(row.get('id'), str)
                or not re.fullmatch(r'PR-Cloud-[A-Za-z0-9-]{1,100}', row['id'])
                or gold._number(row.get('pType')) != 128
                or gold._number(row.get('price')) != 0):
            raise gold.GoldenEggError('迎财神奖励资产类型未确认')
        total += gold._number(row.get('qua'))
    return gold._number(total)


def _response_coins(data):
    if not isinstance(data, dict):
        raise gold.GoldenEggError('迎财神执行响应未确认')
    total = _coins(data.get('rewards', []))
    tasks = data.get('completeTasks', [])
    if not isinstance(tasks, list) or len(tasks) > 100:
        raise gold.GoldenEggError('迎财神内部奖励未确认')
    for task in tasks:
        if not isinstance(task, dict):
            raise gold.GoldenEggError('迎财神内部奖励未确认')
        total += _coins(task.get('rewards'))
    return gold._number(total)


def _sign_preview(raw, before):
    day = before['sign_day'] + 1
    rows = raw.get('signRewardList')
    if not isinstance(rows, list) or len(rows) != 7 or not 1 <= day <= 7:
        raise gold.GoldenEggError('迎财神普通签到奖励未确认')
    row = rows[day - 1]
    if (not isinstance(row, dict) or gold._number(row.get('day')) != day
            or gold._number(row.get('score')) != 0):
        # Score-bearing days can complete internal tasks. Keep them pending until
        # their exact score and reward rollover contract has been verified.
        raise gold.GoldenEggError('迎财神签到积分奖励链尚未核实')
    return day, _coins(row.get('rewards')), gold._number(row.get('freeCnt'))


def _same_day(before, after):
    return all(before[key] == after[key] for key in ('dayId', 'weekId', 'refreshTs'))


def _check_time(before, began, clock):
    now = gold._now(clock)
    if not began <= now <= began + 300 or now + 15 >= before['refreshTs']:
        raise gold.GoldenEggError('迎财神已临近任务日边界或运行超时')


class Journal:
    """Account/server-day reservations persist before writes, including timeouts."""

    def __init__(self, account, directory=None):
        if not re.fullmatch(r'[1-9][0-9]{0,19}', str(account)):
            raise gold.GoldenEggError('迎财神账号未确认')
        if directory is None:
            from app.paths import DATA_ROOT
            directory = DATA_ROOT / 'qq_tasks' / 'luckgod_runs'
        self.account = str(account)
        self.directory = Path(directory)
        self.lease = None

    def _folder(self, before):
        binding = [self.account, before['weekId'], before['dayId']]
        key = hashlib.sha256(json.dumps(binding, separators=(',', ':')).encode()).hexdigest()
        folder = self.directory / key
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def begin(self, before):
        folder = self._folder(before)
        if self.lease is None:
            lease = folder / 'active.lock'
            try:
                with lease.open('x', encoding='utf-8') as handle:
                    handle.write('{}')
            except FileExistsError:
                return False
            self.lease = lease
        return True

    def pending(self, before):
        folder = self._folder(before)
        return [(path, row) for path in sorted(folder.glob('*.json'))
                if (row := json.loads(path.read_text('utf-8'))).get('confirmed') is not True]

    def reserve(self, before, kind):
        folder = self._folder(before)
        if self.begin(before) is not True:
            return None
        existing = sorted(folder.glob('*.json'))
        for path in existing:
            if json.loads(path.read_text('utf-8')).get('confirmed') is not True:
                return None
        name = 'signin' if kind == 'SignIn' else 'draw_' + str(len(existing)).zfill(4)
        path = folder / (name + '.json')
        try:
            with path.open('x', encoding='utf-8') as handle:
                json.dump({'confirmed': False, 'kind': kind}, handle)
        except FileExistsError:
            return None
        return path

    def close(self):
        if self.lease is not None:
            self.lease.unlink(missing_ok=True)
            self.lease = None

    def confirm(self, marker, kind, *, evidence=None):
        # A failed local update leaves a pending marker and blocks another write.
        record = {'confirmed': True, 'kind': kind}
        if evidence is not None:
            record['evidence'] = evidence
        self._write_record(marker, record)

    def write_evidence(self, marker, kind, evidence):
        self._write_record(marker, {'confirmed': False, 'kind': kind, 'evidence': evidence})

    def _write_record(self, marker, record):
        temp = marker.with_suffix('.tmp')
        temp.write_text(json.dumps(record), 'utf-8')
        # Windows may briefly deny replacement of a recently read file. Retry
        # only the local atomic replacement, leaving all HTTP writes untouched.
        for attempt in range(5):
            try:
                temp.replace(marker)
                return
            except PermissionError as exc:
                if getattr(exc, 'winerror', None) not in (5, 32, 33) or attempt == 4:
                    raise
                time.sleep(0.025 * 2**attempt)


def _readback(http, read_coin, before, balance, expected, clock, sleep):
    reads = {'errors': [], 'state_confirmed': False, 'balance_confirmed': False}
    after = None
    try:
        after = _info(http.request(API + 'Info', {}), clock)
        reads['after'] = after
        reads['same_day'] = _same_day(before, after)
    except Exception as exc:
        reads['errors'].append(gold._safe_error(exc, 'info_readback'))
    # Attempt balance even when Info or response parsing failed. Only getters retry.
    for attempt in range(3):
        try:
            current = gold._number(read_coin())
            reads['balance_after'] = current
            if expected is not None and current == balance + expected:
                reads['balance_confirmed'] = True
                break
            if expected is None or current != balance:
                break
        except Exception as exc:
            reads['errors'].append(gold._safe_error(exc, 'coin_readback'))
        if attempt < 2:
            sleep(attempt + 1)
    return after, reads


def run_free(http, read_coin, journal, *, clock=time.time, sleep=time.sleep, max_draws=20):
    """Claim an ordinary sign-in and verified owned free draws, with no write retries."""
    result = {'state': 'unsupported', 'changed': False, 'verified': False,
              'signed': 0, 'draws': 0, 'reward': 0, 'actions': [], 'errors': [], 'pending': []}
    stage = 'eligibility'
    try:
        if type(max_draws) is not int or not 0 <= max_draws <= 20:
            raise gold.GoldenEggError('迎财神批次范围未确认')
        began = gold._now(clock)
        raw = http.request(API + 'Info', {})
        before = _info(raw, clock)
        result['before'] = before
        result['last_confirmed'] = before
        result['balance_before'] = result['last_balance'] = gold._number(read_coin())
        sign_pending = not before['signed']
        while sign_pending or (before['freeCnt'] > 0 and result['draws'] < max_draws):
            kind = 'SignIn' if sign_pending else 'Lottery'
            stage = kind + '_qualification'
            expected = None
            if sign_pending:
                if before['abShow'] < 2:
                    raise gold.GoldenEggError('迎财神普通签到入口未开放')
                try:
                    day, expected, extra_free = _sign_preview(raw, before)
                except gold.GoldenEggError:
                    result['pending'].append('ordinary_signin_reward_chain_unverified')
                    sign_pending = False
                    # The owned free-draw branch is independent of the ordinary
                    # sign reward type. Keep verified draws available.
                    continue
            else:
                if before['freeCnt'] < 1:
                    raise gold.GoldenEggError('迎财神免费次数不足')
            _check_time(before, began, clock)
            stage = 'submission_journal'
            marker = journal.reserve(before, kind)
            if marker is None:
                result['state'] = 'previous_submission'
                return result
            _check_time(before, began, clock)
            action = {'kind': kind, 'verified': False, 'before': before,
                      'balance_before': result['last_balance'], 'errors': []}
            result['actions'].append(action)
            response = None
            result['changed'] = True
            stage = kind + '_response'
            response_valid = False
            try:
                response = http.request(API + kind, http.ordinary_body(kind))
                amount = _response_coins(response)
                if kind == 'SignIn':
                    # Ordinary sign reward comes from signRewardList. SignIn
                    # returns day/needUpd and only additional completed-task rewards.
                    response_valid = (gold._number(response.get('day')) == day
                                      and 'rewards' not in response
                                      and isinstance(response.get('completeTasks'), list))
                    expected += amount
                else:
                    outcome = response.get('result')
                    if not isinstance(outcome, str) or re.fullmatch(r'[A-G]{3}', outcome) is None:
                        raise gold.GoldenEggError('迎财神服务端抽取结果未确认')
                    expected = amount
                    action.update(outcome=outcome, score=gold._number(response.get('score')))
                    response_valid = True
                action['expected_coin_increase'] = expected
            except Exception as exc:
                action['errors'].append(gold._safe_error(exc, stage))
            after, reads = _readback(http, read_coin, before, result['last_balance'],
                                     expected, clock, sleep)
            action['readback'] = reads
            if 'balance_after' in reads:
                result['last_balance'] = reads['balance_after']
            if after is not None:
                result['latest'] = after
                try:
                    if kind == 'SignIn':
                        state_valid = (after['signed'] and after['sign_day'] == day
                                       and after['freeCnt'] == before['freeCnt'] + extra_free
                                       and after['task'] == before['task'])
                    else:
                        bonus = 0
                        if response['result'] == 'DDD':
                            rules = raw.get('rules', [])
                            bonus_rows = [r for r in rules if r.get('result') == 'DDD']
                            if len(bonus_rows) != 1:
                                raise gold.GoldenEggError('迎财神额外免费次数规则未确认')
                            bonus = gold._number(bonus_rows[0].get('qua'))
                        # The official tutorial's first lottery skips free-count
                        # consumption. The server must advance guideOver itself.
                        consumed = 1 if before['guideOver'] else 0
                        state_valid = (after['guideOver'] is True
                            and after['freeCnt'] == before['freeCnt'] - consumed + bonus
                            and after['freeCnt'] == gold._number(response.get('freeCnt'))
                            and after['adCnt'] == gold._number(response.get('adCnt'))
                            and after['signed'] == before['signed']
                            and after['sign_day'] == before['sign_day']
                            and after['task'] == _task(response.get('curTask'))
                            and all(after[k] == gold._number(response.get(k))
                                    for k in ('dayId', 'weekId')))
                    reads['state_confirmed'] = bool(state_valid and reads.get('same_day')
                                                   and after['adCnt'] == before['adCnt'])
                except Exception as exc:
                    reads['errors'].append(gold._safe_error(exc, 'state_comparison'))
            action['response_confirmed'] = response_valid
            action['verified'] = bool(response_valid and reads['state_confirmed']
                                      and reads['balance_confirmed'])
            if not action['verified']:
                result['state'] = 'unconfirmed'
                return result
            result['reward'] += expected
            result['signed' if kind == 'SignIn' else 'draws'] += 1
            result['last_confirmed'] = after
            stage = 'journal_confirmation'
            journal.confirm(marker, kind)
            before = after
            sign_pending = False
            if before['freeCnt'] and result['draws'] < max_draws:
                # Re-read the official rules and quota before the next write.
                sleep(1)
                raw = http.request(API + 'Info', {})
                fresh = _info(raw, clock)
                if fresh != before and any(fresh[k] != before[k] for k in
                        ('dayId', 'weekId', 'refreshTs', 'freeCnt', 'adCnt', 'signed',
                         'sign_day', 'task', 'guideOver')):
                    raise gold.GoldenEggError('迎财神接续前状态变化，已停止')
                before = fresh
        result.update(state='completed' if before['freeCnt'] == 0 else 'batch_limit', verified=True)
        if result['pending']:
            result.update(state='partial', verified=False)
        return result
    except Exception as exc:
        result['errors'].append(gold._safe_error(exc, stage))
        result['state'] = 'unconfirmed' if result['changed'] else 'unsupported'
        return result
    finally:
        try:
            journal.close()
        except OSError as exc:
            result['errors'].append(gold._safe_error(exc, 'journal_close'))
            result['state'] = 'unconfirmed' if result['changed'] else 'unsupported'
            result['verified'] = False


def perform_free_tasks(client, *, journal_dir=None, clock=time.time, sleep=time.sleep, max_draws=20):
    http = LuckGodHTTP(client.cookie, getattr(client, 'user_agent', gold._UA), clock=clock)
    coin = gold.GoldenEggHTTP(client.cookie, getattr(client, 'user_agent', gold._UA), clock=clock)
    return run_free(http, lambda: gold.read_coin_balance(coin),
                    Journal(client.uin, journal_dir), clock=clock, sleep=sleep, max_draws=max_draws)
