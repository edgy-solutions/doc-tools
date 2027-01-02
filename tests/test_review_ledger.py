"""The review ledger: key layout, read and write sides, the tool, the ingest wiring."""
import ast
import importlib.util
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

import doc_tools.review_ledger as rl
from doc_tools.assets import playbook_ingestion as pi
from doc_tools.review_ledger import (
    APPROVED, REJECTED, UNREVIEWED, DirectoryReadStore, Entry, LedgerError,
    ReviewLedger, S3ReadStore, apply_review, document_prefix, entry_key,
    open_read_store, parse_entry, piece_prefix,
)
from doc_tools.review_ledger.writer import (
    DirectoryStore, LedgerWriter, S3Store, open_store,
)
from tests.test_playbook_ingestion import (  # the same offline harness
    FakeNeo4jClient, _cfg, _make_repo, _playbook_env, _run, harness,  # noqa: F401
)

ROOT = Path(__file__).resolve().parent.parent
DOC = "playbooks.fix"
PIECE = "playbooks.fix__sec-001__step-001"
H_A = "a" * 64
H_B = "b" * 64
ROLE = "platform-reviewer"
NOTE = "checked against the page"
PROCEDURE = "# Fix\n\n> [!WARNING]\n> Careful.\n\n1. one\n2. two\n"


def _clock(day=1):
    return lambda: datetime(2026, 12, day, 9, 30, 0, tzinfo=timezone.utc)


REVIEWER = "user-0042"


def _rec(w, status=APPROVED, sha=H_A, piece=PIECE, note="", **kw):
    return w.record(doc_id=DOC, piece_id=piece, text_sha256=sha, status=status,
                    reviewer_role=ROLE, reviewer_id=REVIEWER, note=note, **kw)


@pytest.fixture
def ledger(tmp_path):
    return tmp_path / "ledger"


@pytest.fixture
def writer(ledger):
    return LedgerWriter(DirectoryStore(ledger), clock=_clock())


def _review(ledger):
    return ReviewLedger(DirectoryReadStore(ledger)).for_document(DOC)


def _entry(**kw):
    base = dict(doc_id=DOC, piece_id=PIECE, text_sha256=H_A, status=APPROVED,
                reviewer_role=ROLE, reviewed_at="2026-12-01T09:30:00Z", seq=1, note="",
                reviewer_id=REVIEWER)
    base.update(kw)
    return Entry(**base)


# ---- keys ------------------------------------------------------------------

def test_keys_carry_hashes_and_a_number_never_an_identifier():
    e = _entry(seq=3)
    key = entry_key(e)
    assert DOC not in key and PIECE not in key and "fix" not in key
    assert key == piece_prefix(DOC, PIECE, H_A) + "000003.json"
    assert key.startswith(document_prefix(DOC))
    parts = key.split("/")
    assert [len(p) for p in parts] == [32, 32, 64, 11]


# ---- write and read --------------------------------------------------------

def test_a_recorded_decision_is_read_back_with_role_and_date(writer, ledger):
    _rec(writer)
    st = _review(ledger).status(PIECE, H_A)
    assert (st.status, st.reviewer_role, st.reviewed_at) == (APPROVED, ROLE, "2026-12-01T09:30:00Z")


def test_no_entry_is_unreviewed(ledger):
    st = _review(ledger).status(PIECE, H_A)
    assert st == rl.Status(UNREVIEWED)


def test_changed_text_is_unreviewed_and_changing_it_back_restores_the_status(writer, ledger):
    _rec(writer, sha=H_A)
    r = _review(ledger)
    assert r.status(PIECE, H_B).status == UNREVIEWED
    assert r.status(PIECE, H_A).status == APPROVED


def test_the_highest_sequence_wins_and_unreviewed_withdraws(writer, ledger):
    _rec(writer, APPROVED)
    _rec(writer, REJECTED)
    assert _review(ledger).status(PIECE, H_A).status == REJECTED
    _rec(writer, UNREVIEWED)
    st = _review(ledger).status(PIECE, H_A)
    assert st.status == UNREVIEWED and st.reviewer_role == ROLE and st.reviewed_at


def test_the_same_status_twice_is_refused_and_writes_nothing(writer, ledger):
    _rec(writer)
    before = sorted(p.name for p in ledger.rglob("*.json"))
    with pytest.raises(LedgerError, match="already approved"):
        _rec(writer)
    assert sorted(p.name for p in ledger.rglob("*.json")) == before


def test_withdrawing_with_no_entry_is_refused(writer, ledger):
    with pytest.raises(LedgerError):
        _rec(writer, UNREVIEWED)
    assert not ledger.exists() or not list(ledger.rglob("*.json"))


@pytest.mark.parametrize("kw", [
    dict(note="x" * 501), dict(note="a\nb"), dict(status="maybe"),
    dict(sha="ABC"), dict(piece="other.doc__sec-001"),
    dict(note="a\rb"), dict(sha="A" * 64),
])
def test_record_refuses_invalid_input(writer, kw):
    with pytest.raises(LedgerError) as ei:
        _rec(writer, **kw)
    for value in (DOC, PIECE, "other.doc__sec-001", ROLE):
        assert value not in str(ei.value)       # the rule is named, never the value


def test_a_note_of_exactly_500_characters_is_accepted(writer, ledger):
    _rec(writer, note="x" * 500)
    assert len(_review(ledger).entries[0].note) == 500


def test_a_blank_role_is_refused(writer):
    with pytest.raises(LedgerError):
        writer.record(doc_id=DOC, piece_id=PIECE, text_sha256=H_A, status=APPROVED,
                      reviewer_role="  ", reviewer_id=REVIEWER)


def test_directory_put_new_never_overwrites(ledger):
    s = DirectoryStore(ledger)
    s.put_new("ab/cd/000001.json", b"one")
    with pytest.raises(LedgerError, match="already exists"):
        s.put_new("ab/cd/000001.json", b"two")
    assert (ledger / "ab/cd/000001.json").read_bytes() == b"one"


class FakeS3:
    """In-memory S3 client: list_objects_v2 in two pages, get_object, put_object."""

    def __init__(self, objects=None, put_error=None):
        self.objects, self.puts, self.put_error = dict(objects or {}), [], put_error

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        outer = self

        class P:
            def paginate(self, Bucket, Prefix):
                keys = sorted(k for k in outer.objects if k.startswith(Prefix))
                half = max(1, len(keys) // 2)
                yield {"Contents": [{"Key": k} for k in keys[:half]]}
                yield {"Contents": [{"Key": k} for k in keys[half:]]}
        return P()

    def get_object(self, Bucket, Key):
        data = self.objects[Key]

        class B:
            def read(self_):
                return data
        return {"Body": B()}

    def put_object(self, **kw):
        if self.put_error:
            raise self.put_error
        self.puts.append(kw)
        self.objects[kw["Key"]] = kw["Body"]


def test_s3_read_store_lists_across_pages_and_strips_its_prefix():
    c = FakeS3({"led/v1/aa/1.json": b"1", "led/v1/aa/2.json": b"2", "led/v1/aa/3.json": b"3",
                "led/v1/bb/1.json": b"x"})
    s = S3ReadStore(c, "bkt", "led/v1")
    assert s.list("aa/") == ["aa/1.json", "aa/2.json", "aa/3.json"]
    assert s.get("aa/2.json") == b"2"


def test_a_stray_file_in_the_directory_ledger_is_ignored(writer, ledger):
    _rec(writer)
    before = _review(ledger).entries
    (ledger / "README.txt").write_text("not an entry")
    (ledger / ".DS_Store").write_bytes(b"\x00\x01")
    stray_dir = ledger / document_prefix(DOC)
    (stray_dir / "notes.txt").write_text("not an entry")
    (next(ledger.rglob("000001.json")).parent / "scratch.tmp").write_text("x")
    assert _review(ledger).entries == before


def test_a_stray_object_in_the_s3_ledger_is_ignored():
    c = FakeS3()
    _rec(LedgerWriter(S3Store(c, "bkt"), clock=_clock()))
    before = ReviewLedger(S3ReadStore(c, "bkt")).for_document(DOC).entries
    c.objects[f"{rl.DEFAULT_PREFIX}/{document_prefix(DOC)}README.txt"] = b"not an entry"
    c.objects[f"{rl.DEFAULT_PREFIX}/{document_prefix(DOC)}aa/.DS_Store"] = b"\x00"
    assert ReviewLedger(S3ReadStore(c, "bkt")).for_document(DOC).entries == before


@pytest.mark.parametrize("code,status", [("PreconditionFailed", 200), ("PreconditionFailed", None),
                                         ("SomethingElse", 412)])
def test_a_412_is_mapped_by_its_code_alone_or_its_status_alone(code, status):
    meta = {} if status is None else {"ResponseMetadata": {"HTTPStatusCode": status}}
    err = ClientError({"Error": {"Code": code}, **meta}, "PutObject")
    with pytest.raises(LedgerError, match="already exists"):
        S3Store(FakeS3(put_error=err), "bkt", "p").put_new("k/1.json", b"d")


def test_s3_store_puts_with_if_none_match_and_maps_412():
    c = FakeS3()
    S3Store(c, "bkt", "p").put_new("k/1.json", b"d")
    assert c.puts[0]["IfNoneMatch"] == "*" and c.puts[0]["Key"] == "p/k/1.json"
    assert c.puts[0]["Bucket"] == "bkt"
    err = ClientError({"Error": {"Code": "PreconditionFailed"},
                       "ResponseMetadata": {"HTTPStatusCode": 412}}, "PutObject")
    with pytest.raises(LedgerError, match="already exists"):
        S3Store(FakeS3(put_error=err), "bkt", "p").put_new("k/1.json", b"d")
    other = ClientError({"Error": {"Code": "AccessDenied"},
                         "ResponseMetadata": {"HTTPStatusCode": 403}}, "PutObject")
    with pytest.raises(ClientError):
        S3Store(FakeS3(put_error=other), "bkt", "p").put_new("k/1.json", b"d")


def test_the_writer_works_over_an_s3_store():
    c = FakeS3()
    w = LedgerWriter(S3Store(c, "bkt"), clock=_clock())
    _rec(w)
    r = ReviewLedger(S3ReadStore(c, "bkt")).for_document(DOC)
    assert r.status(PIECE, H_A).status == APPROVED


def test_two_writers_racing_leave_one_entry(ledger):
    class Stale(DirectoryStore):
        def list(self, prefix):
            return []                       # the listing from before the other write

    LedgerWriter(DirectoryStore(ledger), clock=_clock()).record(
        doc_id=DOC, piece_id=PIECE, text_sha256=H_A, status=APPROVED, reviewer_role=ROLE, reviewer_id=REVIEWER)
    with pytest.raises(LedgerError, match="already exists"):
        LedgerWriter(Stale(ledger), clock=_clock()).record(
            doc_id=DOC, piece_id=PIECE, text_sha256=H_A, status=REJECTED, reviewer_role=ROLE, reviewer_id=REVIEWER)
    assert len(list(ledger.rglob("*.json"))) == 1
    assert _review(ledger).status(PIECE, H_A).status == APPROVED


# ---- malformed entries -----------------------------------------------------

def _raw(**kw):
    d = {"schema": rl.SCHEMA, "doc_id": DOC, "piece_id": PIECE, "text_sha256": H_A,
         "status": APPROVED, "reviewer_role": ROLE, "reviewed_at": "2026-12-01T09:30:00Z",
         "seq": 1, "note": "", "reviewer_id": REVIEWER}
    d.update(kw)
    return {k: v for k, v in d.items() if v is not ...}


GOOD_KEY = entry_key(_entry())


@pytest.mark.parametrize("data", [
    b"not json", b"[1]", b"\xff\xfe",
    json.dumps(_raw(schema="other/1")).encode(),
    json.dumps(_raw(doc_id=...)).encode(),
    json.dumps(_raw(seq="1")).encode(),
    json.dumps(_raw(seq=True)).encode(),
    json.dumps(_raw(seq=0)).encode(),
    json.dumps(_raw(extra=1)).encode(),
    json.dumps(_raw(status="maybe")).encode(),
    json.dumps(_raw(text_sha256="A" * 64)).encode(),
    json.dumps(_raw(text_sha256="a" * 63)).encode(),
    json.dumps(_raw(reviewed_at="2026-12-01")).encode(),
    json.dumps(_raw(reviewer_role="  ")).encode(),
    json.dumps(_raw(piece_id="other__x")).encode(),
])
def test_every_malformed_entry_is_refused_naming_only_the_key(data):
    with pytest.raises(LedgerError) as ei:
        parse_entry(data, GOOD_KEY)
    assert GOOD_KEY in str(ei.value) and DOC not in str(ei.value) and PIECE not in str(ei.value)


def test_a_good_entry_parses_and_round_trips():
    e = _entry(note="é ok")
    assert parse_entry(e.to_json(), entry_key(e)) == e
    assert e.to_json().endswith(b"\n") and "é".encode() in e.to_json()


def test_an_entry_with_no_note_key_parses_with_an_empty_note():
    e = _entry()
    raw = json.loads(e.to_json())
    del raw["note"]
    got = parse_entry(json.dumps(raw).encode("utf-8"), entry_key(e))
    assert got == e and got.note == ""


def test_an_entry_at_the_wrong_key_is_refused():
    with pytest.raises(LedgerError):
        parse_entry(_entry().to_json(), piece_prefix(DOC, PIECE, H_A) + "000002.json")


def test_an_entry_for_another_document_under_this_prefix_is_refused(ledger):
    other = _entry(doc_id="playbooks.other", piece_id="playbooks.other__s")
    key = document_prefix(DOC) + "x/" + H_A + "/000001.json"
    (ledger / key).parent.mkdir(parents=True)
    (ledger / key).write_bytes(other.to_json())
    with pytest.raises(LedgerError):
        _review(ledger)


def test_a_misplaced_entry_fails_the_document(writer, ledger):
    _rec(writer)
    src = next(ledger.rglob("*.json"))
    dst = src.parent / "000009.json"
    src.rename(dst)
    with pytest.raises(LedgerError):
        _review(ledger)


def test_a_gap_in_a_sequence_fails_the_document(writer, ledger):
    _rec(writer, APPROVED)
    _rec(writer, REJECTED)
    next(ledger.rglob("000001.json")).unlink()
    with pytest.raises(LedgerError, match="gap"):
        _review(ledger)


def test_error_messages_never_carry_identifiers_or_notes(writer, ledger):
    secret = "zzz-private-note"
    for call in (lambda: _rec(writer, UNREVIEWED), lambda: _rec(writer, note="x" * 501),
                 lambda: (_rec(writer, note=secret), _rec(writer, note=secret))):
        with pytest.raises(LedgerError) as ei:
            call()
        for bad in (DOC, PIECE, secret):
            assert bad not in str(ei.value)


def test_a_bad_location_or_key_is_refused(tmp_path):
    for bad in ("", "   "):
        with pytest.raises(LedgerError):
            open_read_store(bad)
        with pytest.raises(LedgerError):
            open_store(bad)
    s = DirectoryReadStore(tmp_path)
    for k in ("../x", "/etc/x", "a/../b", "..\\x", "a\\b"):
        with pytest.raises(LedgerError):
            s.get(k)
        with pytest.raises(LedgerError):
            s.list(k)
    assert s.list("nothing/") == []
    assert isinstance(open_read_store(f"file://{tmp_path}"), DirectoryReadStore)
    assert isinstance(open_store(str(tmp_path)), DirectoryStore)


def test_open_read_store_builds_an_s3_store(monkeypatch):
    import boto3
    seen = {}
    monkeypatch.setattr(boto3, "client", lambda svc, endpoint_url=None: seen.update(
        svc=svc, ep=endpoint_url) or object())
    monkeypatch.setenv("S3_ENDPOINT_URL", "")
    s = open_read_store("s3://bkt/some/prefix")
    assert isinstance(s, S3ReadStore) and s.bucket == "bkt" and s.prefix == "some/prefix"
    assert seen == {"svc": "s3", "ep": None}
    assert open_read_store("s3://bkt").prefix == rl.DEFAULT_PREFIX


# ---- the read side cannot write -------------------------------------------

def test_the_read_classes_have_no_write_method():
    for cls in (DirectoryReadStore, S3ReadStore, ReviewLedger):
        for name in ("put_new", "put", "delete", "copy", "write"):
            assert not hasattr(cls, name)
    for name in ("LedgerWriter", "DirectoryStore", "S3Store", "open_store"):
        assert not hasattr(rl, name)


# The write side lives in the standalone distribution; doc_tools.review_ledger.writer
# is only its shim. The ingest may import neither.
_WRITER_MODULES = ("doc_tools.review_ledger.writer", "doctools_review_ledger.writer")
_LEDGER_PACKAGES = ("doc_tools.review_ledger", "doctools_review_ledger")


def _imports_writer(tree, rel_pkg):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name.startswith(_WRITER_MODULES) for a in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level:
                base = rel_pkg[:len(rel_pkg) - node.level + 1]
                mod = ".".join(base + ([mod] if mod else []))
            if mod.startswith(_WRITER_MODULES):
                return True
            if mod in _LEDGER_PACKAGES and any(a.name == "writer" for a in node.names):
                return True
    return False


def test_nothing_but_the_tool_imports_the_writer():
    offenders = []
    files = [p for p in (ROOT / "doc_tools").rglob("*.py")
             if p != ROOT / "doc_tools/review_ledger/writer.py"]
    files += list((ROOT / "scripts").rglob("*.py"))
    files += [p for p in (ROOT / "tools").rglob("*.py") if p != ROOT / "tools/review_ledger.py"]
    for p in files:
        rel = p.relative_to(ROOT).with_suffix("")
        parts = list(rel.parts)
        pkg = parts[:-1] if parts[-1] != "__init__" else parts[:-1]
        if _imports_writer(ast.parse(p.read_text(encoding="utf-8")), pkg):
            offenders.append(str(rel))
    assert offenders == []
    tool = ast.parse((ROOT / "tools/review_ledger.py").read_text(encoding="utf-8"))
    assert _imports_writer(tool, [])


def test_the_detector_sees_each_import_form():
    for src, pkg in (("import doc_tools.review_ledger.writer", []),
                     ("from doc_tools.review_ledger.writer import X", []),
                     ("from doc_tools.review_ledger import writer", []),
                     ("from .writer import X", ["doc_tools", "review_ledger"]),
                     ("from . import writer", ["doc_tools", "review_ledger"]),
                     ("import doctools_review_ledger.writer", []),
                     ("from doctools_review_ledger.writer import X", []),
                     ("from doctools_review_ledger import writer", [])):
        assert _imports_writer(ast.parse(src), pkg), src
    assert not _imports_writer(ast.parse("from doc_tools.review_ledger import ReviewLedger"), [])


def test_the_distribution_imports_with_the_standard_library_alone():
    """No site-packages at all (-I -S), only the distribution's own src: a
    third-party import anywhere in it fails here (rev-a H1). And every module
    it loads is the standard library's or its own."""
    src = ROOT / "packages" / "review-ledger" / "src"
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(src)!r})\n"
        "import doctools_review_ledger, doctools_review_ledger.writer\n"
        "known = set(sys.stdlib_module_names) | set(sys.builtin_module_names)\n"
        "bad = sorted({m.split('.')[0] for m in sys.modules} - known\n"
        "             - {'__main__', 'doctools_review_ledger'})\n"
        "assert not bad, bad\n"
    )
    res = subprocess.run([sys.executable, "-I", "-S", "-c", code],
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stderr[-500:]


def test_the_doc_tools_shims_re_export_the_same_objects():
    import doctools_review_ledger as dist
    import doctools_review_ledger.writer as dist_w
    import doc_tools.review_ledger.writer as shim_w
    for name in rl.__all__:
        assert getattr(rl, name) is getattr(dist, name), name
    for name in shim_w.__all__:
        assert getattr(shim_w, name) is getattr(dist_w, name), name
    assert rl.ReviewLedger is dist.ReviewLedger
    assert shim_w.LedgerWriter is dist_w.LedgerWriter


# ---- apply_review ----------------------------------------------------------

def _row(piece, sha, required):
    return {"piece_id": piece, "text_sha256": sha, "review_required": required, "kind": "x"}


def test_apply_review_adds_status_only_to_rows_that_need_review():
    rows = [_row("p1", H_A, True), _row("p2", H_A, True), _row("p3", H_A, False)]
    snapshot = json.loads(json.dumps(rows))
    review = rl.DocumentReview([
        _entry(doc_id="p", piece_id="p1", text_sha256=H_A, status=APPROVED),
        _entry(doc_id="p", piece_id="p3", text_sha256=H_A, status=REJECTED),
        _entry(doc_id="p", piece_id="gone", text_sha256=H_A, status=REJECTED)])
    out, c = apply_review(rows, review)
    assert rows == snapshot                                  # input not mutated
    assert out[0]["review_status"] == APPROVED and out[0]["reviewer_role"] == ROLE
    assert out[0]["reviewed_at"] == "2026-12-01T09:30:00Z"
    assert out[1]["review_status"] == UNREVIEWED and out[1]["reviewer_role"] == ""
    assert out[2] == rows[2] and "review_status" not in out[2]
    assert c == {"review_required": 2, "approved": 1, "rejected": 0, "unreviewed": 1,
                 "entries_read": 3, "entries_ignored_structural": 1, "entries_unmatched": 1}


def test_a_withdrawn_entry_on_a_structural_piece_is_neither_ignored_nor_unmatched():
    rows = [_row("p3", H_A, False)]
    review = rl.DocumentReview([
        _entry(doc_id="p", piece_id="p3", text_sha256=H_A, status=REJECTED, seq=1),
        _entry(doc_id="p", piece_id="p3", text_sha256=H_A, status=UNREVIEWED, seq=2)])
    out, c = apply_review(rows, review)
    assert out == rows
    assert c["entries_read"] == 2 and c["entries_ignored_structural"] == 0
    assert c["entries_unmatched"] == 0


def test_apply_review_with_no_ledger_marks_everything_unreviewed():
    out, c = apply_review([_row("p1", H_A, True)], None)
    assert out[0]["review_status"] == UNREVIEWED
    assert c["unreviewed"] == 1 and c["entries_read"] == 0


# ---- the tool --------------------------------------------------------------

def _tool():
    spec = importlib.util.spec_from_file_location("review_ledger_tool",
                                                  ROOT / "tools/review_ledger.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_tool_sets_and_shows_without_printing_identifiers(ledger, capsys):
    t = _tool()
    base = ["--ledger", str(ledger), "--doc-id", DOC]
    assert t.main(["set", *base, "--piece-id", PIECE, "--text-sha256", H_A,
                   "--status", "approved", "--role", ROLE, "--reviewer-id", REVIEWER,
                   "--note", NOTE]) == 0
    out = capsys.readouterr().out
    assert out.startswith("recorded seq=1 status=approved type=- key=")
    assert t.main(["show", *base]) == 0
    out = capsys.readouterr().out
    lines = out.strip().splitlines()
    assert lines[-1] == "entries=1" and len(lines) == 2
    assert f" {H_A[:12]} approved - {ROLE} " in lines[0] and lines[0].endswith("seq=1")
    for bad in (DOC, PIECE, NOTE, REVIEWER):
        assert bad not in out


def test_the_tool_refuses_with_exit_2(ledger, capsys):
    t = _tool()
    args = ["set", "--ledger", str(ledger), "--doc-id", DOC, "--piece-id", PIECE,
            "--text-sha256", H_A, "--status", "unreviewed", "--role", ROLE,
            "--reviewer-id", REVIEWER]
    assert t.main(args) == 2
    assert capsys.readouterr().err.startswith("refused: ")


# ---- the ingest ------------------------------------------------------------

def _tree(path):
    return {str(p.relative_to(path)): p.read_bytes() for p in sorted(path.rglob("*")) if p.is_file()}


def _warning_row():
    plan = pi.plan_playbook(PROCEDURE, "playbooks", "https://git.example/x.git",
                            "runbooks/fix.md", "0" * 40, structure_scope="ops-internal")
    return plan, next(r for r in plan["structure"] if r["kind"] == "warning")


def _meta(res):
    return {k: getattr(v, "value", v) for k, v in res.metadata.items()}


def test_flag_off_never_opens_the_ledger(tmp_path, harness, monkeypatch):
    def boom(_loc):
        raise AssertionError("the ledger was opened with the flag off")
    monkeypatch.setattr(pi, "open_read_store", boom)
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PROCEDURE})
    res, _n = _run(_cfg(repo, review_ledger=str(tmp_path / "no-such-dir")))
    assert not [k for k in res.metadata if k.startswith(("review_", "structure_"))]


def test_flag_on_with_no_ledger_counts_zero_and_writes_nothing_more(tmp_path, harness):
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PROCEDURE})
    _off, n_off = _run(_cfg(repo))
    indexed_off = list(harness[0])
    harness[0].clear()
    on, n_on = _run(_cfg(repo, structure_enabled=True, access_scope="ops-internal"))
    assert n_on.writes() == n_off.writes() and harness[0] == indexed_off
    meta = _meta(on)
    assert meta["review_review_required"] == 0 and meta["review_approved"] == 0
    assert meta["review_entries_read"] == 0 and meta["review_entries_unmatched"] == 0


def test_an_entry_against_a_structural_piece_changes_nothing_and_is_counted(
        tmp_path, harness, ledger):
    plan0, warn = _warning_row()
    LedgerWriter(DirectoryStore(ledger), clock=_clock()).record(
        doc_id=plan0["doc_id"], piece_id=warn["piece_id"], text_sha256=warn["text_sha256"],
        status=REJECTED, reviewer_role=ROLE, reviewer_id=REVIEWER)
    ml = ReviewLedger(DirectoryReadStore(ledger))
    plan = pi.plan_playbook(PROCEDURE, "playbooks", "https://git.example/x.git",
                            "runbooks/fix.md", "0" * 40, structure_scope="ops-internal",
                            review_ledger=ml)
    row = next(r for r in plan["structure"] if r["kind"] == "warning")
    assert row == warn and "review_status" not in row
    assert plan["review"]["entries_ignored_structural"] == 1
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PROCEDURE})
    res, _n = _run(_cfg(repo, structure_enabled=True, access_scope="ops-internal",
                        review_ledger=str(ledger)))
    assert _meta(res)["review_entries_read"] == 1


def test_a_malformed_entry_fails_that_file_without_quoting_the_piece(
        tmp_path, harness, ledger, monkeypatch):
    plan0, warn = _warning_row()
    bad = ledger / document_prefix(plan0["doc_id"]) / "x" / "y" / "000001.json"
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b"{not json")
    logged = []
    monkeypatch.setattr(pi.logger, "error", lambda m, *a, **k: logged.append(str(m)))
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PROCEDURE})
    with pytest.raises(pi.PlaybookIngestError) as ei:
        _run(_cfg(repo, structure_enabled=True, access_scope="ops-internal",
                  review_ledger=str(ledger)))
    assert "1 failed" in str(ei.value)
    assert logged == ["playbook file failed: runbooks/fix.md: LedgerError"]
    assert warn["piece_id"] not in " ".join(logged) + str(ei.value)


def test_the_ingest_only_reads_the_ledger(tmp_path, harness, ledger):
    plan0, warn = _warning_row()
    w = LedgerWriter(DirectoryStore(ledger), clock=_clock())
    w.record(doc_id=plan0["doc_id"], piece_id=warn["piece_id"],
             text_sha256=warn["text_sha256"], status=APPROVED, reviewer_role=ROLE, reviewer_id=REVIEWER)
    before = _tree(ledger)
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PROCEDURE})
    _run(_cfg(repo, structure_enabled=True, access_scope="ops-internal",
              review_ledger=str(ledger)))
    assert _tree(ledger) == before


# ---- schema 2: who decided, and the type of a proposed warning --------------

def test_an_entry_records_who_decided(writer, ledger):
    e = _rec(writer)
    assert e.reviewer_id == REVIEWER and e.schema == "review-ledger-entry/2"
    (path,) = ledger.rglob("*.json")
    body = json.loads(path.read_bytes())
    assert body["schema"] == "review-ledger-entry/2" and body["reviewer_id"] == REVIEWER
    # no type was given, so no type key is written
    assert "suggested_type" not in body and "chosen_type" not in body
    assert _review(ledger).entries[0] == e


def test_the_writer_cannot_be_called_without_a_reviewer_id(writer):
    with pytest.raises(TypeError):
        writer.record(doc_id=DOC, piece_id=PIECE, text_sha256=H_A, status=APPROVED,
                      reviewer_role=ROLE)


@pytest.mark.parametrize("rid", ["", "   ", " user-0042", "user-0042 ", "a\nb", "a\rb",
                                 "x" * 201, None, 7])
def test_a_bad_reviewer_id_is_refused_and_nothing_is_written(writer, ledger, rid):
    with pytest.raises(LedgerError):
        writer.record(doc_id=DOC, piece_id=PIECE, text_sha256=H_A, status=APPROVED,
                      reviewer_role=ROLE, reviewer_id=rid)
    assert not list(ledger.rglob("*.json"))


def test_a_reviewer_id_of_200_characters_is_kept(writer, ledger):
    writer.record(doc_id=DOC, piece_id=PIECE, text_sha256=H_A, status=APPROVED,
                  reviewer_role=ROLE, reviewer_id="x" * 200)
    assert len(_review(ledger).entries[0].reviewer_id) == 200


def test_a_refusal_never_quotes_the_reviewer_id(writer):
    with pytest.raises(LedgerError) as err:
        writer.record(doc_id=DOC, piece_id=PIECE, text_sha256=H_A, status=APPROVED,
                      reviewer_role=ROLE, reviewer_id=" user-0042")
    assert "user-0042" not in str(err.value)


def test_approving_a_proposed_warning_records_the_suggested_and_the_chosen_type(
        writer, ledger):
    e = _rec(writer, suggested_type="warning", chosen_type="caution")
    assert (e.suggested_type, e.chosen_type) == ("warning", "caution")
    (path,) = ledger.rglob("*.json")
    body = json.loads(path.read_bytes())
    assert body["suggested_type"] == "warning" and body["chosen_type"] == "caution"
    st = _review(ledger).status(PIECE, H_A)
    assert st.status == APPROVED and st.chosen_type == "caution"


@pytest.mark.parametrize("suggested", ["warning", "caution", "note", "untyped"])
@pytest.mark.parametrize("chosen", ["warning", "caution", "note"])
def test_any_suggested_type_may_be_approved_as_any_of_the_three(writer, suggested, chosen):
    assert _rec(writer, suggested_type=suggested, chosen_type=chosen).chosen_type == chosen


@pytest.mark.parametrize("kw", [
    dict(suggested_type="warning"),                                  # approved, no choice
    dict(suggested_type="warning", chosen_type="untyped"),           # not one of the three
    dict(suggested_type="warning", chosen_type="danger"),
    dict(suggested_type="danger", chosen_type="warning"),            # unknown suggestion
    dict(chosen_type="warning"),                                     # not a proposed warning
    dict(suggested_type="warning", chosen_type="Warning"),           # case is not folded
    dict(suggested_type=None, chosen_type="warning"),
    dict(suggested_type="warning", chosen_type=3),
])
def test_a_type_that_breaks_a_rule_is_refused_and_nothing_is_written(writer, ledger, kw):
    with pytest.raises(LedgerError):
        _rec(writer, **kw)
    assert not list(ledger.rglob("*.json"))


@pytest.mark.parametrize("status", [REJECTED, UNREVIEWED])
def test_a_rejection_or_a_withdrawal_takes_no_chosen_type(writer, ledger, status):
    _rec(writer, suggested_type="warning", chosen_type="warning")
    with pytest.raises(LedgerError, match="chosen_type"):
        _rec(writer, status=status, suggested_type="warning", chosen_type="warning")
    assert len(_review(ledger)) == 1
    e = _rec(writer, status=status, suggested_type="warning")
    assert e.seq == 2 and e.chosen_type == "" and e.suggested_type == "warning"
    assert _review(ledger).status(PIECE, H_A).chosen_type == ""


def test_a_later_verdict_may_change_the_type_and_the_latest_wins(writer, ledger):
    _rec(writer, suggested_type="warning", chosen_type="warning")
    e = _rec(writer, suggested_type="warning", chosen_type="note")
    assert e.seq == 2
    review = _review(ledger)
    # append-only: the first decision is still there, unchanged
    assert [(x.seq, x.status, x.chosen_type) for x in sorted(review.entries, key=lambda x: x.seq)] \
        == [(1, APPROVED, "warning"), (2, APPROVED, "note")]
    assert review.status(PIECE, H_A).chosen_type == "note"
    assert len(list(ledger.rglob("*.json"))) == 2


def test_repeating_both_the_status_and_the_type_is_refused(writer, ledger):
    _rec(writer, suggested_type="warning", chosen_type="note")
    with pytest.raises(LedgerError, match="already approved"):
        _rec(writer, suggested_type="warning", chosen_type="note")
    assert len(_review(ledger)) == 1


def test_a_different_reviewer_repeating_the_same_verdict_is_still_a_repeat(writer, ledger):
    _rec(writer)
    with pytest.raises(LedgerError, match="already approved"):
        writer.record(doc_id=DOC, piece_id=PIECE, text_sha256=H_A, status=APPROVED,
                      reviewer_role=ROLE, reviewer_id="user-0077")
    assert len(_review(ledger)) == 1


def test_the_type_may_change_after_a_rejection_in_between(writer, ledger):
    _rec(writer, suggested_type="caution", chosen_type="caution")
    _rec(writer, status=REJECTED, suggested_type="caution")
    _rec(writer, suggested_type="caution", chosen_type="warning")
    st = _review(ledger).status(PIECE, H_A)
    assert (st.status, st.chosen_type) == (APPROVED, "warning")


# ---- schema 1 entries, written before the reviewer id existed ---------------

def _raw1(**kw):
    return _raw(**{"schema": "review-ledger-entry/1", "reviewer_id": ..., **kw})


def _put(ledger, raw, key=None):
    path = ledger / (key or GOOD_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(raw).encode())


def test_a_schema_1_entry_is_still_read(ledger):
    _put(ledger, _raw1())
    review = _review(ledger)
    (e,) = review.entries
    assert e.schema == "review-ledger-entry/1"
    assert (e.reviewer_id, e.suggested_type, e.chosen_type) == ("", "", "")
    assert review.status(PIECE, H_A) == rl.Status(APPROVED, ROLE, "2026-12-01T09:30:00Z", "")
    # and it is written back as it was read: no key it never had
    assert "reviewer_id" not in json.loads(e.to_json())


@pytest.mark.parametrize("extra", [{"reviewer_id": "user-0042"}, {"suggested_type": "warning"},
                                   {"chosen_type": "warning"}])
def test_a_schema_1_entry_with_a_schema_2_field_fails_the_document(ledger, extra):
    _put(ledger, _raw1(**extra))
    with pytest.raises(LedgerError, match="unknown key"):
        _review(ledger)


def test_a_later_verdict_follows_a_schema_1_entry(ledger):
    _put(ledger, _raw1())
    w = LedgerWriter(DirectoryStore(ledger), clock=_clock(2))
    with pytest.raises(LedgerError, match="already approved"):
        _rec(w)
    e = _rec(w, status=REJECTED)
    assert e.seq == 2 and e.schema == "review-ledger-entry/2"
    assert _review(ledger).status(PIECE, H_A).status == REJECTED


@pytest.mark.parametrize("raw", [
    _raw(reviewer_id=...),                                   # /2 without who
    _raw(reviewer_id=""),
    _raw(reviewer_id=7),
    _raw(suggested_type=""),                                 # empty: leave it out
    _raw(suggested_type="warning", chosen_type=""),
    _raw(suggested_type="warning"),                          # approved, no choice
    _raw(chosen_type="warning"),                             # no suggestion
    _raw(suggested_type="warning", chosen_type="danger"),
    _raw(status=REJECTED, suggested_type="warning", chosen_type="warning"),
    _raw(suggested_type=["warning"], chosen_type="warning"),
    _raw(schema="review-ledger-entry/3"),
])
def test_a_malformed_schema_2_entry_fails_the_document(ledger, raw):
    _put(ledger, raw)
    with pytest.raises(LedgerError) as err:
        _review(ledger)
    for value in (DOC, PIECE, REVIEWER):
        assert value not in str(err.value)


# ---- the tool and the rows --------------------------------------------------

def test_the_tool_records_a_type_and_shows_it_but_never_the_reviewer(ledger, capsys):
    t = _tool()
    base = ["--ledger", str(ledger), "--doc-id", DOC]
    one = ["set", *base, "--piece-id", PIECE, "--text-sha256", H_A, "--status", "approved",
           "--role", ROLE, "--reviewer-id", REVIEWER, "--suggested-type", "warning"]
    assert t.main([*one, "--chosen-type", "caution"]) == 0
    assert "type=caution" in capsys.readouterr().out
    assert t.main([*one, "--chosen-type", "note"]) == 0          # a later, different type
    assert t.main([*one, "--chosen-type", "note"]) == 2          # the same again
    assert t.main(one) == 2                                      # approved with no choice
    capsys.readouterr()
    assert t.main(["show", *base]) == 0
    out = capsys.readouterr().out
    assert f" {H_A[:12]} approved note {ROLE} " in out and "seq=2" in out
    assert out.strip().endswith("entries=2")
    assert REVIEWER not in out


def test_the_tool_needs_a_reviewer_id(ledger):
    t = _tool()
    with pytest.raises(SystemExit):
        t.main(["set", "--ledger", str(ledger), "--doc-id", DOC, "--piece-id", PIECE,
                "--text-sha256", H_A, "--status", "approved", "--role", ROLE])
    assert not list(ledger.rglob("*.json"))


def test_a_row_carries_the_chosen_type_and_never_the_reviewer(writer, ledger):
    _rec(writer, suggested_type="warning", chosen_type="caution")
    rows = [{"piece_id": PIECE, "text_sha256": H_A, "review_required": True},
            {"piece_id": PIECE + "x", "text_sha256": H_B, "review_required": True},
            {"piece_id": PIECE + "y", "text_sha256": H_B, "review_required": False}]
    out, counts = apply_review(rows, _review(ledger))
    assert out[0]["review_status"] == APPROVED and out[0]["review_chosen_type"] == "caution"
    assert out[1]["review_status"] == UNREVIEWED and out[1]["review_chosen_type"] == ""
    assert "review_chosen_type" not in out[2]
    assert counts["approved"] == 1 and counts["unreviewed"] == 1
    for row in out:
        assert "reviewer_id" not in row and REVIEWER not in json.dumps(row)


@pytest.mark.parametrize("extra", [{"reviewer_id": "user-0042"}, {"suggested_type": "warning"},
                                   {"chosen_type": "warning"}])
def test_an_entry_built_as_schema_1_may_hold_no_schema_2_value(extra):
    # parse_entry refuses the key first; this is the same rule for an Entry
    # built in code, so a schema 1 entry can never be written with one.
    rl.validate(_entry(schema="review-ledger-entry/1", reviewer_id=""))
    with pytest.raises(LedgerError, match="schema 1"):
        rl.validate(_entry(**{"schema": "review-ledger-entry/1", "reviewer_id": "", **extra}))


@pytest.mark.parametrize("schema", ["review-ledger-entry/3", "other/1", ""])
def test_an_entry_built_with_an_unknown_schema_is_refused_by_validate(schema):
    # The reader has its own schema check. This is the one in validate, which
    # the writer calls before it writes: an Entry built in code, never read.
    with pytest.raises(LedgerError, match="schema differs"):
        rl.validate(_entry(schema=schema))
