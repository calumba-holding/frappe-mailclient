"""Run report.py blind DIR before judging, report.py record DIR afterward, or report.py replay."""

import hashlib
import json
import shutil
import statistics
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from trial import HERE, SPEC, TARGET, build, get, git, snapshots

SCREENS = ("desktop", "phone", "verify")
EVIDENCE = HERE / "evidence.zip"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def validate(row, commit):
    assert git("rev-parse", commit + "^{tree}").decode().strip() == row["tree"]
    ops = row["log"]
    assert {op["op"] for op in ops[:3]} == {"guide", "source", "theme"}
    assert 1 <= sum(op["op"] == "render" for op in ops) <= 2
    latest = sha(get(commit, TARGET).encode())
    for op in ops:
        if op["op"] in ("write", "edit"):
            latest = op["output"]
        elif op["op"] == "guide":
            if row["arm"] == "C":
                assert op == {"op": "guide", "absent": "DESIGN.md"}
            else:
                assert op["DESIGN.md"] == sha(get(commit, "DESIGN.md").encode())
        elif op["op"] == "source":
            assert op[TARGET] == latest
        elif op["op"] == "theme":
            for name in ("frontend/src/index.css", "frontend/tailwind.config.js"):
                assert op[name] == sha(get(commit, name).encode())
        else:
            assert op["op"] == "render"
    assert latest == sha(row["source"].encode())


def read_run(run):
    arm, commit, code = json.loads((run / "session").read_text())
    row = {
        "id": code,
        "arm": arm,
        "tree": git("rev-parse", commit + "^{tree}").decode().strip(),
        "log": list(map(json.loads, (run / "log").read_text().splitlines())),
        "source": (run / "Login.vue").read_text(),
        "metrics": json.loads((run / "metrics.json").read_text()),
    }
    validate(row, commit)
    assert row["source"] == (run / "app/src/Login.vue").read_text()
    assert [item["op"] for item in row["log"] if item["op"] in {"write", "edit", "render"}][-1] == "render"
    return row


def blind(tmp):
    # Copy only browser output to a flat directory. Random identifiers predate all participants.
    dest = tmp / "blind"
    dest.mkdir(exist_ok=True)
    for path in tmp.glob("*/session"):
        run = path.parent
        code = read_run(run)["id"]
        for state in SCREENS:
            shutil.copyfile(run / f"{state}.png", dest / f"{code}-{state}.png")
    assert len(list(dest.iterdir())) == 27


def summary(rows, judge):
    runs = []
    for row in rows:
        scores = judge["scores"][row["id"]]["points"]
        assert len(scores) == 3 and set(scores) <= {0, 1, 2}
        probes = list(row["metrics"]["point"].values())
        assert len(probes) == 4
        runs.append([row["id"], row["arm"], *map(int, probes), *scores, sum(probes + scores)])
    medians = {}
    keep = "C"
    for arm in "CBA":
        totals = [run[-1] for run in runs if run[1] == arm]
        assert len(totals) == 3
        medians[arm] = statistics.median(totals)
        if medians[arm] >= medians[keep] + 2:
            keep = arm
    return {
        "replay": "python3 proof/audit/design/report.py replay",
        "scope": "Sign-in screen only. The 390px and 320px widths stress the layout below the native 960px minimum. Authentication is simulated.",
        "reads": {
            arm: sum(any(op.get("DESIGN.md") for op in row["log"]) for row in rows if row["arm"] == arm)
            for arm in "ABC"
        },
        "rule": SPEC["decision"],
        "model": "gpt-6.3-astra",
        "judge": judge["model"],
        "chromium": rows[0]["metrics"]["chromium"],
        "columns": [
            "id",
            "arm",
            "credentials",
            "verification",
            "layout",
            "touch",
            "hierarchy",
            "craft",
            "adaptation",
            "total",
        ],
        "runs": runs,
        "medians": medians,
        "keep": keep,
    }


def record(tmp):
    judge = json.loads((tmp / "judge.json").read_text())
    rows = sorted([read_run(path.parent) for path in tmp.glob("*/session")], key=lambda r: r["id"])
    assert set(judge["scores"]) == {row["id"] for row in rows}
    with ZipFile(EVIDENCE, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(
            "assignment.txt",
            SPEC["assignment"]
            + """
Use ONLY your isolated virtual workspace via exec_command: python3 {tool} {token} OP. First run guide and follow any applicable guidance, then source and theme (each a separate OP). OP write takes a heredoc starting with <template> replacing everything after script, or edit takes a JSON array of unique literal [old,new] replacements via stdin. Run render and use view_image to inspect the returned Chromium PNGs. You may revise and render once more. No other tools or commands. Commits/checks handled externally. Return a short summary and flag any project-specific guidance received before this message.""",
        )
        archive.writestr("judge.json", json.dumps(judge, indent=2))
        archive.writestr("runs.json", json.dumps(rows, indent=2))
        for file in sorted((tmp / "blind").glob("*.png")):
            archive.write(file, file.name)
    (HERE / "scorecard.json").write_text(json.dumps(summary(rows, judge), indent=2) + "\n")


def replay():
    with tempfile.TemporaryDirectory() as work, ZipFile(EVIDENCE) as archive:
        tmp = Path(work)
        commits = snapshots(tmp)
        rows = json.loads(archive.read("runs.json"))
        for row in rows:
            commit = commits[row["arm"]]
            validate(row, commit)
            run = tmp / row["id"]
            run.mkdir()
            build(run, commit, row["source"])
            assert json.loads((run / "metrics.json").read_text()) == row["metrics"]
            for state in SCREENS:
                expected = archive.read(f"{run.name}-{state}.png")
                assert (run / f"{state}.png").read_bytes() == expected, (run.name, state)
        result = summary(rows, json.loads(archive.read("judge.json")))
        assert json.loads((HERE / "scorecard.json").read_text()) == result
        print(result)


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Enable assertions for the audit")
    if sys.argv[1:] == ["replay"]:
        replay()
    else:
        {"blind": blind, "record": record}[sys.argv[1]](Path(sys.argv[2]))
