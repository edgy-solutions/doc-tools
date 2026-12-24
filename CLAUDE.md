# doc-tools — lane conventions

Working guidance for this repo lives in [`AGENTS.md`](AGENTS.md): the pipeline,
the extension patterns, and the safety guardrails. This file carries the
standing *conventions* of the 2026-10-06 fleet directive, which apply to every
repo and are mirrored in `invincible-agent/CLAUDE.md`. Placed here by packets
from `ia-01/lane/01` and `ia-gov/lane/gov`, and committed by the owning lane:
this file is a convention record, not a session file.

## Conventions

- **Only the owning lane commits in this repo, and a session file is never
  committed at all.** Packets and handoffs are *placed* under `sessions/` and
  stay local files there -- ruled 2026-11-12, every repo, and `sessions/` is
  gitignored here. Anything else a peer places in this tree is committed by
  the owning lane along with its own work, so authorship and review stay with
  the lane that owns the tree.

  A branch that still *tracks* files under `sessions/` loses them from disk
  the moment it merges a master that untracked them: the merge records the
  deletions and git removes the files. From the worktree root, run
  `git ls-files sessions | head -1`; if it prints anything, run
  `git rm -r -q --cached sessions` and commit **before** merging. If a merge
  has already deleted them, `git archive HEAD^1 sessions | tar -x` restores
  the tree and leaves the index alone, where `git checkout HEAD^1 -- sessions`
  would stage them all over again. Never `git add -f` a session file.

- **Print a length and a hash prefix, never a secret value.** A secret's
  presence or equality is shown as `len=N sha256:XXXXXXXX` (first 8 hex). This
  is not hypothetical here: a drift script in this repo once printed three live
  credentials into a transcript, and the transcript is not editable.
  `tools/drift_check.py` now redacts on a name match.

- **A stacked PR runs no CI gate.** Measured from the tree, not assumed:
  `.github/workflows/build-container.yml` is this repo's only workflow and its
  `pull_request` trigger is scoped `branches: [main]`. A PR based on `main` is
  built; a PR stacked on another branch dispatches nothing at all — not a
  failure, not a skip, no run record. Rebase onto `main` before expecting a
  verdict.

- **Show the values diff before a roll.** Before a `helm upgrade` from
  `charts/`, render with the deployed values (`helm template`) and diff against
  the live release (`helm get values` / `helm get manifest`); show that diff to
  whoever approves the roll. Secret-bearing keys appear by length and sha256
  prefix only, per the rule above.

- **Python through this repo's venv only.** `uv run` or `.venv/Scripts/python`
  — `pyproject.toml` and `uv.lock` are here. Never a bare `python`/`py` from
  `PATH` or another checkout's venv: this repo has already had a conclusion
  inverted by a stale interpreter reading a stale file successfully.

  And, **on the Windows laptop**, run the suite **from PowerShell**,
  redirecting to a log:
  `& .\.venv\Scripts\python.exe -m pytest tests/ -q > pytest.log; Get-Content pytest.log -Tail 5`.
  A system interpreter loads a different `python-magic`/libmagic pairing and
  blocks for ever at import (`magic/compat.py`): no output, one core pegged,
  and the process outlives the session — on 2026-10-02 four of these had been
  running for one to two days. The venv interpreter under the Bash tool hangs
  in collection the same way and prints nothing, while from PowerShell the
  suite finishes in well under a minute — but the shell is the symptom and
  `PATH` is the cause; see the paragraph below before reasoning from it. Every
  module pays for this because `doc_tools/__init__.py` imports the Dagster
  defs, which pull `unstructured`, which pulls `python-magic`. **A run that
  produces no output is an interpreter-and-shell problem before it is a code
  problem** — kill it rather than leaving it running. (From #64, which this
  supersedes.)

  **The shell half of that is a `PATH` problem, not a property of bash.**
  Corrected 2026-12-08 and completed 2026-12-09; this rule carried the
  unexplained version for ten weeks, and an unexplained fact cannot tell you
  which cases it covers. Git Bash puts `/usr/bin/msys-magic-1.dll` on `PATH`,
  and that filename is one of the six names python-magic's Windows loader
  tries (`magic/loader.py`) — so the venv interpreter under a bash-family
  shell loads the msys DLL. Under the PowerShell `PATH` **none** of the six
  resolves, so no DLL loads at all: `import magic` raises the loader's own
  `ImportError`, `unstructured` catches that, sets
  `LIBMAGIC_AVAILABLE = False`, and falls back to the `filetype` package.
  Same `python.exe` either way; one shell loads the wrong DLL, the other
  loads none. Measured here as a controlled pair, one variable:
  `import doc_tools` with the venv interpreter under the Bash tool, msys
  entries **present**, did not finish in 120 s and printed nothing; with
  `/usr/bin`, `/bin` and `/mingw64/bin` dropped from `PATH` and nothing else
  changed, it returned in **40.5 s**. Three consequences worth having. A
  **non-Windows** bash — CI, a container — is not affected by this at all, so
  do not carry the rule into a Linux runner. A Bash-tool command that
  genuinely needs `doc_tools` **can** be made to work by dropping those entries
  from `PATH` for that one command. And **on the laptop** no local run gets a
  working libmagic — Git Bash loads a DLL that hangs, PowerShell loads none —
  so **a laptop green on a file-type-detection path proves nothing about where
  the real library is present.** What is established about the other two, and on what basis — both
  read out of the workflow, neither one a load observed in place: the **image**
  installs `libmagic1` (`.github/workflows/build-container.yml`), the library
  the Linux loader looks for. The **CI `tests` job** runs pytest on bare
  `ubuntu-latest` and installs no libmagic of its own, so what it loads is
  **not established at all**, and its green does not settle that in either
  direction. None of the three consequences licenses abandoning the laptop's
  default: **on the Windows laptop, run the suite from PowerShell.** It is one
  line, it has no `PATH` to negotiate, and a wrong guess here costs a pegged
  core and a process that outlives the session.

  **On the Linux workstation none of the above applies.** Observed there by the review lane on
  2026-12-22: the real library loads (`libmagic.so.1`,
  `LIBMAGIC_AVAILABLE True`, and a PDF buffer reads as `application/pdf`),
  and the suite runs from bash in well under a minute. Every test run there,
  a single file included, takes the shared test lock:
  `flock -w 14400 -E 75 ~/.test-lock/linux.lock .venv/bin/python -m pytest -q > pytest.log 2>&1; tail -n 5 pytest.log`.
  Exit 75 means the lock was not obtained and nothing ran: report it, do not
  loop, and never delete or recreate the lock file.
