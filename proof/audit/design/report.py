"""Run report.py blind DIR before judging, report.py record DIR afterward, or report.py replay."""

import hashlib
import json
import shutil
import statistics
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from trial import BASE, HERE, REPO, SPEC, TARGET, build, get, git, snapshots

SCREENS = ("desktop", "phone", "verify")
EVIDENCE = HERE / "evidence.zip"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def validate(row, commit):
    assert git("rev-parse", commit + "^{tree}").decode().strip() == row["tree"]
    ops = row["log"]
    assert [op["op"] for op in ops[:3]] == ["guide", "source", "theme"]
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
    script = get(commit, TARGET).split("<template>", 1)[0]
    assert row["source"].startswith(script + "<template>") and "<script" not in row["source"][len(script) :]


def verify_transcripts(rows, traces, commits):
    assert set(traces) == {row["id"] for row in rows}
    for row in rows:
        trace = traces[row["id"]]
        assert trace["root_in_prompt"] and not trace["guide_in_prompt"]
        assert trace["confirmed_source_and_theme"]
        arm = row["arm"]
        size = 0 if arm == "C" else len(git("show", commits[arm] + ":DESIGN.md"))
        assert trace["guide_response_bytes"] == size
        assert trace["images_returned"] >= 3
        assert [x for x in trace["calls"] if x not in {"inspect", "clock"}] == [op["op"] for op in row["log"]]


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
    # Rebuild from source outside each participant's preview directory, as in replay().
    dest = tmp / "blind"
    dest.mkdir()
    with tempfile.TemporaryDirectory() as work:
        commits = snapshots(Path(work))
        for path in tmp.glob("*/session"):
            row = read_run(path.parent)
            run = Path(work) / row["id"]
            run.mkdir()
            build(run, commits[row["arm"]], row["source"])
            assert json.loads((run / "metrics.json").read_text()) == row["metrics"]
            for state in SCREENS:
                shutil.copyfile(run / f"{state}.png", dest / f"{run.name}-{state}.png")
    assert len(list(dest.iterdir())) == 27


def summary(rows, judge, traces):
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
        "exposure": "Common AGENTS.md in prompt. Mandatory guide request before editing. Transcript outputs checked against Git. No other repo guidance supplied.",
        "guide_bytes": {row["arm"]: traces[row["id"]]["guide_response_bytes"] for row in rows},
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
    traces = json.loads((tmp / "transcripts.json").read_text())
    verify_transcripts(rows, traces, snapshots(tmp))
    with ZipFile(EVIDENCE, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(
            "assignment.txt",
            SPEC["assignment"]
            + """
Use ONLY your isolated virtual workspace via exec_command: python3 {tool} {token} OP. First run guide and follow any applicable guidance, then source and theme (each a separate OP). OP write takes a heredoc starting with <template> replacing everything after script, or edit takes a JSON array of unique literal [old,new] replacements via stdin. Run render and use view_image to inspect the returned Chromium PNGs. You may revise and render once more. No other tools or commands. Commits/checks handled externally. Return a short summary and flag any project-specific guidance received before this message.""",
        )
        archive.writestr("judge.json", json.dumps(judge, indent=2))
        archive.writestr("transcripts.json", json.dumps(traces, indent=2))
        archive.writestr("runs.json", json.dumps(rows, indent=2))
        for file in sorted((tmp / "blind").glob("*.png")):
            archive.write(file, file.name)
    (HERE / "scorecard.json").write_text(json.dumps(summary(rows, judge, traces), indent=2) + "\n")


def clipped_widths(source):
    with tempfile.TemporaryDirectory() as work:
        run = Path(work)
        build(run, BASE, source, stress=True)
        return json.loads((run / "clipped.json").read_text())


def stress():
    # This failure was first reported during the experiment. Keep it independent of the scoring.
    with ZipFile(EVIDENCE) as archive:
        rows = json.loads(archive.read("runs.json"))
    failures = {"original": clipped_widths(get(BASE, TARGET))}
    for row in rows:
        failures[row["id"]] = clipped_widths(row["source"])
    print(json.dumps({"clipped_verification_url_at_widths": failures}, indent=2))


def replay():
    with tempfile.TemporaryDirectory() as work, ZipFile(EVIDENCE) as archive:
        tmp = Path(work)
        commits = snapshots(tmp)
        rows = json.loads(archive.read("runs.json"))
        traces = json.loads(archive.read("transcripts.json"))
        verify_transcripts(rows, traces, commits)
        for row in rows:
            commit = commits[row["arm"]]
            validate(row, commit)
            run = tmp / row["id"]
            run.mkdir()
            for state in SCREENS:
                (run / f"expected-{state}.png").write_bytes(archive.read(f"{run.name}-{state}.png"))
            build(run, commit, row["source"])
            assert json.loads((run / "metrics.json").read_text()) == row["metrics"]
            for state in SCREENS:
                assert (run / f"{state}.png").is_file(), (run.name, state)
        result = summary(rows, json.loads(archive.read("judge.json")), traces)
        assert json.loads((HERE / "scorecard.json").read_text()) == result
        print(result)


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Enable assertions for the audit")
    if sys.argv[1:] == ["replay"]:
        replay()
    elif sys.argv[1:] == ["stress"]:
        stress()
    elif sys.argv[1:] == ["check-url"]:
        widths = clipped_widths((REPO / TARGET).read_text())
        if widths:
            sys.exit(f"Verification clips the server URL at widths {widths}")
    else:
        {"blind": blind, "record": record}[sys.argv[1]](Path(sys.argv[2]))
