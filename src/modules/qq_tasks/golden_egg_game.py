"""金蛋零金币免费局，得到首份金币奖励后领取，不购买或复活。"""
from __future__ import annotations

import json
from pathlib import Path
import secrets
import time

from . import golden_egg as gold

_TASK_DAY_OFFSET = 8 * 3600


class FreeGameHTTP(gold.GoldenEggHTTP):
    """Only the documented free entry, one first-level choice and its claim."""

    def __init__(self, *args, **kwargs):
        self._game_writes = set()
        self._ticket = None
        super().__init__(*args, **kwargs)

    def request(self, path, data):
        method = path.removeprefix(gold._API) if isinstance(path, str) else ''
        if method in ('Cfg', 'SignInInfo'):
            return super().request(path, data)
        valid = False
        if method == 'Status':
            valid = type(data) is dict and data == {'st': 1} and type(data['st']) is int
        elif method == 'Ticket':
            valid = type(data) is dict and data == {} and not self._game_writes
        elif method == 'FreePlay':
            valid = (type(data) is dict and set(data) == {'tid'}
                     and self._ticket is not None and data['tid'] == self._ticket
                     and self._game_writes == {'Ticket'})
        elif method == 'Smash':
            valid = (type(data) is dict and set(data) == {'level', 'site', 'skin_version'}
                     and type(data['level']) is int and data['level'] == 1
                     and type(data['site']) is int and 0 <= data['site'] <= 3
                     and type(data['skin_version']) is int and 0 <= data['skin_version'] <= 2**31-1
                     and self._game_writes == {'Ticket', 'FreePlay'})
        elif method == 'ReceiveAwards':
            valid = (type(data) is dict and data == {}
                     and self._game_writes == {'Ticket', 'FreePlay', 'Smash'})
        if not valid or path != gold._API + method:
            raise gold.GoldenEggError('金蛋免费局接口或顺序未确认')
        changed = method not in ('Status', 'Ticket')
        if method != 'Status':
            if method in self._game_writes:
                raise gold.GoldenEggError('金蛋免费局禁止重放', changed=changed)
            self._game_writes.add(method)
        response = self._authenticated_post(path, data, changed=changed)
        if method == 'Ticket':
            self._ticket = _ticket_id(response)
        return response


def _ticket_id(response):
    tid = response.get('tid') if type(response) is dict else None
    if (type(tid) is not str or not 1 <= len(tid) <= 512
            or any(not 32 <= ord(char) < 127 for char in tid)):
        raise gold.GoldenEggError('金蛋免费局流水未确认')
    return tid


def _config(data):
    ctg = data.get('ctg') if isinstance(data, dict) else None
    if not isinstance(ctg, dict):
        raise gold.GoldenEggError('金蛋免费档位未确认')
    entries = ctg.get('beginOptList')
    if isinstance(entries, str):
        entries = json.loads(entries)
    if (not isinstance(entries, list) or not entries
            or any(not isinstance(row, dict) for row in entries)):
        raise gold.GoldenEggError('金蛋免费档位未确认')
    free = [row for row in entries if type(row.get('gear')) is int and row['gear'] == -2]
    if (len(free) != 1 or type(free[0].get('coin_price')) is not int
            or free[0]['coin_price'] != 0):
        raise gold.GoldenEggError('金蛋免费局并非明确零金币价格')
    level = ctg.get('levelOpt')
    if isinstance(level, str):
        level = json.loads(level)
    if (not isinstance(level, dict) or gold._number(level.get('total'), positive=True) > 100):
        raise gold.GoldenEggError('金蛋关卡规则未确认')
    gifts = data.get('gm')
    if not isinstance(gifts, dict) or not 1 <= len(gifts) <= 100:
        raise gold.GoldenEggError('金蛋奖励配置未确认')
    for reward in gifts:
        gold._coin_amount(data, ((gold._number(reward, positive=True), 1),))
    skin = gold._number(data.get('skinVersion'))
    if skin > 2**31-1:
        raise gold.GoldenEggError('金蛋皮肤版本未确认')
    return skin


def _status(http):
    data = http.request(gold._API + 'Status', {'st': 1})
    if not isinstance(data, dict) or not isinstance(data.get('rewards'), list):
        raise gold.GoldenEggError('金蛋免费局独立状态未确认')
    return {'balance': gold._number(data.get('coinCnt')),
            'status': gold._number(data.get('status')),
            'free': gold._number(data.get('dayFreePlayCnt')),
            'level': gold._number(data.get('level')),
            'ab': gold._number(data.get('abDisplay')),
            'rewards': data['rewards'], 'play': data.get('playInfo'),
            'boom': data.get('boomInfo')}


def _coin_game_mode(state):
    play = state['play']
    # FreePlay starts the ordinary coin game (gear -1). The UI's zero-price
    # offer has gear -2. Actual free provenance comes from FreePlay, exact quota
    # consumption and unchanged coin balance, rather than the playing gear.
    return isinstance(play, dict) and type(play.get('gear')) is int and play['gear'] == -1


def _first_reward(rows):
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise gold.GoldenEggError('金蛋首份奖励未确认')
    row = rows[0]
    if gold._number(row.get('level'), positive=True) != 1:
        raise gold.GoldenEggError('金蛋奖励关卡未确认')
    return _chosen_reward(row)


def _chosen_reward(row):
    if not isinstance(row, dict):
        raise gold.GoldenEggError('金蛋本次奖励未确认')
    return ((gold._number(row.get('rewardId'), positive=True),
             gold._number(row.get('rewardCnt'), positive=True)),)


def _view(state):
    return {key: state[key] for key in ('balance', 'status', 'free', 'level', 'ab')}


def _reserve(client, day, directory):
    if directory is None:
        from app.paths import DATA_ROOT
        directory = DATA_ROOT / 'qq_tasks' / 'golden_egg_game_runs'
    return gold._reserve_submission(client, day, Path(directory))


def _check_time(clock, began, day):
    now = gold._now(clock)
    if not began <= now <= began+300 or int((now+_TASK_DAY_OFFSET)//86400) != day:
        raise gold.GoldenEggError('金蛋免费局已跨任务日或时间未确认')


def play_free_game(http, *, reserve, clock=time.time, sleep=time.sleep, choose=secrets.randbelow):
    """Use one zero-price opportunity, cash out the first prize, never retry writes."""
    readback = {'errors': []}
    result = {'state': 'unsupported', 'changed': False, 'verified': False,
              'played': 0, 'claimed': 0, 'reward': 0, 'readback': readback}
    stage = 'eligibility'
    try:
        began = gold._now(clock)
        info = gold._info(http.request(gold._API + 'SignInInfo', {}), gold._now(clock))
        # The free-game API provides quota without a dated key. Use the
        # project's existing Beijing business day. Sign-in retains its own UTC rule.
        day = (info['ts']+_TASK_DAY_OFFSET) // 86400
        readback['task_day'] = day
        before = _status(http)
        readback['before'] = _view(before)
        if before['status'] != 0 or before['rewards'] or before['play'] is not None:
            result['state'] = 'existing_game'
            return result
        if before['free'] == 0:
            result['state'] = 'quota_exhausted'
            return result
        if before['ab'] != 2 or before['free'] != 1 or before['level'] != 0:
            raise gold.GoldenEggError('金蛋免费局资格未确认')
        stage = 'config'
        config = http.request(gold._API + 'Cfg', dict(gold._CFG))
        skin = _config(config)
        site = choose(4)
        if type(site) is not int or not 0 <= site <= 3:
            raise gold.GoldenEggError('金蛋选择位置未确认')
        _check_time(clock, began, day)
        stage = 'ticket'
        # tmeAsyncRequestWithSign normalizes the caller's null to an object.
        ticket = http.request(gold._API+'Ticket', {})
        tid = _ticket_id(ticket)
        _check_time(clock, began, day)
        stage = 'journal'
        if reserve(day) is not True:
            result['state'] = 'previous_submission'
            return result
        stage = 'start'
        _check_time(clock, began, day)
        result['changed'] = True
        http.request(gold._API+'FreePlay', {'tid': tid})
        stage = 'start_readback'
        started = _status(http)
        readback['started'] = _view(started)
        if (started['balance'] != before['balance'] or not _coin_game_mode(started)
                or started['status'] != 1 or started['level'] != 1 or started['rewards']
                or started['free'] != before['free']-1):
            raise gold.GoldenEggError('金蛋零费用开局尚未独立确认')
        result['played'] = 1
        stage = 'smash'
        sleep(1)
        _check_time(clock, began, day)
        response = http.request(gold._API+'Smash', {'level': 1, 'site': site, 'skin_version': skin})
        # Only the user's selected egg is consumed. Other eggs do not inform choices.
        smash = response.get('smashRes') if isinstance(response, dict) else None
        if not isinstance(smash, dict):
            raise gold.GoldenEggError('金蛋本次选择响应未确认')
        outcome = gold._number(smash.get('st'))
        if outcome not in (0, 1):
            raise gold.GoldenEggError('金蛋本次选择结果未确认')
        stage = 'smash_readback'
        smashed = _status(http)
        readback['after_choice'] = _view(smashed)
        if (smashed['balance'] != before['balance'] or not _coin_game_mode(smashed)
                or smashed['free'] != before['free']-1):
            raise gold.GoldenEggError('金蛋选择后的金币或免费档位改变')
        if outcome == 0:
            if (smashed['status'] != 3 or smashed['rewards']
                    or not isinstance(smashed['boom'], dict)
                    or gold._number(smashed['boom'].get('site')) != site):
                raise gold.GoldenEggError('金蛋失败状态尚未独立确认')
            result.update(state='awaiting_ad_revive', verified=True)
            return result
        rewards = _chosen_reward(smash)
        if (smashed['status'] != 1 or _first_reward(smashed['rewards']) != rewards
                or smashed['level'] not in (1, 2)):
            raise gold.GoldenEggError('金蛋首份奖励尚未独立确认')
        amount = gold._coin_amount(config, rewards)
        readback['expected_reward'] = amount
        stage = 'claim'
        sleep(1)
        _check_time(clock, began, day)
        http.request(gold._API+'ReceiveAwards', {})
        stage = 'claim_readback'
        readback['claim_readbacks'] = []
        confirmed = False
        for attempt in range(3):
            if attempt:
                sleep(attempt)
            after = _status(http)
            readback['after_claim'] = _view(after)
            readback['claim_readbacks'].append(_view(after))
            confirmed = (after['balance'] == before['balance']+amount and after['status'] == 0
                         and not after['rewards'] and after['free'] == before['free']-1)
            if confirmed or after['balance'] not in (before['balance'], before['balance']+amount):
                break
        if not confirmed:
            raise gold.GoldenEggError('金蛋首份奖励或免费次数未核实')
        result.update(state='claimed', verified=True, claimed=1, reward=amount)
        return result
    except Exception as exc:
        readback['errors'].append(gold._safe_error(exc, stage))
        result['state'] = 'unconfirmed' if result['changed'] else 'unsupported'
        # A failed response never causes a second write. Preserve an independent
        # current state when possible, including consumed quota or received coins.
        if result['changed']:
            try:
                readback['latest'] = _view(_status(http))
            except Exception as read_error:
                readback['errors'].append(gold._safe_error(read_error, 'final_readback'))
        return result


def perform_free_game(client, *, journal_dir=None, clock=time.time, sleep=time.sleep, choose=secrets.randbelow):
    http = FreeGameHTTP(client.cookie, getattr(client, 'user_agent', gold._UA), clock=clock)
    return play_free_game(http, reserve=lambda day: _reserve(client, day, journal_dir),
                          clock=clock, sleep=sleep, choose=choose)
