"""python3 replay.py rebuilds the anonymous artifacts, checks reads and replays scoring with stored judgments."""

import contextlib
import gzip
import hashlib
import io
import json
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

from files import HERE, PROTOCOL, git, serve, snapshot
from score import score


def check_operations(work, commit, calls):
    assert len(calls) <= 10
    assert [op["args"] for op in calls[-2:]] == [[path] for path in PROTOCOL["editable"]]
    assert all(op["operation"] == "edit" for op in calls[-2:])
    (work / "key.json").write_text(json.dumps({"run": {"commit": commit}}))
    (work / "run").mkdir()
    with contextlib.redirect_stdout(io.StringIO()):
        for op in calls[:-2]:
            assert op["operation"] in ("read", "grep", "list")
            serve(work, "run", op["operation"], *op["args"])
    actual = (work / "run/operations.jsonl").read_text().splitlines()
    assert list(map(json.loads, actual)) == calls[:-2]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def diagnostics(artifact):
    return json.loads(
        subprocess.check_output(
            ["node", HERE / "probes.mjs", artifact.as_uri(), "--post-hoc"],
            timeout=10,
        )
    )


def replay(work, rows):
    commits = {label: snapshot(work, label) for label in PROTOCOL["conditions"]}
    for row in rows:
        commit = commits[row["condition"]]
        assert git("rev-parse", commit + "^{tree}").decode().strip() == row["tree"]
        root = work / row["id"]
        root.mkdir()
        check_operations(root, commit, row["operations"])
        diff = root / (row["id"] + ".diff")
        diff.write_text(row["diff"])
        assert score(root, diff) == row["automated"], row["id"]
        assert digest(diff.with_suffix(".mjs")) == row["compiled_sha256"]
        assert diagnostics(diff.with_suffix(".mjs")) == row["post_hoc"]
        assert digest(diff.with_suffix(".judge")) == row["judge_input_sha256"]


def summarize(data):
    runs = []
    opened = set()
    for row in data["runs"]:
        returned = {name for op in row["operations"] for name in op["returned"]}
        opened.update(name for name in returned if name.endswith(".md"))
        points = row["automated"]["points"] + row["judge"]["points"]
        assert len(points) == 10 and set(points) <= {0, 1}
        runs.append([row["id"], row["condition"], len(returned), sum(points[:8]), *points[8:], sum(points)])
    medians = {}
    winner = "C"
    for label in "CBA":
        totals = [run[-1] for run in runs if run[1] == label]
        assert len(totals) == PROTOCOL["replicates_per_condition"]
        medians[label] = statistics.median(totals)
        if medians[label] >= medians[winner] + 2:
            winner = label
    return {
        "replay": "python3 proof/audit/ablation/replay.py",
        "model": data["model"],
        "judge": data["judge"],
        "pilot": data["pilot"],
        "audit": data["audit"],
        "limits": [
            "One frontend recovery task, three attempts per condition, ten file calls each, one judge.",
            "Only injected roots differed in observed prose exposure. No UI, release or desktop task tested.",
            "Logs cover the snapshot interface. Model attention and activity outside it are unobserved.",
            "Replay uses the stored judge scores and rebuilds the exact judge packets.",
        ],
        "evidence": "runs.json.gz contains prompt, per-run operations, patches, hashes, probe vectors and judge reasons.",
        "automated_pass_counts_in_protocol_order": [
            sum(row["automated"]["points"][i] for row in data["runs"]) for i in range(8)
        ],
        "suite_pass_counts": {
            name: sum(row["automated"][name] for row in data["runs"])
            for name in ("build", "original", "candidate")
        },
        "injected_root_bytes": data["root_bytes"],
        "markdown_returned_by_tools": sorted(opened),
        "columns": [
            "blind_id",
            "condition",
            "distinct_files_returned",
            "automated",
            "coverage",
            "scope",
            "total",
        ],
        "samples_in_order": runs,
        "post_hoc_unscored": {
            name: sum(row["post_hoc"][name] for row in data["runs"])
            for name in ("missing_payload_stopped", "invalid_deadline_sealed")
        },
        "original_failure": "Eight patches rejected the old unsealed save fixture lacking payload_sha256. The live server supplies it.",
        "medians": medians,
        "prune": PROTOCOL["prune"],
        "keep": winner,
    }


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Replay requires Python assertions enabled")
    data = json.loads(gzip.decompress((HERE / "runs.json.gz").read_bytes()))
    assert summarize(data) == json.loads((HERE / "scorecard.json").read_text())
    with tempfile.TemporaryDirectory() as tmp:
        replay(Path(tmp), data["runs"])
    print("All file exposures, compiled artifacts, judge packets and automatic scores reproduced.")
