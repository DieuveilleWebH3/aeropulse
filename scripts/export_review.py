"""Export a local PR review snapshot from the repository root."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def git(*args: str) -> bytes:
    try:
        return subprocess.run(
            ["git", *args],
            capture_output=True,
            check=True,
            timeout=30,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        ).stdout
    except subprocess.SubprocessError as exc:
        raise ValueError(f"git {args[0]} failed. Check history, remote access and index.") from exc


def revision(ref: str) -> str:
    return git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()


def paths(data: bytes) -> list[str]:
    return [p.decode("utf-8", "surrogateescape") for p in data.split(b"\0") if p]


def verify_target(remote: str, ref: str, tip: str) -> None:
    if git("ls-remote", "--refs", remote, ref).split() != [tip.encode(), ref.encode()]:
        raise ValueError("Stale or missing PR target. Fetch and retry.")


def snapshot(target: str) -> bytes:
    if git("rev-parse", "--show-prefix").strip():
        raise ValueError("Run from the repository root.")
    remote, _, branch = target.partition("/")
    if not branch or remote.startswith("-") or remote not in git("remote").decode().splitlines():
        raise ValueError("Specify a configured remote and branch, e.g. origin/dev.")
    ref = f"refs/heads/{branch}"
    git("check-ref-format", ref)
    tracking = f"refs/remotes/{target}"
    tip = revision(tracking)
    verify_target(remote, ref, tip)
    head = revision("HEAD")
    bases = git("merge-base", "--all", tip, head).decode().splitlines()
    if len(bases) != 1:
        raise ValueError("Expected one merge base. Inspect history manually.")
    base = bases[0]
    tree = git("write-tree").decode().strip()
    options = (
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--no-renames",
        "--ignore-submodules=none",
    )
    scope = (*options, base, tree, "--")
    # With renames disabled each raw record has one header and one path.
    records = git("diff", "--raw", "-z", *scope).split(b"\0")
    for header in records[:-1:2]:
        if b"160000" in header.removeprefix(b":").split()[:2]:
            raise ValueError("Submodule changes require manual review.")
    files = [name.decode("utf-8") for name in records[1::2]]
    if not files:
        raise ValueError("Empty review. Check the target and stage intended files.")
    for name in files:
        leaf = Path(name).name.lower()
        if (
            (leaf.startswith(".env") and leaf != ".env.example")
            or leaf.endswith((".key", ".pem", ".pfx", ".p12"))
            or leaf.startswith(".aeropulse-review-")
        ):
            raise ValueError("Potentially sensitive path. Inspect locally.")
    if any(
        line.startswith(b"-\t-\t") for line in git("diff", "--numstat", "-z", *scope).split(b"\0")
    ):
        raise ValueError("Binary changes require manual review.")
    unstaged = paths(git("diff", "--name-only", "-z", *options, "--"))
    untracked = paths(git("ls-files", "--others", "--exclude-standard", "-z"))
    diff = git("diff", "--patch", *scope)
    if b"\0" in diff:
        raise ValueError("NUL in patch text. Inspect manually.")
    try:
        diff.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Invalid UTF-8 patch text. Inspect manually.") from exc
    verify_target(remote, ref, tip)
    if not diff or (head, tip, tree) != (
        revision("HEAD"),
        revision(tracking),
        git("write-tree").decode().strip(),
    ):
        raise ValueError("Empty diff or changed snapshot. Retry.")
    if unstaged or untracked:
        print("WARNING: excluded work. Inspect the path lists before handoff.", file=sys.stderr)
    manifest = {
        "target": target,
        "target_commit": tip,
        "merge_base": base,
        "head": head,
        "index_tree": tree,
        "changed": files,
        "excluded_unstaged": unstaged,
        "excluded_untracked": untracked,
        "diff_bytes": len(diff),
    }
    return json.dumps(manifest, indent=2).encode() + b"\n\n" + diff + b"\nEND REVIEW\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, help="PR target, e.g. origin/dev")
    args = parser.parse_args()
    try:
        evidence = snapshot(args.target)
        fd, filename = tempfile.mkstemp(dir=".", prefix=".aeropulse-review-", suffix=".txt")
        path = Path(filename)
        try:
            with os.fdopen(fd, "wb") as output:
                git("check-ignore", "-q", "--", path.name)
                output.write(evidence)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        print(path.name)
    except (ValueError, OSError) as exc:
        print(f"INCOMPLETE: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
