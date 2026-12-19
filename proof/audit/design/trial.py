"""Run trial.py init, then the printed tool with TOKEN guide|source|theme|write|edit|render."""

import hashlib
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SPEC = json.loads((HERE / "protocol.json").read_text())
TARGET = SPEC["target"]
BASE = SPEC["base"]


def git(*args, data=None, **env):
    return subprocess.check_output(["git", *args], input=data, cwd=REPO, env=os.environ | env)


def get(commit, name):
    return git("show", f"{commit}:{name}").decode()


def snapshots(tmp):
    env = {"GIT_INDEX_FILE": str(tmp / "index")}
    lines = get(BASE, "DESIGN.md").splitlines(True)
    excerpt = "\n".join("".join(lines[a - 1 : b]) for a, b in SPEC["excerpt_lines_inclusive"])
    blob = git("hash-object", "-w", "--stdin", data=excerpt.encode()).decode().strip()
    git("read-tree", BASE, **env)
    commits = {}
    for arm in "ABC":
        if arm == "B":
            git("update-index", "--cacheinfo", f"100644,{blob},DESIGN.md", **env)
        if arm == "C":
            git("update-index", "--force-remove", "DESIGN.md", **env)
        tree = git("write-tree", **env).decode().strip()
        commit = git("commit-tree", tree, "-m", "snapshot").decode().strip()
        delta = git("diff", "--name-only", BASE, commit).splitlines()
        assert delta == ([] if arm == "A" else [b"DESIGN.md"])
        commits[arm] = commit
    return commits


def init(*, comparison=False):
    tmp = Path(tempfile.mkdtemp(prefix="screen-"))
    tool = tmp / "task"
    tool.symlink_to(Path(__file__).resolve())
    commits = snapshots(tmp)
    print(tool)
    blocks = []
    for _ in range(3):
        block = []
        for arm in secrets.SystemRandom().sample("ABC", 3):
            run = tmp / secrets.token_hex(4)
            run.mkdir()
            code = secrets.token_hex(4)
            (run / "session").write_text(json.dumps([arm, commits[arm], code]))
            block.append(code)
            print(run.name)
        blocks.append(sorted(block))
    if comparison:
        (tmp / "blocks.json").write_text(json.dumps(blocks, indent=2) + "\n")


def build(run, commit, source, *, stress=False, comparison=False):
    app = run / "app"
    if not (run / "node_modules").exists():
        (run / "node_modules").symlink_to(REPO / "node_modules")
    app.mkdir(exist_ok=True)
    for name in (
        "package.json",
        "tailwind.config.js",
        "postcss.config.js",
        "src/index.css",
        "src/platform/types.ts",
        "src/client/api.ts",
        "src/client/generated.ts",
    ):
        dest = app / name
        dest.parent.mkdir(exist_ok=True)
        dest.write_text(get(commit, "frontend/" + name))
    if not (app / "node_modules").exists():
        (app / "node_modules").symlink_to(REPO / "frontend/node_modules")
    (app / "src/Login.vue").write_text(source)
    (app / "render.mjs").write_bytes((HERE / "render.mjs").read_bytes())
    flags = ["--stress"] if stress else []
    if comparison:
        flags.append("--comparison")
    subprocess.run(["node", "render.mjs", *flags], cwd=app, check=True)


def serve(run, action):
    arm, commit, _ = json.loads((run / "session").read_text())
    original = get(commit, TARGET)
    script = original.split("<template>", 1)[0]
    out = run / "Login.vue"
    log = run / "log"
    past = [json.loads(line)["op"] for line in log.read_text().splitlines()] if log.exists() else []
    current = out.read_text() if out.exists() else original
    paths = {
        "guide": ["DESIGN.md"],
        "source": [TARGET],
        "theme": ["frontend/src/index.css", "frontend/tailwind.config.js"],
    }
    record = {"op": action}
    if action in paths:
        for name in paths[action]:
            if name == "DESIGN.md" and arm == "C":
                print("No additional guide.")
                record["absent"] = name
                continue
            body = current if name == TARGET else get(commit, name)
            record[name] = hashlib.sha256(body.encode()).hexdigest()
            print(body)
    elif action in ("write", "edit"):
        if "guide" not in past or "source" not in past:
            raise ValueError("Read guide and source first")
        if action == "write":
            current = script + sys.stdin.read().lstrip()
        else:
            for before, after in json.load(sys.stdin):
                if not before or current.count(before) != 1:
                    raise ValueError("Expected one literal match")
                current = current.replace(before, after, 1)
        if not current.startswith(script + "<template>") or "<script" in current[len(script) :]:
            raise ValueError("Only template and styles may change")
        out.write_text(current)
        record["output"] = hashlib.sha256(current.encode()).hexdigest()
    elif action == "render":
        if past.count(action) >= 2:
            raise ValueError("Preview limit reached")
        build(run, commit, current, comparison=(run.parent / "blocks.json").exists())
        for file in sorted(run.glob("*.png")):
            print(file)
    else:
        raise ValueError(action)
    with log.open("a") as stream:
        print(json.dumps(record), file=stream)


if __name__ == "__main__":
    if Path(__file__).is_symlink():
        token, op = sys.argv[1:]
        if not (len(token) == 8 and all(c in "0123456789abcdef" for c in token)):
            raise ValueError(token)
        serve(Path(sys.argv[0]).absolute().parent / token, op)
    elif sys.argv[1:] in (["init"], ["init-comparison"]):
        init(comparison=sys.argv[1] == "init-comparison")
