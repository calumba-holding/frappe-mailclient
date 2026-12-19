"""Preregistered decision for the second sign-in study. Absolute scores never break ties."""

from collections import Counter


def decide(blocks, rankings, arms, checks):
    ids = {code for block in blocks for code in block}
    if len(blocks) != 3 or len(ids) != 9 or ids != arms.keys() or ids != checks.keys() or len(rankings) != 3:
        raise ValueError("Expected three complete independent blocks")
    first = Counter()
    passes = {arm: [0] * 6 for arm in "ABC"}
    for block, ranking in zip(blocks, rankings, strict=True):
        if sorted(arms[code] for code in block) != list("ABC"):
            raise ValueError("Each block must include all three conditions")
        if not all(ranking) or sorted(code for tier in ranking for code in tier) != sorted(block):
            raise ValueError("Ranking does not match the assigned block")
        if len(ranking[0]) == 1:
            first[arms[ranking[0][0]]] += 1
        for code in block:
            for i, passed in enumerate(checks[code]):
                if type(passed) is not bool:
                    raise ValueError("Expected boolean probe outcomes")
                passes[arms[code]][i] += passed
            if len(checks[code]) != 6:
                raise ValueError("Expected six checks")
    best = [max(col) for col in zip(*passes.values(), strict=True)]
    winner = next((arm for arm in "ABC" if first[arm] == 3 and passes[arm] == best), None)
    return {
        "strict_firsts": {arm: first[arm] for arm in "ABC"},
        "passes": passes,
        "winner": winner or "inconclusive",
        "keep": winner or "A",
    }
