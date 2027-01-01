"""Exercise the review fallback with local Git repositories only."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "export_review.py"


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True).strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.chdir(tmp_path)
    git("init", "-q", "-b", "dev")
    git("config", "user.name", "Reviewer")
    git("config", "user.email", "review@example.invalid")
    git("config", "core.autocrlf", "false")
    Path(".gitignore").write_text("/.aeropulse-review-*.txt\n")
    git("add", ".gitignore")
    git("commit", "-qm", "base")
    git("remote", "add", "origin", ".")
    git("fetch", "-q", "origin", "dev")
    git("switch", "-qc", "feature")
    return tmp_path


def export() -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--target", "origin/dev"], capture_output=True, text=True
    )


@pytest.mark.parametrize("mode", ["mixed", "staged", "committed"])
def test_review_scope(repo: Path, mode: str) -> None:
    base = git("rev-parse", "HEAD")
    git("switch", "-q", "dev")
    Path("target").write_text("outside feature")
    git("add", "target")
    git("commit", "-qm", "target advanced")
    git("fetch", "-q", "origin", "dev")
    git("switch", "-q", "feature")
    expected = []
    if mode != "staged":
        Path("app.py").write_text("committed")
        git("add", "app.py")
        git("commit", "-qm", "implementation")
        expected.append("app.py")
    if mode != "committed":
        Path("test file.py").write_text("staged")
        git("add", "test file.py")
        expected.append("test file.py")
    if mode == "mixed":
        Path("test file.py").write_text("private change")
        Path("notes").write_text("private notes")
    status = git("status", "--porcelain")
    result = export()
    assert result.returncode == 0, result.stderr
    path = repo / result.stdout.strip()
    header, patch = path.read_bytes().split(b"\n\n", 1)
    info = json.loads(header)
    assert info["merge_base"] == base
    assert info["target_commit"] == git("rev-parse", "dev")
    assert info["index_tree"] == git("write-tree")
    assert info["changed"] == expected
    assert info["excluded_unstaged"] == (["test file.py"] if mode == "mixed" else [])
    assert info["excluded_untracked"] == (["notes"] if mode == "mixed" else [])
    assert ("WARNING" in result.stderr) == (mode == "mixed")
    assert patch == subprocess.check_output(["git", "diff", "--cached", base]) + b"\nEND REVIEW\n"
    assert b"private" not in patch
    assert git("status", "--porcelain") == status
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    path.unlink()


@pytest.mark.parametrize("case", ["empty", "stale", "missing", "binary", "secret", "unignored"])
def test_incomplete_review(repo: Path, case: str) -> None:
    if case != "empty":
        path = Path(".env" if case == "secret" else "data")
        path.write_bytes(b"\x00" if case == "binary" else b"private")
        git("add", str(path))
    if case == "stale":
        git("commit", "-qm", "advance")
        git("branch", "-f", "dev", "HEAD")
    elif case == "missing":
        git("update-ref", "-d", "refs/remotes/origin/dev")
    elif case == "unignored":
        Path(".gitignore").unlink()
    result = export()
    assert result.returncode == 1
    assert "INCOMPLETE" in result.stderr
    assert "private" not in result.stderr
    assert not result.stdout
    assert not list(repo.glob(".aeropulse-review-*.txt"))


@pytest.mark.parametrize("case", ["add", "delete", "update", "invalid-utf8", "forced-text"])
def test_unreviewable_patch(repo: Path, case: str) -> None:
    if case in {"invalid-utf8", "forced-text"}:
        if case == "forced-text":
            Path(".git/info/attributes").write_text("data diff\n")
        Path("data").write_bytes(b"private\xff" if case == "invalid-utf8" else b"private\x00")
        git("add", "data")
    else:
        original = git("rev-parse", "HEAD")
        git("update-index", "--add", "--cacheinfo", f"160000,{original},module")
        if case != "add":
            git("commit", "-qm", "base with gitlink")
            git("branch", "-f", "dev", "HEAD")
            git("fetch", "-q", "origin", "dev")
            if case == "delete":
                git("update-index", "--force-remove", "module")
            else:
                git("update-index", "--cacheinfo", f"160000,{git('rev-parse', 'HEAD')},module")
    result = export()
    assert result.returncode == 1
    assert "INCOMPLETE" in result.stderr
    assert ("text" if case in {"invalid-utf8", "forced-text"} else "Submodule") in result.stderr
    assert "private" not in result.stderr
    assert not result.stdout
    assert not list(repo.glob(".aeropulse-review-*.txt"))


def test_remote_advances_after_diff(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    Path("feature").write_text("new")
    git("add", "feature")
    git("commit", "-qm", "feature")
    spec = importlib.util.spec_from_file_location("export_review", SCRIPT)
    assert spec and spec.loader
    exporter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(exporter)
    run_git = exporter.git

    def advance_remote(*args: str) -> bytes:
        result: bytes = run_git(*args)
        if args[:2] == ("diff", "--patch"):
            # Change only the remote branch, leaving the tracking ref untouched.
            git("branch", "-f", "dev", "HEAD")
        return result

    monkeypatch.setattr(exporter, "git", advance_remote)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--target", "origin/dev"])
    status = exporter.main()
    output = capsys.readouterr()
    assert git("rev-parse", "dev") != git("rev-parse", "origin/dev")
    assert status == 1
    assert "INCOMPLETE: Stale" in output.err
    assert not output.out
    assert not list(repo.glob(".aeropulse-review-*.txt"))
