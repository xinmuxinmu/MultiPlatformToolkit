"""Offline, pinned production maps and legal board replay; no account requests."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import random
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import match_card_rules as rules

FIXTURES = Path(__file__).with_name("fixtures") / "qq_match_card"


def level_info(level, count=15):
    return {"LevelNo": level, "DurationSeconds": 300, "CardList": [
        {"CardID": str(i), "ThumbnailImgLink": "https://public.test/card.jpg"}
        for i in range(count)]}


def production_map(level):
    return rules.parse_map_asset((FIXTURES / f"level_{level}.json").read_bytes(), level)


class DeckTests(unittest.TestCase):
    def test_beginner_fisher_yates_and_short_card_list(self):
        deck = rules.build_face_deck(level_info(1)["CardList"], 12, 1, lambda: 0)
        self.assertEqual(deck, ["0", "0", "1", "1", "1", "2",
                                "2", "2", "3", "3", "3", "0"])
        deck = rules.build_face_deck(level_info(1, 2)["CardList"], 12, 1, lambda: 0)
        self.assertEqual(Counter(deck), {"0": 6, "1": 6})

    def test_advanced_segment_triplet_quotas_and_constrained_shuffle(self):
        deck = rules.build_face_deck(level_info(2)["CardList"], 315, 2, random.Random(7).random)
        self.assertEqual(len(deck), 315)
        previous, start = "", 0
        for until, pool, lo, hi in ((33, 4, 0, 11), (96, 8, 11, 32),
                                    (174, 12, 32, 58), (315, 15, 58, 105)):
            segment = deck[start:until]
            self.assertEqual(Counter(segment), Counter(
                str(i % pool) for i in range(lo, hi) for _ in range(3)))
            remaining = Counter(segment)
            for face in segment:
                if face == previous:
                    self.assertFalse(any(v > 0 and k != previous for k, v in remaining.items()))
                remaining[face] -= 1
                previous = face
            start = until

    def test_reject_bad_rng_missing_images_and_bad_counts(self):
        for value in (-0.01, 1, float("nan"), True):
            with self.subTest(value=value), self.assertRaises(rules.MatchRulesError):
                rules.build_face_deck(level_info(1)["CardList"], 12, 1, lambda: value)
        with self.assertRaises(rules.MatchRulesError):
            rules.build_face_deck([{"CardID": 1}], 12, 1)
        with self.assertRaises(rules.MatchRulesError):
            rules.build_face_deck(level_info(1)["CardList"], 11, 1)


class BoardTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node is needed only for original public JS parity")
    def test_original_official_javascript_generation_parity(self):
        # Run the pinned original numerical module with synthetic, non-account data.
        program = r"""
const fs=require('fs'),vm=require('vm');
const input=JSON.parse(fs.readFileSync(0,'utf8'));
const source=fs.readFileSync(process.argv[1],'utf8').trim().replace(/,$/,'');
const math=Object.create(Math),context={cc:{_RF:{push(){},pop(){}}},Math:math};
const table=vm.runInNewContext('({'+source+'})',context);
const exports={}; table.OfficialMapAdapter[0](()=>{throw Error('unexpected dependency')},{},exports);
const output=input.map(item=>{let index=0; math.random=()=>item.random[index++];
const value=exports.normalizeOfficialMap(item.map,'fixture',item.level);
return {calls:index,cards:value.cardNodes.map(c=>[c.id,c.faceId,c.x*10,c.y*10,c.layer])};});
process.stdout.write(JSON.stringify(output));
"""
        cases, expected = [], []
        for level, face_count in ((1, 15), (2, 15), (1, 2), (2, 3), (2, 20), (2, 1)):
            source = random.Random(10 + level + face_count)
            values = [source.random() for _ in range(500)]
            iterator = iter(values)
            info, raw_map = level_info(level, face_count), production_map(level)
            board = rules.build_board(raw_map, info, rng=iterator.__next__)
            expected.append([[c.id, c.face, c.x, c.y, c.layer] for c in board])
            cases.append({"map": raw_map, "level": info, "random": values})
        fixture = FIXTURES / "official_map_adapter.js"
        self.assertEqual(hashlib.sha256(fixture.read_bytes()).hexdigest(),
                         "262b2db17468a4aa1d38408f02cb3872fc3ec00ef764d3a090df66ee22d48eb5")
        result = subprocess.run([shutil.which("node"), "-e", program, str(fixture)],
                                input=json.dumps(cases), text=True, encoding="utf-8",
                                capture_output=True, timeout=10, check=True)
        actual = json.loads(result.stdout)
        for index, item in enumerate(actual):
            self.assertEqual(item["cards"], expected[index])
            self.assertEqual(item["calls"], 11 if cases[index]["level"]["LevelNo"] == 1 else 315)

    def test_pinned_production_maps_and_geometry(self):
        for level, expected_count, expected_layers in ((1, 12, 2), (2, 315, 19)):
            raw = (FIXTURES / f"level_{level}.json").read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), rules.MAP_ASSETS[level][1])
            board = rules.build_board(production_map(level), level_info(level), rng=random.Random(5).random)
            self.assertEqual(len(board), expected_count)
            self.assertEqual(len({card.layer for card in board}), expected_layers)
            self.assertEqual(board[0].width, 69 * (1.8 if level == 1 else 1))
            self.assertEqual(board[0].height, 114 * (1.8 if level == 1 else 1))
            if level == 2:
                self.assertEqual([card.layer for card in board], sorted(
                    (card.layer for card in board), reverse=True))
        with self.assertRaises(rules.MatchRulesError):
            rules.parse_map_asset(raw + b" ", 2)

    def test_same_layer_later_index_and_edge_intersection_block(self):
        c = rules.Card
        board = (c("a", "a", 0, 0, 1, 10, 10), c("b", "b", 10, 0, 1, 10, 10),
                 c("c", "c", 0, 9, 2, 10, 10), c("d", "d", 30, 30, 0, 10, 10))
        self.assertEqual(rules.blocking_masks(board), (6, 4, 0, 0))
        with self.assertRaises(rules.MatchRulesError):
            rules.replay(board, [0])

    def test_legal_seven_slot_completion_and_overflow(self):
        c = rules.Card
        faces = ["a", "b", "c", "d", "e", "f", "a", "a"]
        board = tuple(c(str(i), face, i * 20, 0, 1, 10, 10) for i, face in enumerate(faces))
        # The seventh arrival completes a triple only with a pre-existing pair.
        with self.assertRaises(rules.MatchRulesError):
            rules.replay(board, range(7))
        faces = ["a", "a", "b", "c", "d", "e", "a"]
        board = tuple(c(str(i), face, i * 20, 0, 1, 10, 10) for i, face in enumerate(faces))
        result = rules.replay(board, range(7))
        self.assertEqual(result["eliminated"], 3)
        self.assertEqual(result["peak_slots"], 7)
        self.assertFalse(result["cleared"])
        with self.assertRaises(rules.MatchRulesError):
            rules.replay(board, [0, 0])

    def test_solver_plans_one_board_and_replay_proves_completion(self):
        board = rules.build_board(production_map(1), level_info(1), rng=random.Random(0).random)
        before = tuple(board)
        plan = rules.solve(board, max_nodes=20_000, max_seconds=2)
        self.assertIsNotNone(plan)
        self.assertEqual(board, before)
        self.assertEqual(rules.replay(board, plan), {"cleared": True, "selected": 12,
            "eliminated": 12, "remaining": 0, "peak_slots": 4})

    def test_solver_budget_does_not_claim_success(self):
        board = rules.build_board(production_map(1), level_info(1), rng=random.Random(4).random)
        self.assertIsNone(rules.solve(board, max_nodes=1))

    def test_315_card_production_map_solution_replays_legally(self):
        board = rules.build_board(production_map(2), level_info(2), rng=random.Random(0).random)
        plan = rules.solve(board, max_nodes=25_000, max_seconds=2)
        self.assertIsNotNone(plan)
        facts = rules.replay(board, plan)
        self.assertEqual((facts["cleared"], facts["selected"], facts["eliminated"], facts["remaining"]),
                         (True, 315, 315, 0))
        self.assertLessEqual(facts["peak_slots"], 7)


if __name__ == "__main__":
    unittest.main()
