"""ADR-0209: session files are placed, never committed.

`sessions/` is a message queue implemented as a directory. Packets, handoffs and
reports are written there and left untracked (docs/adr/ADR-0209, CLAUDE.md
"Conventions"). Nothing checked it: compliance was 0 tracked files on
2026-12-22 by hand. These tests check it on every run.

Why it matters beyond authorship: a branch that still TRACKS files under
`sessions/` loses them from disk the moment it merges a master that untracked
them (CLAUDE.md). So a tracked session file is a future deletion as well as a
breach.

Git is required. CI's suite runs in a checkout (build-container.yml), so
there a missing git FAILS. Only outside CI, in a tree with no git, does the
git half skip, and it says why.
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args],
                          capture_output=True, text=True, timeout=60)


def _need_git():
    usable = shutil.which("git") is not None and _git("rev-parse", "--git-dir").returncode == 0
    if usable:
        return
    if os.environ.get("CI"):
        pytest.fail("no usable git checkout in CI: ADR-0209's check cannot run")
    pytest.skip("not a git checkout (outside CI): ADR-0209's tracked-files check not run")


def _ignore_lines():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def test_gitignore_ignores_the_sessions_directory_and_never_unignores_it():
    lines = _ignore_lines()
    assert "sessions/" in lines, "ADR-0209: .gitignore must carry `sessions/`"
    # A negation after it (`!sessions/...`) would let a session file be added
    # with no -f, so none may exist anywhere in the file.
    negations = [line for line in lines if line.startswith("!") and "sessions" in line]
    assert negations == []


def test_no_file_under_sessions_is_tracked():
    _need_git()
    listed = _git("ls-files", "-z", "--", "sessions")
    assert listed.returncode == 0, listed.stderr
    tracked = [name for name in listed.stdout.split("\0") if name]
    # Count only: a session file's NAME can carry a lane, a subject or a document
    # identifier, and this message lands in CI logs on a public repo.
    assert len(tracked) == 0, (
        f"{len(tracked)} file(s) under sessions/ are tracked. ADR-0209: run "
        "`git rm -r -q --cached sessions` and commit (see CLAUDE.md before merging)")


@pytest.mark.parametrize("path", ["sessions/a-packet.md", "sessions/lane/handoff.md",
                                  "sessions/2026-01-01-x-from-y-subject.md"])
def test_git_itself_would_ignore_a_new_session_file(path):
    # The rule as git applies it, not as this file reads .gitignore: a global or
    # nested ignore file, or a later pattern, could change the answer.
    _need_git()
    checked = _git("check-ignore", "-q", "--no-index", "--", path)
    assert checked.returncode == 0, f"git would not ignore {path} (exit {checked.returncode})"
