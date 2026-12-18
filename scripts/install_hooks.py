#!/usr/bin/env python3
"""Install git pre-commit and pre-push hooks for build, version, and test checks."""

import os
import stat
import subprocess

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PRE_COMMIT_SCRIPT = """#!/usr/bin/env bash
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"

python3 scripts/build.py --check
python3 scripts/test.py
"""

PRE_PUSH_SCRIPT = """#!/usr/bin/env bash
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"

python3 scripts/build.py --check
python3 scripts/test.py

while read -r local_ref local_sha _remote_ref _remote_sha; do
    if [[ "$local_ref" == refs/tags/v* && "$local_sha" != "0000000000000000000000000000000000000000" ]]; then
        python3 scripts/bump_version.py --verify-tag "$local_ref"
    fi
done
"""


def _write_hook(name, body):
    proc = subprocess.run(
        ["git", "rev-parse", "--git-path", "hooks/" + name],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    hook_path = proc.stdout.strip()
    if not os.path.isabs(hook_path):
        hook_path = os.path.join(REPO_ROOT, hook_path)
    os.makedirs(os.path.dirname(hook_path), exist_ok=True)
    with open(hook_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(body)
    mode = os.stat(hook_path).st_mode
    os.chmod(hook_path, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"Installed {name} hook at {hook_path}")


def main():
    _write_hook("pre-commit", PRE_COMMIT_SCRIPT)
    _write_hook("pre-push", PRE_PUSH_SCRIPT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
