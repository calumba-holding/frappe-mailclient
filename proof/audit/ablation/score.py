"""Score exported diffs with python3 score.py /tmp/.../blind/*.diff. No arguments scores the base."""

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from files import BASE, HERE, PROTOCOL, git


def score(work, diff):
    dependencies = [
        "package.json",
        "tsconfig.json",
        "vitest.config.ts",
        "src/client/types.ts",
        "src/policy/triage.ts",
    ]
    for path in [*PROTOCOL["editable"], *("frontend/" + name for name in dependencies)]:
        target = work / Path(path).relative_to("frontend")
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(git("show", f"{BASE}:{path}"))
    (work / "node_modules").symlink_to(HERE.parents[2] / "frontend/node_modules")
    shutil.copy(HERE / "probes.mjs", work)
    shutil.copy(work / "src/policy/composerSend.test.ts", work / "src/policy/original.test.ts")
    if diff and diff.stat().st_size:
        subprocess.run(["git", "apply", "-p2", str(diff.resolve())], cwd=work, check=True)
    config = json.loads((work / "tsconfig.json").read_text())
    config["compilerOptions"].update(noEmit=False, allowImportingTsExtensions=False, outDir="out")
    config["include"] = ["src/**/*.ts"]
    (work / "tsconfig.json").write_text(json.dumps(config))

    def passes(*args):
        process = subprocess.run(args, cwd=work, capture_output=True, timeout=60)
        if process.returncode:
            print((process.stdout + process.stderr).decode()[-2000:], file=sys.stderr)
        return process.returncode == 0

    build = passes("node_modules/.bin/tsc")
    original = passes("node_modules/.bin/vitest", "run", "original.test.ts")
    candidate = passes("node_modules/.bin/vitest", "run", "composerSend.test.ts")
    artifact = work / "out/policy/composerSend.js"
    probes = [0] * 7
    if artifact.exists():
        if diff:
            shutil.copy(artifact, diff.with_suffix(".mjs"))
            javascript = artifact.read_text()
            start = javascript.index("export function recheckedSeal(")
            end = javascript.index("\n}", start) + 2
            diff.with_suffix(".judge").write_text(
                f"{diff.stem}\n{diff.read_text()}\n{javascript[start:end]}\n"
            )
        result = subprocess.check_output(["node", "probes.mjs", artifact.as_uri()], cwd=work, timeout=10)
        probes = json.loads(result)
        if len(probes) != 7 or any(p not in (0, 1) for p in probes):
            raise ValueError(f"Bad probe results: {result!r}")
    return {
        "points": [*probes, int(build and original)],
        "build": build,
        "original": original,
        "candidate": candidate,
    }


if __name__ == "__main__":
    for path in list(map(Path, sys.argv[1:])) or [None]:
        with tempfile.TemporaryDirectory() as tmp:
            result = score(Path(tmp), path)
            print(json.dumps({"id": path.stem if path else "base", **result}), flush=True)
