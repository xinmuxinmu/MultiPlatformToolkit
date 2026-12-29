"""农场满地时的普通种收与保护条件，全部使用模拟数据。"""
from copy import deepcopy
import unittest

from test_qq_farm_actions import FakeFarm, free_flower_item
from modules.qq_tasks.farm_actions import FarmError, run_free_farm


class OccupiedFarm(FakeFarm):
    def __init__(self):
        super().__init__()
        self.seeds = []
        self.shop["seeds"] = [free_flower_item()]
        self.crop = dict(self.config["plants"]["plants"][0], pId=46, name="薰衣草", type=2,
                         baseT="180", reBaseT="0", scene=0, isVisible=1)
        self.config["plants"]["plants"].append(self.crop)
        self.land.update(pId=46, begT="500", endT="680", rd=75, pT=0, score="0", hCnt=0,
                         gift=False, adGift=False, isPlantRank=False, adLv=0, kbLv=0,
                         aH=0, sfSt=0, plantRankShow=0, essences=[], ctsId=[],
                         showMaxCtsIds=[], propIds=[])
        self.stock, self.room, self.gain = 2, 21, 1
        self.extra_lands = []
        self.recheck = None
        self.reads = 0

    def request(self, path, data):
        method = path.split("/")[-1]
        if method == "WarehouseList":
            self.calls.append((method, deepcopy(data)))
            return {"curBagCap": 32 - self.room, "cap": {"bagCap": 32},
                    "items": [{"id": 46, "num": str(self.stock)}]}
        if method == "Lands":
            self.reads += 1
            if self.reads == 2 and self.recheck:
                self.recheck()
            rows = super().request(path, data)
            rows["lds"].extend(deepcopy(self.extra_lands))
            return rows
        result = super().request(path, data)
        if method == "Harvest" and data["pId"] == 46:
            self.stock += self.gain
            self.room -= 1
        return result

    def execute(self, **options):
        def sleep(seconds):
            self.now += seconds
        options.setdefault("allow_harvest", True)
        return run_free_farm(self, 42, 3, clock=lambda: self.now, sleep=sleep, **options)


class PlotTests(unittest.TestCase):
    def test_full_farm_claim_one_seed_then_free_one_plot_and_grow(self):
        farm = OccupiedFarm()
        farm.extra_lands = [dict(farm.land, seq=i) for i in range(8, 16)]
        result = farm.execute()
        self.assertEqual([result[k] for k in ("claimed", "cleared", "planted", "harvested")], [1]*4)
        self.assertEqual([(m, p.get("pId")) for m, p in farm.writes()],
                         [("FreeBuy", None), ("Harvest", 46), ("Plant", 212), ("Harvest", 212)])
        self.assertEqual(farm.stock, 3)
        self.assertIn("果实已入库", result["msg"])
        self.assertNotIn("done", result)
        self.assertGreaterEqual(farm.now, 1060)
        self.assertFalse(farm.execute()["changed"])
        self.assertEqual(len(farm.writes()), 4)

    def test_opt_out_or_no_safe_plot_preserves_seed(self):
        for value in (False, None, 1, "true"):
            farm = OccupiedFarm()
            result = farm.execute(allow_harvest=value)
            self.assertEqual([m for m, _ in farm.writes()], ["FreeBuy"])
            self.assertEqual(result["cleared"], 0)
            self.assertIn("已保留", result["stop_reason"])

    def test_no_crop_harvest_if_seed_missing_or_recheck_only(self):
        for mode in ("empty", "ad", "followup"):
            farm = OccupiedFarm()
            if mode == "empty":
                farm.shop["seeds"] = []
            if mode == "ad":
                farm.shop["seeds"][0]["buyType"] = 2
            if mode == "followup":
                farm.seeds = deepcopy(FakeFarm().seeds)
            result = farm.execute(existing_only=mode == "followup")
            self.assertFalse(result["changed"])
            self.assertEqual(farm.writes(), [])

    def test_protected_crops_never_touched(self):
        for field, value in (("cts", [1]), ("essences", [3]), ("score", "1"), ("adLv", 1),
                             ("gift", True), ("isPlantRank", True), ("propIds", [1]), ("rd", None),
                             ("endT", "1200"), ("hCnt", 1), ("packId", 2), ("aH", None), ("pT", 1)):
            with self.subTest(land=field):
                farm = OccupiedFarm()
                farm.land[field] = value
                self.assertEqual(farm.execute()["cleared"], 0)
                self.assertFalse(any(m == "Harvest" for m, _ in farm.writes()))
        for field, value in (("type", 3), ("scene", 1), ("hCnt", 3), ("adPack", [1]),
                             ("lvCoinPrice", 1), ("reBaseT", "1"), ("isVisible", False)):
            with self.subTest(crop=field):
                farm = OccupiedFarm()
                farm.crop[field] = value
                self.assertEqual(farm.execute()["cleared"], 0)
                self.assertEqual([m for m, _ in farm.writes()], ["FreeBuy"])

    def test_warehouse_full_or_changed_plot_no_harvest(self):
        for mode in ("capacity", "changed", "duplicate", "effect"):
            farm = OccupiedFarm()
            if mode == "capacity":
                farm.room = 1
            elif mode == "changed":
                farm.recheck = lambda: farm.land.update(rd=76)
            elif mode == "effect":
                farm.recheck = lambda: farm.land.update(cts=[1])
            else:
                farm.extra_lands = [deepcopy(farm.land)]
            self.assertIn("已保留", farm.execute()["stop_reason"])
            self.assertEqual([m for m, _ in farm.writes()], ["FreeBuy"])

    def test_newly_vacated_plot_does_not_require_another_harvest(self):
        farm = OccupiedFarm()
        farm.recheck = lambda: farm.land.update(pId=0)
        result = farm.execute()
        self.assertEqual((result["cleared"], result["harvested"]), (0, 1))
        self.assertEqual([m for m, _ in farm.writes()], ["FreeBuy", "Plant", "Harvest"])

    def test_uncertain_harvest_stops_without_second_write(self):
        for mode in ("inventory", "request", "land", "verify", "cancel"):
            farm = OccupiedFarm()
            if mode == "inventory":
                farm.gain = 0
            elif mode == "request":
                farm.fail_on = "Harvest"
            elif mode == "land":
                farm.confirm_harvest = False
            elif mode == "verify":
                farm.harvest_code = 4606
            with self.assertRaises(FarmError) as caught:
                farm.execute(can_continue=lambda: mode != "cancel")
            self.assertTrue(caught.exception.changed)
            self.assertEqual([m for m, _ in farm.writes()], ["FreeBuy"] if mode == "cancel"
                             else ["FreeBuy", "Harvest"])
