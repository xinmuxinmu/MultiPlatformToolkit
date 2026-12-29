"""Read-only status of embedded free rewards and every lyric-card task."""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

from modules.qq_tasks import blind_box, card_collect, card_tasks


def medal_box_task_status(client, medal_id, tasks):
    """Read internal stages from this medal's verified task entry, without reports."""
    medal = str(medal_id)
    if not re.fullmatch(r'[1-9][0-9]{0,18}', medal) or not isinstance(tasks, list):
        raise blind_box.BlindBoxError('欧气盲盒任务入口未确认')
    boxes = [row for row in tasks if isinstance(row, dict)
             and row.get('type') == 'watch_ads_blind_box_singer']
    if len(boxes) != 1:
        raise blind_box.BlindBoxError('欧气盲盒任务入口未确认')
    try:
        url = urlsplit(boxes[0].get('url'))
        query = parse_qs(url.query, keep_blank_values=True)
        singer = query.get('singer_id', [])
        valid = (url.scheme == 'https' and url.hostname == 'y.qq.com'
                 and url.port in (None, 443) and not url.username and not url.password
                 and not url.fragment and url.path == '/m/client/medal_blind_box/index.html'
                 and query.get('medal_id') == [medal] and len(singer) == 1
                 and re.fullmatch(r'[1-9][0-9]{0,18}', singer[0]))
    except (AttributeError, TypeError, ValueError):
        valid = False
    if not valid:
        raise blind_box.BlindBoxError('欧气盲盒入口与当前勋章未匹配')
    data = blind_box._call(client, 'music.medalHall.MedalTaskSrv', 'GetLadderTaskInfo',
                           {'MedalID': medal, 'From': 3, 'GroupKeyType': 0, 'GroupKey': singer[0]})
    info = data.get('Info')
    ladders = info.get('Ladders') if isinstance(info, dict) else None
    if type(data.get('Ret')) is not int or data['Ret'] != 0 or not isinstance(ladders, list) or not ladders:
        raise blind_box.BlindBoxError('欧气盲盒内部阶段未确认')
    stages = []
    for index, ladder in enumerate(ladders):
        conditions = ladder.get('Conditions') if isinstance(ladder, dict) else None
        if not isinstance(conditions, list) or not conditions:
            raise blind_box.BlindBoxError('欧气盲盒内部条件未确认')
        views = []
        for condition in conditions:
            if not isinstance(condition, dict):
                raise blind_box.BlindBoxError('欧气盲盒内部条件未确认')
            finish, need = (card_tasks._count(condition.get(key)) if type(condition.get(key)) is int else None
                            for key in ('AchievedTimes', 'TotalTimes'))
            known = condition.get('Type') == 'watch_ads_blind_box_singer'
            verified = known and finish is not None and need is not None and need > 0 and finish <= need
            views.append({'type': 'watch_ads_blind_box_singer' if known else None,
                          'finish': finish, 'need': need, 'verified': verified,
                          'done': verified and finish == need})
        # Status=1 also occurs on a stage with 0/1 progress. Only the actual
        # condition counters establish internal-stage completion.
        stages.append({'index': index + 1, 'conditions': views,
                       'verified': all(view['verified'] for view in views),
                       'done': all(view['done'] for view in views)})
    finish, need = sum(stage['done'] for stage in stages), len(stages)
    unknown = sum(not stage['verified'] for stage in stages)
    suffix = (f'，其中 {unknown} 个阶段待核对' if unknown else
              '，盲盒票数和领取状态另行核对' if finish == need else
              '，真实广告流程尚未接通')
    return {'verified': not unknown, 'finish': finish, 'need': need, 'stages': stages,
            'all_stages_done': finish == need and not unknown, 'reward_verified': False,
            'msg': f'欧气盲盒内部阶段 {finish}/{need}' + suffix}


def daily_guard_status(client, medal_id):
    data = blind_box._call(client, 'music.medalHall.MedalSignInSrv',
                           'GetSignInDetailPage', {'MedalID': str(medal_id)})
    signed, bonus = data.get('HasSignIn'), data.get('DoubleADVisitStatus')
    if type(signed) is not int or signed not in (0, 1) or type(bonus) is not int or bonus not in (0, 1):
        raise blind_box.BlindBoxError('每日守护广告奖励状态未确认')
    amount = blind_box._count(data.get('DoubleADVisitFanValue'))
    return {'signed': signed == 1, 'ad_bonus_done': bonus == 1,
            'ad_bonus_value': amount, 'reward_verified': False,
            'msg': ('每日守护广告奖励服务端标记已领取' if bonus == 1
                    else f'每日守护广告奖励未领取，配置为 {amount} 乐迷值，HTTP 广告流程尚未接通')}


def _view(task):
    kind = task.get('TaskType')
    finish, need = card_tasks._count(task.get('AchievedTimes')), card_tasks._count(task.get('TotalTimes'))
    name = task.get('Title') or task.get('TaskName') or '歌词卡任务'
    if not isinstance(name, str) or len(name) > 300 or '://' in name:
        name = '歌词卡任务'
    row = {'name': name, 'type': kind if type(kind) is int else None,
           'finish': finish, 'need': need, 'done': False,
           'free': not (type(kind) is int and kind == 1),
           'completion_verified': type(kind) is int and finish is not None and need is not None and need > 0,
           'verified': finish is not None and need is not None and type(kind) is int}
    if not row['verified']:
        row.update(state='unknown', reason='任务状态不完整，保留待核对')
    elif kind == 1:
        row.update(state='paid', reason='开通会员需要付款，未执行')
    elif need > 0 and finish >= need:
        row.update(state='done', done=True, reason='服务端任务进度已完成')
    else:
        reasons = {2: '普通视频条件上报由现有执行器处理，实际播放和奖励分别核对',
                   3: '尚未验证网页收听计入此任务的流程',
                   4: '收藏动作需按真实歌曲入口接入',
                   5: '需要真实好友首次抽卡，不创建虚假受邀账号',
                   6: '当前跳转任务尚未接入已验证的 HTTP 访问流程',
                   7: '广告子任务及盲盒票数单独核对',
                   14: '翻卡免费次数与广告增加次数单独核对',
                   15: '卡了个卡使用专用游戏次数，0/0 不表示已完成',
                   16: '星光矿工使用专用体力，0/0 不表示已完成'}
        row.update(state='pending', reason=reasons.get(kind, '新增免费任务尚无可验证执行流程'))
    return row


def card_pool_status(client, pool_id, *, inspect_games=True, executions=None):
    pool = card_tasks._pool(pool_id)
    balance = card_tasks._home(client, pool)
    tasks = card_tasks._tasks(client, pool)
    views = [_view(task) for task in tasks]
    errors = []
    # The two special game rows deliberately have 0/0 counters. A verified
    # result from this invocation can establish completion for this pool.
    # Persisted results without account/day binding are never imported here.
    for view in views:
        name, flag = {15: ('match', 'cleared'), 16: ('miner', 'settled')}.get(view['type'], ('', ''))
        evidence = (executions or {}).get(name) if isinstance(executions, dict) else None
        if (view['need'] == 0 and isinstance(evidence, dict)
                and type(evidence.get('played')) is int and evidence['played'] > 0
                and all(evidence.get(key) is True for key in ('ok', 'verified', flag))):
            view.update(state='done', done=True, completion_verified=True,
                        reason='本轮专用 HTTP 游戏结果和奖励已独立核对')
    if any(v['type'] == 7 for v in views):
        try:
            context = blind_box.card_box_state(client, pool, tasks)
            state = context[0]
            for view in views:
                if view['type'] != 7:
                    continue
                view['blind'] = state
                if state['drawn_today']:
                    view.update(state='done', done=True, completion_verified=True, reason='盲盒服务端标记今天已领取')
                elif state['tickets']:
                    view.update(state='claimable', done=False, reason='已有盲盒票，由免费领取流程处理')
                else:
                    view.update(state='pending', done=False,
                                reason=f"广告子进度 {state['finish']}/{state['need']}，可用盲盒票 0")
        except (blind_box.BlindBoxError, card_tasks.CardTaskError):
            errors.append('歌词卡盲盒子状态回读失败')
            for view in views:
                if view['type'] == 7:
                    view.update(state='unknown', done=False, verified=False, completion_verified=False, reason=errors[-1])
    if inspect_games:
        from modules.qq_tasks import flip_games, match_card_game, miner_http
        readers = {14: lambda: flip_games._state(client, pool, 'medalcard')['free'],
                   15: lambda: match_card_game._start_page(match_card_game.MatchCardHTTP(client), pool)['remaining'],
                   16: lambda: miner_http._state(miner_http.MinerHTTP(client), pool)['energy']}
        for view in views:
            if view['type'] not in readers or view['done']:
                continue
            try:
                quota = readers[view['type']]()
                view['free_quota'] = quota
                empty_reasons = {14: '普通免费翻卡次数已用完，余下次数需要实际广告流程',
                                 15: '当前免费挑战次数为 0，0/0 行不能单独确认历史奖励',
                                 16: '当前免费体力为 0，广告恢复体力流程尚未接通'}
                view.update(state='quota_exhausted' if quota == 0 else 'pending',
                            reason=empty_reasons[view['type']] if quota == 0
                            else f'当前可用免费额度为 {quota}，由专用 HTTP 游戏执行器处理')
            except Exception:
                view.update(state='unknown', verified=False, reason='游戏免费额度读取失败，保留待核对')
                errors.append(view['name'] + '额度读取失败')
    collect = {}
    try:
        data = blind_box._call(client, 'music.medalCard.MedalCardTaskSrv', 'GetCollectTaskList',
                               {'GroupKeyType': 1, 'GroupKey': pool})
        collect = card_collect.parse_status(data)
    except (blind_box.BlindBoxError, card_collect.CollectError):
        errors.append('歌词卡收集奖励读取失败')
    pending = [view for view in views if view['free'] and not view['done']]
    return {'ok': not errors, 'verified': (not errors and all(v['verified'] for v in views)
                                         and collect.get('verified') is True),
            'tasks': views, 'balance': balance, 'collect': collect,
            'free_total': sum(v['free'] for v in views),
            'free_done': sum(v['free'] and v['done'] for v in views),
            'free_remaining': len(pending),
            'free_unknown': sum(not v['completion_verified'] for v in pending),
            'all_free_done': (not pending and not errors and collect.get('verified') is True
                              and collect.get('unclaimed') == 0),
            'errors': errors}
