#!/usr/bin/env python3
"""Check committed fleet transitions for a selective template v1.0.0 adopter."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from local_validate import NO_PRIOR_STATE, git, git_environment, require_commit

RELEASE = b"v1.0.0 0e54aaa09d0565ce103035f213953639fc068a73\n"
COMPATIBILITY = "a06d228d98075a013e9cc88fc6d88841122153af98ef6c461ab75bd66bf7615b"
INPUTS = {
    "fleet.json": "config",
    "engine-rollout-evidence.json": "rollout-evidence",
    "next-engine-rollout-evidence.json": "next-engine-rollout-evidence",
}


def read_snapshot(repo: Path, sha: str, work: Path, prefix: str) -> list[str]:
    def read(*args: str) -> bytes:
        return subprocess.check_output(["git", "-C", str(repo), *args], env=git_environment())

    entries = {}
    for line in read("ls-tree", "-z", sha).split(b"\0"):
        if line:
            meta, name = line.split(b"\t", 1)
            entries[name] = meta.split()

    def blob(name: str) -> bytes:
        entry = entries.get(name.encode())
        if not entry or entry[:2] != [b"100644", b"blob"]:
            raise ValueError(f"{sha} requires a regular {name}")
        return read("cat-file", "blob", entry[2].decode("ascii"))

    if blob("TEMPLATE_RELEASE") != RELEASE or hashlib.sha256(blob("template-compatibility.json")).hexdigest() != COMPATIBILITY:
        raise ValueError(f"{sha} does not record the reviewed v1.0.0 baseline")
    options = []
    for name, option in INPUTS.items():
        if option == "next-engine-rollout-evidence" and name.encode() not in entries:
            continue
        data = blob(name)
        if not isinstance(json.loads(data), dict):
            raise ValueError(f"{sha} requires a JSON object in {name}")
        target = work / (prefix + name)
        target.write_bytes(data)
        options.extend(["--" + prefix + option, str(target)])
    if not prefix:
        paths = work / "tree-paths"
        paths.write_bytes(read("ls-tree", "-rz", "--name-only", sha))
        options.extend(["--tree-paths", str(paths)])
    return options


def check(repo: Path, source: str, base: str) -> int:
    require_commit(repo, source)
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary)
        command = [sys.executable, "-I", str(SCRIPTS / "validate.py"), "--strict"]
        command.extend(read_snapshot(repo, source, work, ""))
        if base == NO_PRIOR_STATE:
            initial = work / "previous-fleet.json"
            initial.write_text('{"controllers":{},"managed_images":{}}\n')
            command.extend(["--previous-config", str(initial)])
        else:
            require_commit(repo, base)
            subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", base, source],
                           env=git_environment(), check=True)
            command.extend(read_snapshot(repo, base, work, "previous-"))
        result = subprocess.run(command, cwd=work, env=git_environment())
        if not result.returncode:
            print(json.dumps({"check": "selective-v1.0.0", "source": source, "base": base,
                              "tree": git(repo, "rev-parse", source + "^{tree}")}))
        return result.returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--base", required=True)
    args = parser.parse_args()
    try:
        sys.exit(check(args.repository.resolve(strict=True), args.source, args.base))
    except (OSError, ValueError, RecursionError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"selective adopter check failed: {error}\n")
