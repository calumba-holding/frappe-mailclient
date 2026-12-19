import json
import unittest
from itertools import product

from proof.audit.design.decision import decide
from proof.audit.design.report import COMPARISON, summary


class DecisionTest(unittest.TestCase):
    def setUp(self):
        self.blocks = [[arm + str(i) for arm in "ABC"] for i in range(3)]
        self.arms = {code: code[0] for block in self.blocks for code in block}
        self.perfect = {code: [True] * 6 for code in self.arms}

    def test_all_perfect_all_first_place_patterns(self):
        for pattern in product("ABC=", repeat=3):
            rankings = []
            for block, first in zip(self.blocks, pattern, strict=True):
                if first == "=":
                    rankings.append([block])
                else:
                    leader = next(code for code in block if self.arms[code] == first)
                    rankings.append([[leader], [code for code in block if code != leader]])
            result = decide(self.blocks, rankings, self.arms, self.perfect)
            winner = pattern[0] if len(set(pattern)) == 1 and pattern[0] != "=" else None
            self.assertEqual(result["winner"], winner or "inconclusive")
            self.assertEqual(result["keep"], winner or "A")

    def test_one_regression_blocks_removal(self):
        self.perfect["C0"][5] = False
        rankings = [[[c], [a, b]] for a, b, c in self.blocks]
        self.assertEqual(decide(self.blocks, rankings, self.arms, self.perfect)["keep"], "A")

    def test_ten_out_of_ten_does_not_force_a_decision(self):
        blocks = json.loads((COMPARISON / "blocks.json").read_text())
        rows = [
            {
                "id": code,
                "arm": arm,
                "metrics": {"point": dict.fromkeys(range(4), True), "chromium": "test"},
                "clipped": [],
                "log": [],
            }
            for block in blocks
            for arm, code in zip("ABC", block, strict=True)
        ]
        traces = {row["id"]: {"guide_response_bytes": 0} for row in rows}
        scores = {code: {"points": [2, 2, 2]} for code in traces}
        for winner in ("A", "B", "C", "inconclusive"):
            rankings = []
            for block in blocks:
                if winner == "inconclusive":
                    rankings.append([block])
                else:
                    first = block["ABC".index(winner)]
                    rankings.append([[first], [code for code in block if code != first]])
            judge = {"model": "test", "rankings": rankings, "scores": scores}
            result = summary(rows, judge, traces, comparison=True)
            self.assertEqual(result["medians"], dict.fromkeys("ABC", 10))
            self.assertEqual(result["winner"], winner)

    def test_repeated_id_is_invalid(self):
        with self.assertRaises(ValueError):
            decide(self.blocks, [[["A0"] * 3]] * 3, self.arms, self.perfect)
