"""Run python3 files.py init, then use the printed session tool. Export with files.py export DIR."""

import difflib
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROTOCOL = json.loads((HERE / "protocol.json").read_text())
BASE = PROTOCOL["base"]


def git(*args, data=None, **env):
    return subprocess.check_output(["git", *args], cwd=HERE.parents[2], input=data, env=os.environ | env)


def snapshot(directory, condition):
    env = {"GIT_INDEX_FILE": str(directory / "index")}
    git("read-tree", BASE, **env)
    remove = [PROTOCOL["omit_everywhere"]]
    if condition != "A":
        docs = git("ls-files", "*.md", **env).decode().splitlines()
        for name in docs:
            domain = name.startswith(("docs/adr/", "docs/state-machines/")) or name == "docs/gp03-model.md"
            if name != "AGENTS.md" and not (condition == "B" and domain):
                remove.append(name)
        root = PROTOCOL["minimal"] + (PROTOCOL["domain"] if condition == "B" else "")
        blob = git("hash-object", "-w", "--stdin", data=root.encode()).decode().strip()
        git("update-index", "--cacheinfo", f"100644,{blob},AGENTS.md", **env)
    git("update-index", "--force-remove", "--", *remove, **env)
    tree = git("write-tree", **env).decode().strip()
    return git("commit-tree", tree, "-m", "snapshot").decode().strip()


def init():
    directory = Path(tempfile.mkdtemp(prefix="files-"))
    tool = directory / "files.py"
    tool.symlink_to(Path(__file__).resolve())
    commits = {label: snapshot(directory, label) for label in PROTOCOL["conditions"]}
    key = {}
    print(tool)
    for label, commit in commits.items():
        changes = git("diff", "--name-only", commits["A"], commit).decode().splitlines()
        if any(not path.endswith(".md") for path in changes):
            raise ValueError(changes)
        ids = []
        for _ in range(PROTOCOL["replicates_per_condition"]):
            token = secrets.token_hex(5)
            (directory / token).mkdir()
            key[token] = {"condition": label, "commit": commit, "blind": secrets.token_hex(5)}
            ids.append(token)
        print(label, commit, *ids)
        print(git("show", f"{commit}:AGENTS.md").decode())
    (directory / "key.json").write_text(json.dumps(key, indent=2))


def source(commit, name):
    return git("show", f"{commit}:{name}").decode()


def export(directory):
    out = directory / "blind"
    out.mkdir(exist_ok=True)
    key = json.loads((directory / "key.json").read_text())
    for token, session in sorted(key.items(), key=lambda pair: pair[1]["blind"]):
        patch = []
        for name in PROTOCOL["editable"]:
            file = directory / token / Path(name).name
            if file.exists():
                patch.extend(
                    difflib.unified_diff(
                        source(session["commit"], name).splitlines(True),
                        file.read_text().splitlines(True),
                        fromfile="a/" + name,
                        tofile="b/" + name,
                    )
                )
        (out / (session["blind"] + ".diff")).write_text("".join(patch))


def serve(directory, token, operation, *args):
    commit = json.loads((directory / "key.json").read_text())[token]["commit"]
    session = directory / token
    files = git("ls-tree", "-r", "--name-only", commit).decode().splitlines()
    returned = {}
    record = {"operation": operation, "args": args, "returned": returned}

    def lines(name):
        if name not in files:
            raise ValueError("File unavailable")
        overlay = session / Path(name).name
        if name in PROTOCOL["editable"] and overlay.exists():
            return overlay.read_text()
        return source(commit, name)

    def perform():
        if operation == "list":
            names = [name for name in files if name.startswith(args[0] if args else "")]
            record["listed"] = names
            return "\n".join(names)
        if operation == "read":
            name, *bounds = args
            content = lines(name).splitlines()
            start = max(1, int(bounds[0])) if bounds else 1
            stop = min(len(content), int(bounds[1])) if len(bounds) > 1 else len(content)
            if start <= stop:
                returned[name] = [start, stop]
            return "\n".join(content[start - 1 : stop])
        if operation == "grep":
            needle = args[0].lower()
            matches = []
            for name in files:
                if len(args) > 1 and not name.startswith(args[1]):
                    continue
                try:
                    content = lines(name)
                except UnicodeDecodeError:
                    continue
                for index, line in enumerate(content.splitlines(), 1):
                    if needle in line.lower():
                        returned.setdefault(name, []).append(index)
                        matches.append(f"{name}:{index}:{line[:500]}")
                        if len(matches) == 100:
                            return "\n".join(matches)
            return "\n".join(matches)
        if operation == "edit":
            (name,) = args
            if name not in PROTOCOL["editable"]:
                raise ValueError("Path outside task")
            content = lines(name)
            changes = json.load(sys.stdin)
            for before, after in changes:
                if not before or content.count(before) != 1:
                    raise ValueError("Each original must occur exactly once")
                content = content.replace(before, after)
            (session / Path(name).name).write_text(content)
            record["changes"] = changes
            return "Saved"
        raise ValueError("Use list, read, grep or edit")

    try:
        print(perform())
    except (ValueError, TypeError, IndexError) as error:
        record["error"] = str(error)
        print(error)
    finally:
        with (session / "operations.jsonl").open("a") as log:
            print(json.dumps(record), file=log)


if __name__ == "__main__":
    if Path(__file__).is_symlink():
        serve(Path(__file__).absolute().parent, *sys.argv[1:])
    elif sys.argv[1:] == ["init"]:
        init()
    elif sys.argv[1] == "export":
        export(Path(sys.argv[2]))
