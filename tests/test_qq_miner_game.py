"""Safety and credit checks for one real-page free game, with no external I/O."""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from modules.qq_tasks import core, miner_game as miner


URL = ("https://game.y.qq.com/tmegames/web_pages/qm_star_miner/index.html"
       "?CardPoolID=123-1&_button=1&_hidehd=1&_miniplayer=1&biz=lyric")
GEOMETRY = {"pivot": {"x": 100, "y": 40},
            "claw": {"x": 95, "y": 60, "width": 10, "height": 10},
            "targets": [{"x": 80, "y": 130, "width": 40, "height": 40}]}


class Element:
    def __init__(self, page, name, *, selector=False):
        self.page, self.name, self.selector = page, name, selector
        self.first = self

    def count(self):
        return int(self.is_visible())

    def is_visible(self):
        p = self.page
        if self.selector:
            return {".home-energy-hint": p.phase in ("boot", "home", "home_after"),
                    ".result-title-text": p.phase in ("pass", "failure", "settlement"),
                    ".result-score-card": p.phase in ("pass", "failure", "settlement"),
                    ".simple-dialog-overlay": p.phase == "dialog"}.get(self.name, False)
        return self.name in self.page.buttons()

    def is_enabled(self):
        return self.is_visible() and self.page.phase != "boot"

    def inner_text(self):
        p = self.page
        if self.name == ".home-energy-hint":
            if p.phase == "boot":
                return "每1局消耗1个体力值\n游戏规则"
            energy = p.energy - (p.phase == "home_after")
            return f"体力值剩余{energy}，每1局消耗1个体力值\n游戏规则"
        if self.name == ".result-title-text":
            return {"pass": "闯关成功", "failure": "闯关失败",
                    "settlement": f"恭喜！抽卡机会+{p.earned}"}[p.phase]
        return f"关卡{p.phase} 本局成绩100 目标分数100"

    def click(self, **kwargs):
        p = self.page
        p.actions.append(self.name)
        if self.name == "开始游戏":
            p.phase = "playing"
        elif self.name == "下一关":
            p.phase = "failure"
        elif self.name == "结束比赛":
            p.finish_at = p.clock + p.settlement_delay
            if not p.settlement_delay:
                p.phase = "settlement"
        elif self.name == "回到首页":
            p.phase = "home_after"
        else:
            raise AssertionError("Unexpected input " + self.name)


class Page:
    def __init__(self, *, energy=1, phase="home", earned=10, settlement_delay=0):
        self.url = URL
        self.energy, self.earned, self.phase = energy, earned, phase
        self.clock = 10.0
        self.actions = []
        self.finish_at = None
        self.settlement_delay = settlement_delay
        self.mouse = SimpleNamespace(click=self.shoot)

    def locator(self, selector):
        return Element(self, selector, selector=True)

    def get_by_role(self, role, *, name, exact):
        assert role == "button" and exact
        return Element(self, name)

    def buttons(self):
        return {"boot": {"开始游戏", "游戏规则"},
                "home": {"游戏规则", "开始游戏" if self.energy else "看广告+5体力"},
                "home_after": {"游戏规则", "看广告+5体力"},
                "playing": set(), "pass": {"下一关"},
                "failure": {"结束比赛", "看广告复活"},
                "settlement": {"回到首页", "分享成绩"}, "dialog": set()}[self.phase]

    def shoot(self, x, y):
        assert (x, y) == (100, 150)
        self.actions.append("抓取")
        self.phase = "pass"

    def evaluate(self, source):
        assert source == miner._GEOMETRY
        return GEOMETRY if self.phase == "playing" else None

    def wait_for_timeout(self, millis):
        self.clock += millis / 1000
        if self.phase == "boot":
            self.phase = "home"
        if self.finish_at is not None and self.clock >= self.finish_at:
            self.phase = "settlement"
            self.finish_at = None


class MinerTests(unittest.TestCase):
    def setUp(self):
        patch('modules.qq_tasks.card_collect.claim_available', return_value={
            'ok': True, 'claimed': [], 'pending': 0, 'msg': 'no collect rewards'}).start()
        self.addCleanup(patch.stopall)

    def test_only_production_lyric_entry_and_positive_pool(self):
        self.assertEqual(miner.parse_miner_target(URL), "123-1")
        for invalid in (URL.replace("https:", "http:"), URL.replace("game.y.qq.com", "evil.test"),
                        URL + "&debug=1", URL + "&CardPoolID=123-1", URL + "#preview",
                        URL.replace("123-1", "0-1"), URL.replace("biz=lyric", "biz=medal"),
                        URL.replace("_button=1", "_button=0"), URL + "&token=private"):
            with self.subTest(url=invalid), self.assertRaises(miner.MinerGameError):
                miner.parse_miner_target(invalid)

    def test_current_account_is_required_without_importing_any_cookie(self):
        client = SimpleNamespace(uin="123", cookie="uin=123; qqmusic_key=offline")
        cookies = [{"name": "uin", "value": "o123"},
                   {"name": "qqmusic_key", "value": "offline"}]
        self.assertTrue(miner._same_account(client, cookies))
        self.assertFalse(miner._same_account(SimpleNamespace(uin="456"), cookies))
        self.assertFalse(miner._same_account(client, cookies[:1]))
        self.assertFalse(miner._same_account(SimpleNamespace(uin="123", cookie="qqmusic_key=stale"), cookies))

    def test_loading_start_placeholder_is_never_clicked_without_energy(self):
        page, marker = Page(energy=0, phase="boot"), Mock()
        with patch.object(miner.time, "monotonic", side_effect=lambda: page.clock):
            result = miner._play_page(page, "123-1", marker)
        self.assertEqual(result["state"], "no_energy")
        self.assertEqual(page.actions, [])
        marker.assert_not_called()

    def test_geometry_uses_only_forward_intersecting_cards(self):
        self.assertEqual(miner._aim(GEOMETRY), (100, 150))
        self.assertIsNone(miner._aim({**GEOMETRY, "targets": [
            {"x": 150, "y": 130, "width": 10, "height": 10},
            {"x": 95, "y": 0, "width": 10, "height": 10}]}))
        self.assertIsNone(miner._aim(None))

    def test_free_page_flow_advances_stages_finishes_without_ad_and_reads_energy(self):
        page, marker = Page(settlement_delay=0.7), Mock()
        with patch.object(miner.time, "monotonic", side_effect=lambda: page.clock):
            result = miner._play_page(page, "123-1", marker)
        marker.assert_called_once()
        self.assertEqual(page.actions, ["开始游戏", "抓取", "下一关", "结束比赛", "回到首页"])
        self.assertEqual((result["energy_before"], result["energy_after"], result["earned"]), (1, 0, 10))
        self.assertFalse(result["verified"])

    def test_marker_is_created_before_click_and_balance_is_read_after_close(self):
        client = SimpleNamespace(uin="123")
        for balance_after, verified in ((110, True), (109, False)):
            with self.subTest(balance_after=balance_after), tempfile.TemporaryDirectory() as folder:
                page, order = Page(), []

                @contextmanager
                def official(*args):
                    try:
                        yield page
                    finally:
                        order.append("closed")

                def balance(*args):
                    order.append("balance")
                    if len(order) == 1:
                        return 100
                    self.assertEqual(order[-2], "closed")
                    return balance_after

                with patch.object(miner, "_balance", side_effect=balance), \
                     patch.object(miner, "_task", return_value={"Btn": {"Scheme": URL}}), \
                     patch.object(miner, "_official_page", side_effect=official), \
                     patch.object(miner.time, "monotonic", side_effect=lambda: page.clock):
                    result = miner.play_free_miner_game(client, "123-1", journal_dir=folder)
                    self.assertEqual(result["verified"], verified)
                    self.assertEqual(len(list(Path(folder).glob("*.json"))), 1)
                    result2 = miner.play_free_miner_game(client, "123-1", journal_dir=folder)
                    self.assertEqual(result2["state"], "already_attempted")
                    self.assertEqual(result2["pending"], int(not verified))
                    self.assertEqual(order, ["balance", "closed", "balance"])

    def test_uncertain_start_is_not_replayed_and_still_reads_balance(self):
        with tempfile.TemporaryDirectory() as folder:
            client = SimpleNamespace(uin="123")

            @contextmanager
            def official(*args):
                yield Mock()

            def interrupted(page, pool, mark):
                mark()
                raise RuntimeError("private session URL must not escape")

            with patch.object(miner, "_balance", return_value=100) as reads, \
                 patch.object(miner, "_task", return_value={"Btn": {"Scheme": URL}}), \
                 patch.object(miner, "_official_page", side_effect=official), \
                 patch.object(miner, "_play_page", side_effect=interrupted) as play:
                with self.assertRaises(miner.MinerGameError) as raised:
                    miner.play_free_miner_game(client, "123-1", journal_dir=folder)
                self.assertTrue(raised.exception.changed)
                self.assertNotIn("private", str(raised.exception))
                self.assertEqual(raised.exception.readback["balance_after"], 100)
                self.assertEqual(reads.call_count, 2)
                retry = miner.play_free_miner_game(client, "123-1", journal_dir=folder)
                self.assertEqual(retry["pending"], 1)
                self.assertEqual(play.call_count, 1)

    def test_core_requires_free_mode_and_http_miner_selection(self):
        for free, selected in ((False, False), (False, True), (True, False), (True, True)):
            client = Mock()
            client.card_pool_signin.return_value = {"already": True}
            client.complete_card_pool_visits.return_value = {"ok": True, "done": 0}
            client.flip_card_challenge.return_value = {"ok": True, "played": 0}
            client.match_card_challenge.return_value = {"ok": True, "played": 0}
            client.miner_challenge.return_value = {"ok": True, "played": 0, "msg": "no energy"}
            with patch.object(core, "MusicClient", return_value=client), patch.object(core.time, "sleep"):
                result = core.Task()._run_card_pools("offline", ["123-1"],
                                                    play_free_games=free, play_miner=selected)
            self.assertEqual(client.miner_challenge.call_count, int(free and selected))
            self.assertEqual(result["fail"], 0)

    def test_core_preserves_uncertainty_and_requires_independent_credit(self):
        for response, done, failed, pending in (
                ({"ok": True, "played": 1, "settled": True, "verified": True}, 1, 0, 0),
                ({"ok": False, "played": 1, "settled": True, "verified": False}, 0, 1, 1),
                (core.QQError("uncertain"), 0, 1, 1)):
            client = Mock()
            client.card_pool_signin.return_value = {"already": True}
            client.complete_card_pool_visits.return_value = {"ok": True, "done": 0}
            client.flip_card_challenge.return_value = {"ok": True, "played": 0}
            client.match_card_challenge.return_value = {"ok": True, "played": 0}
            if isinstance(response, Exception):
                response.changed, response.readback = True, {"balance_after": 100}
                client.miner_challenge.side_effect = response
            else:
                client.miner_challenge.return_value = response
            with patch.object(core, "MusicClient", return_value=client), patch.object(core.time, "sleep"):
                result = core.Task()._run_card_pools("offline", ["123-1"],
                                                    play_free_games=True, play_miner=True)
            self.assertEqual((result["done"], result["fail"], result["pending"]), (done, failed, pending))

    def test_core_keeps_confirmed_game_credit_when_a_later_game_is_uncertain(self):
        client = Mock()
        client.card_pool_signin.return_value = {"already": True}
        client.complete_card_pool_visits.return_value = {"ok": True, "done": 0}
        client.flip_card_challenge.return_value = {"ok": True, "played": 0}
        client.match_card_challenge.return_value = {"ok": True, "played": 0}
        error = core.QQError("later settlement unknown")
        error.changed, error.readback = True, {"games_confirmed": 1, "earned_confirmed": 3}
        client.miner_challenge.side_effect = error
        with patch.object(core, "MusicClient", return_value=client), patch.object(core.time, "sleep"):
            result = core.Task()._run_card_pools("offline", ["123-1"], play_free_games=True, play_miner=True)
        self.assertEqual((result["done"], result["fail"], result["pending"]), (1, 1, 1))
        self.assertEqual(result["pools"][0]["miner"]["played"], 1)


if __name__ == "__main__":
    unittest.main()
