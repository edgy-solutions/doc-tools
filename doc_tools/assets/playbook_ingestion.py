"""Delivers markdown playbooks from a git repository (contract:
``docs/contracts/playbook-kind.md`` section 2).

A dedicated, small asset rather than a route through ``_build_knowledge_graph_impl``:
that body reads text from an S3 ``text.json`` (with a mock fallback), prefixes each
element with ``[Type] ``, mints page-keyed chunk ids and never sets the ``source`` /
``path`` citation properties. This asset clones, scans, chunks the RAW markdown,
and writes the tiers directly with the existing pieces.

RE-INGEST WIPE IS FROZEN. This asset never deletes anything. A file whose stored
CONTENT HASH differs from the file just cloned is SKIPPED with a warning (its
edited content would have new content-hashed chunk ids, leaving the old tiers
behind); replacing a document is a separate, ruled change. The comparison is per
file, not the repo revision: a new commit elsewhere in the repo must not strand
every unchanged playbook. An unchanged file is rewritten and its revision moved.

What is stored, under which scope and page, and whether the structure, piece
and page switches are on, is declared by the deployment (saf, 2027-01-02):
each is read from the environment when the asset runs, and none is a config
field, so a run config that names one is refused at launch. Only the token's
user name stays config: it changes who signs in, not what is stored.

A playbook is a regular file. A link is skipped and counted by reason, never
read, wherever it points: the text it would deliver lives in another file.
"""
import base64
import hashlib
import os
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Optional

import yaml
from dagster import (
    AssetSelection, Config, MaterializeResult, asset,
    define_asset_job, get_dagster_logger,
)

from doc_tools.assets.semantic_assets import (
    MissingVectorError, _ensure_weaviate_collection, _index_chunk,
)
from doc_tools.plugins.playbook import PlaybookPlugin
from doc_tools.review_ledger import (
    LedgerError, ReviewLedger, apply_review, open_read_store,
)
from doc_tools.utils import content_kind
from doc_tools.utils.dagster_resources import Neo4jResource, WeaviateResource
from doc_tools.utils.md_chunks import (
    MarkdownChunkError, UnclosedCommentError, chunk_markdown, front_matter_lines,
    normalise_newlines, playbook_doc_id,
)
from doc_tools.utils.md_structure import (
    ConservationError, counts_by_kind, extract_structure, page_iri_ok, stamp,
)
from doc_tools.utils.piece_writer import (
    PieceWriteError, PiecesExistError, write_new_document,
)

logger = get_dagster_logger()

URL_ENV = "PLAYBOOK_GIT_REPO_URL"
BRANCH_ENV = "PLAYBOOK_GIT_BRANCH"
SSL_VERIFY_ENV = "PLAYBOOK_GIT_SSL_VERIFY"
PATH_ENV = "PLAYBOOK_PATH_IN_REPO"
SCOPE_ENV = "PLAYBOOK_ACCESS_SCOPE"
LEDGER_ENV = "PLAYBOOK_REVIEW_LEDGER"
COLLECTION_ENV = "PLAYBOOK_VECTOR_COLLECTION_NAME"
NAMESPACE_ENV = "PLAYBOOK_PAGE_IRI_NAMESPACE"
STRUCTURE_ENV = "PLAYBOOK_STRUCTURE_ENABLED"
PIECE_WRITER_ENV = "PLAYBOOK_PIECE_WRITER_ENABLED"
PAGE_IRI_ENV = "PLAYBOOK_PAGE_IRI_ENABLED"
TOKEN_ENV = "PLAYBOOK_GIT_TOKEN"
DEFAULT_BRANCH = "main"
DEFAULT_COLLECTION = "DocumentChunk"

# Set by the deployment, never by whoever launches a run (saf, 2027-01-02):
# read from the environment at run time, and no config field carries them.
DEPLOYMENT_DECLARED = {
    "git_repo_url": URL_ENV,
    # Unset or empty: DEFAULT_BRANCH.
    "git_branch": BRANCH_ENV,
    # Off only for an exact ``false``; see ssl_verified.
    "git_ssl_verify": SSL_VERIFY_ENV,
    # Unset or empty: the repository root.
    "playbook_path_in_repo": PATH_ENV,
    # The declared access scope of this repository. Never inferred. Required
    # when structure is on: a source with no declared scope is refused.
    "access_scope": SCOPE_ENV,
    # A location the ingest READS (s3://bucket/prefix or a directory). It
    # decides which review marks a piece is read against. Empty means no
    # ledger, and then every piece that needs review is unreviewed.
    "review_ledger": LEDGER_ENV,
    # The collection the chunk rows land in, and so who searches them. Unset
    # or empty: DEFAULT_COLLECTION.
    "vector_collection_name": COLLECTION_ENV,
    # The full IRI that ``docs:`` stands for, exactly as the page grants are
    # keyed. Required when page IRIs are on; never defaulted in code.
    "page_iri_namespace": NAMESPACE_ENV,
}

# The switches, also the deployment's. Each is on only for ``true`` (trimmed,
# any case); anything else, or nothing, leaves it off.
SWITCHES = {
    # Rules-based structure (docs/contracts/playbook-structure.md). When on,
    # each file's procedures, steps, marked warnings and glossary terms are
    # extracted and conservation-checked, and a file that fails a check
    # fails. The pieces are stored only when the piece writer is on too; with
    # it off the switch changes which files pass, and the counts.
    "structure_enabled": STRUCTURE_ENV,
    # The piece writer (doc_tools/utils/piece_writer.py). Needs structure on.
    # When on, each written file's pieces are stored, create-only: a document
    # that already has pieces is skipped and counted, never replaced. The old
    # Playbook/Section/Chunk tiers are not touched.
    "piece_writer_enabled": PIECE_WRITER_ENV,
    # Documentation pages (saf, 2027-01-01). Needs structure on. When on,
    # every file must declare ``iri: docs:<name>`` in its YAML front matter,
    # and a file that does not FAILS: a page's pieces are never stored
    # without their page. Each piece then carries ``page_iri``, the namespace
    # followed by ``<name>``, which is what the reader asks ``can_read``
    # about. ``access_scope`` is still required and is still a label that
    # admits nobody. No reader list is copied. One name names one page: two
    # files of one run that declare the same name both FAIL (``shared``),
    # and the piece writer refuses a page whose name another document's
    # pieces already hold (``page_iri_taken``).
    "page_iri_enabled": PAGE_IRI_ENV,
}

# Why an entry under the playbook folder was skipped without being read.
SKIP_LINK = "link"                      # a link whose target is inside the folder
SKIP_OUTSIDE = "outside_folder"         # a link whose target is not, or that
                                        # never resolves (a loop)
SKIP_NOT_A_FILE = "not_a_regular_file"  # an entry with a playbook suffix that
                                        # is not a file, such as a folder
SKIP_REASONS = (SKIP_LINK, SKIP_OUTSIDE, SKIP_NOT_A_FILE)
REVIEW_KEYS = ("review_required", "approved", "rejected", "unreviewed", "entries_read",
               "entries_ignored_structural", "entries_unmatched")


class PlaybookIngestError(RuntimeError):
    """A playbook file that cannot be delivered. Names the path, never content."""


class PlaybookIngestionConfig(Config):
    # NOT HERE: the repository, the branch, TLS verification, the playbook
    # folder, the access scope, the review ledger, the vector collection, the
    # page IRI namespace (DEPLOYMENT_DECLARED) and the three switches
    # (SWITCHES). Dagster refuses a run config that names a field the class
    # does not have, at launch.
    # NO token field. A Config default is part of the job's config schema, so
    # a token read here at import would be published with it. The token is
    # read from the environment at clone time and nowhere else.
    git_token_username: str = os.getenv("PLAYBOOK_GIT_TOKEN_USERNAME", "x-access-token")


def from_deployment(field: str) -> str:
    """One of the deployment declarations, read now from the environment."""
    return os.environ.get(DEPLOYMENT_DECLARED[field], "").strip()


def switched_on(field: str) -> bool:
    """One of the three switches, read now from the environment."""
    return os.environ.get(SWITCHES[field], "").strip().lower() == "true"


def ssl_verified() -> bool:
    """TLS verification is on unless the deployment sets exactly ``false``.

    Any other value, or none, keeps it on: a misspelling never turns it off."""
    return from_deployment("git_ssl_verify").lower() != "false"


def clone_settings(config) -> SimpleNamespace:
    """What ``clone_playbook_repo`` reads: the deployment's, and the token's user name."""
    return SimpleNamespace(
        git_repo_url=from_deployment("git_repo_url"),
        git_branch=from_deployment("git_branch") or DEFAULT_BRANCH,
        git_token_username=config.git_token_username,
        git_ssl_verify=ssl_verified())


#: The only prefix a page may declare its IRI in.
PAGE_IRI_PREFIX = "docs:"


class PageIriError(PlaybookIngestError):
    """A page's IRI could not be read, or is not its own. ``check`` names why;
    nothing is quoted."""

    def __init__(self, repo_path: str, check: str):
        self.check = check
        if check == SHARED:
            super().__init__(f"{repo_path}: page IRI declared by another file too ({check})")
        else:
            super().__init__(f"{repo_path}: no page IRI ({check})")


#: The check a file fails when another file of the same run declares its name.
SHARED = "shared"


def shared_page_iris(declared) -> set:
    """The page IRIs that more than one file declares (saf, 2027-01-01).

    ``declared`` is the IRI each file declares, one entry per file. One name
    names one page, and file order is no claim to it, so every file that
    declares one of these is refused, not all but the first. IRIs are
    compared as exact strings, after ``docs:`` is expanded.
    """
    seen, shared = set(), set()
    for iri in declared:
        (shared if iri in seen else seen).add(iri)
    return shared


def read_page_iri(text: str, namespace: str, repo_path: str = "") -> str:
    """The page's own IRI, from ``iri: docs:<name>`` in its YAML front matter.

    Refused (``PageIriError``) when the file has no front matter, the front
    matter is not a YAML mapping, ``iri`` is missing or not in ``docs:``, the
    name is empty, or the IRI fails ``page_iri_ok``. Only ``docs:`` is
    expanded, as the page corpus generator allows no other prefix.
    """
    lines = normalise_newlines(text).split("\n")
    count = front_matter_lines(lines)
    if count == 0:
        raise PageIriError(repo_path, "no_front_matter")
    try:
        meta = yaml.safe_load("\n".join(lines[1:count - 1]))
    except yaml.YAMLError:
        raise PageIriError(repo_path, "front_matter_unreadable") from None
    value = meta.get("iri") if isinstance(meta, dict) else None
    if not isinstance(value, str) or not value.startswith(PAGE_IRI_PREFIX):
        raise PageIriError(repo_path, "iri")
    name = value[len(PAGE_IRI_PREFIX):]
    iri = namespace + name
    if not name or not page_iri_ok(iri):
        raise PageIriError(repo_path, "iri")
    return iri


def repo_name_from_url(url: str) -> str:
    # A local path on Windows is written with backslashes. A git URL never
    # holds one, so this changes no name a URL gives.
    return url.replace("\\", "/").split("/")[-1].replace(".git", "")


def _row():
    return content_kind.KIND_MAPPING["playbook"]


def clone_playbook_repo(config, dest: str) -> str:
    """Clone ``config`` into ``dest`` and return the full HEAD sha."""
    if not config.git_repo_url:
        raise ValueError(f"git_repo_url is empty: set {URL_ENV} or the run config")
    git_cmd = ["git"]
    env = dict(os.environ)
    token = os.environ.get(TOKEN_ENV, "")
    secrets = []
    if token:
        userpass = f"{config.git_token_username}:{token}"
        auth = base64.b64encode(userpass.encode()).decode()
        secrets = [auth, token]
        # Through git's environment config, not argv: a command line is
        # readable by any process on the host.
        env.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraHeader",
                    "GIT_CONFIG_VALUE_0": f"Authorization: Basic {auth}"})
    if not config.git_ssl_verify:
        git_cmd.extend(["-c", "http.sslVerify=false"])
    git_cmd.extend(["clone", "-b", config.git_branch, "--single-branch",
                    config.git_repo_url, dest])
    try:
        subprocess.run(git_cmd, check=True, capture_output=True, text=True, env=env)
        head = subprocess.run(["git", "-C", dest, "rev-parse", "HEAD"],
                              check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as e:
        stderr = str(e.stderr or "")
        for secret in secrets:
            stderr = stderr.replace(secret, "<redacted>")
        logger.error(f"git clone failed: {stderr}")
        raise RuntimeError("git clone failed (see logs)") from None
    return head.stdout.strip()


def scan_playbooks(root, path_in_repo: str, suffixes):
    """The playbooks under ``path_in_repo``, and the entries skipped unread.

    Returns ``(files, skipped)``: the sorted repo-relative POSIX paths of the
    regular files with a wanted suffix anywhere under the folder, and
    ``{repo path: reason}`` (SKIP_REASONS) for every link under it and every
    entry with a wanted suffix that is not a regular file. A link is never
    followed, to read it or to look inside it. The folder itself must lie
    inside the repository, with no link on the way; empty is the root."""
    root_p = Path(root).resolve()
    parts = PurePosixPath(path_in_repo or "").parts
    if PurePosixPath(path_in_repo or "").is_absolute() or ".." in parts:
        raise ValueError("playbook_path_in_repo escapes the repository root")
    base = root_p.joinpath(*parts)
    try:
        through_a_link = base.resolve() != base
    except (OSError, RuntimeError):     # a link loop: it resolves nowhere
        through_a_link = True
    if through_a_link:
        raise ValueError("playbook_path_in_repo must name a folder inside the "
                         "repository, and reach it through no link")
    if not base.is_dir():
        raise FileNotFoundError(f"playbook_path_in_repo {path_in_repo!r} is not a directory in the clone")
    wanted = tuple(suffixes)
    found, skipped = [], {}
    for p in base.rglob("*"):     # rglob does not descend into a linked folder
        rel_parts = p.relative_to(root_p).parts
        if ".git" in rel_parts:
            continue
        rel = PurePosixPath(*rel_parts).as_posix()
        if p.is_symlink():
            try:
                target = p.resolve()
                inside = base in target.parents
            except (OSError, RuntimeError):   # a link loop: it resolves nowhere
                inside = False
            skipped[rel] = SKIP_LINK if inside else SKIP_OUTSIDE
        elif p.suffix not in wanted:
            continue
        elif not p.is_file():
            skipped[rel] = SKIP_NOT_A_FILE
        else:
            found.append(rel)
    return sorted(found), skipped


def plan_playbook(text: str, repo_name: str, repo_url: str, repo_path: str,
                  revision: str, structure_scope: Optional[str] = None,
                  review_ledger: Optional[ReviewLedger] = None,
                  page_iri_namespace: Optional[str] = None) -> dict:
    """Chunk and outline one RAW markdown file; seal chunk ids; build the cypher.

    ``structure_scope`` is None when the structure flag is off, and then the
    plan is exactly what it was before the flag existed. Given a scope, the
    plan also carries ``structure``: the rule-found pieces, conservation-checked
    and stamped. They are planned, not written. ``review_ledger`` is read for
    the document, only when a scope is given; ``plan["review"]`` carries counts.
    ``page_iri_namespace`` is given only when page IRIs are on, and then every
    stamped row carries the page's IRI, or the file is refused.
    """
    row = _row()
    doc_id = playbook_doc_id(repo_name, repo_path)
    content_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    chunks = chunk_markdown(text, doc_id, source=repo_url, path=repo_path)
    plugin = PlaybookPlugin(row.domain_type)
    plugin.process_fulltext(text, doc_id)
    outline = plugin._outline
    if outline is None:
        raise PlaybookIngestError(f"{repo_path}: the playbook pass produced no outline")
    outline_ids = {s.chunk_id for s in outline.sections if s.chunk_id}
    chunk_ids = {c["chunk_id"] for c in chunks}
    if outline_ids != chunk_ids:
        raise PlaybookIngestError(
            f"{repo_path}: outline chunk ids and chunker chunk ids disagree "
            f"({len(outline_ids)} vs {len(chunk_ids)})")
    label = plugin.domain_label
    stem = PurePosixPath(repo_path).stem
    cypher = [{
        "query": f"""
        MERGE (d:Playbook:{label} {{id: $doc_id}})
        SET d.title = $title, d.source = $source, d.path = $path,
            d.revision = $revision, d.content_sha256 = $content_sha,
            d.domain = $domain
        """,
        "params": {"doc_id": doc_id, "title": stem, "source": repo_url,
                   "path": repo_path, "revision": revision,
                   "content_sha": content_sha, "domain": row.domain_type},
    }]
    for c in chunks:
        cypher.append({
            "query": f"""
            MERGE (c:Chunk:{label} {{id: $chunk_id}})
            SET c.doc_id = $doc_id, c.source = $source, c.path = $path
            """,
            "params": {"chunk_id": c["chunk_id"], "doc_id": doc_id,
                       "source": repo_url, "path": repo_path},
        })
    graph, _ = plugin.to_graph_queries([], None, doc_id=doc_id)
    cypher.extend(graph)
    plan = {"doc_id": doc_id, "path": repo_path, "source": repo_url,
            "revision": revision, "content_sha256": content_sha,
            "chunks": chunks, "cypher": cypher}
    if structure_scope is not None:
        page_iri = (None if page_iri_namespace is None
                    else read_page_iri(text, page_iri_namespace, repo_path))
        pieces = extract_structure(text, doc_id, title=stem)
        plan["structure"] = stamp(pieces, doc_id=doc_id, source=repo_url,
                                  path=repo_path, revision=revision,
                                  access_scope=structure_scope, page_iri=page_iri)
        rows, review_counts = apply_review(
            plan["structure"], review_ledger.for_document(doc_id) if review_ledger else None)
        plan["structure"], plan["review"] = rows, review_counts
        plan["domain"], plan["domain_label"] = row.domain_type, label
    return plan


def _stored_content_sha(neo4j_client, doc_id: str):
    """(exists, content_sha256) of an existing Playbook node."""
    rows = neo4j_client.execute_query(
        "MATCH (d:Playbook {id: $doc_id}) RETURN d.content_sha256 AS content_sha256",
        {"doc_id": doc_id})
    rows = list(rows or [])
    if not rows:
        return False, None
    return True, rows[0].get("content_sha256")


#: The checks whose log line names the file by a hash (saf, 2027-01-02): a
#: refusal over a page name says neither the page nor the file in clear.
NAME_REFUSALS = (SHARED, "page_iri_taken", "page_iri_lookup")


def _named_in_log(repo_path: str, checks) -> str:
    """The file as a log line names it: its path, or for a name refusal a hash."""
    if any(c in NAME_REFUSALS for c in checks):
        return "path sha256:" + hashlib.sha256(repo_path.encode("utf-8")).hexdigest()[:8]
    return repo_path


@asset(group_name="playbook_ingestion")
def ingest_playbook_repo(context, config: PlaybookIngestionConfig,
                         neo4j: Neo4jResource, weaviate: WeaviateResource) -> MaterializeResult:
    """Clone a playbook repo and write each markdown file as Playbook/Section/Chunk
    nodes plus Weaviate chunk objects, citing repo + path + heading."""
    clone = clone_settings(config)
    if not clone.git_repo_url:
        raise ValueError(f"no repository is declared: the deployment sets {URL_ENV}")
    structure_on = switched_on("structure_enabled")
    writer_on = switched_on("piece_writer_enabled")
    page_iri_on = switched_on("page_iri_enabled")
    collection = from_deployment("vector_collection_name") or DEFAULT_COLLECTION
    row = _row()
    repo_name = repo_name_from_url(clone.git_repo_url)
    counts = dict(documents_written=0, chunks_indexed=0, skipped_changed=0, failed=0)
    structure_scope = None
    structure_counts: dict = {}
    review_counts: dict = {}
    ledger = None
    pieces = dict(pieces_written=0, piece_vector_rows=0, pieces_skipped_existing=0)
    if writer_on and not structure_on:
        raise PlaybookIngestError(
            "the piece writer is on and structure is off; the writer stores "
            "structure pieces, so it needs structure on")
    if structure_on:
        structure_scope = from_deployment("access_scope")
        if not structure_scope:
            raise PlaybookIngestError(
                "structure is enabled and no access scope is declared; a source "
                "with no declared scope is refused, not ingested as open")
        review_ledger = from_deployment("review_ledger")
        if review_ledger:
            ledger = ReviewLedger(open_read_store(review_ledger))
    page_iri_namespace = None
    if page_iri_on:
        if not structure_on:
            raise PlaybookIngestError(
                "page IRIs are on and structure is off; a page IRI is stamped on "
                "structure pieces, so it needs structure on")
        page_iri_namespace = from_deployment("page_iri_namespace")
        if not page_iri_namespace or not page_iri_ok(page_iri_namespace):
            raise PlaybookIngestError(
                "page IRIs are on and no usable namespace is declared; a page "
                "IRI is never guessed")

    neo4j_client = neo4j.get_client()
    weaviate_client = weaviate.get_client()
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            revision = clone_playbook_repo(clone, tmpdir)
            files, skipped = scan_playbooks(tmpdir, from_deployment("playbook_path_in_repo"),
                                            row.file_suffixes)
            for repo_path, reason in sorted(skipped.items()):
                logger.warning(f"{repo_path}: not a playbook, skipped unread ({reason})")
            if not files:
                raise PlaybookIngestError("no playbook files matched the scan (an empty scan is not success)")
            _ensure_weaviate_collection(weaviate_client, collection)
            declared = {}
            if page_iri_namespace is not None:
                # Every file's name is read before any is written, so both
                # files that share one are refused. A file whose name cannot
                # be read fails in its own turn below.
                for repo_path in files:
                    try:
                        declared[repo_path] = read_page_iri(
                            (Path(tmpdir) / repo_path).read_text(encoding="utf-8"),
                            page_iri_namespace, repo_path)
                    except (PageIriError, UnicodeDecodeError):
                        pass
            shared = shared_page_iris(declared.values())
            for repo_path in files:
                try:
                    if declared.get(repo_path) in shared:
                        raise PageIriError(repo_path, SHARED)
                    text = (Path(tmpdir) / repo_path).read_text(encoding="utf-8")
                    plan = plan_playbook(text, repo_name, clone.git_repo_url, repo_path,
                                         revision, structure_scope=structure_scope,
                                         review_ledger=ledger,
                                         page_iri_namespace=page_iri_namespace)
                except (PlaybookIngestError, MarkdownChunkError, UnicodeDecodeError,
                        LedgerError) as e:
                    counts["failed"] += 1
                    # Only the type is logged, because a message can quote the
                    # document. A line number quotes nothing, so it is added.
                    where = f" at line {e.line}" if isinstance(e, UnclosedCommentError) else ""
                    if isinstance(e, ConservationError):
                        # Check names only: no count, no line, no text.
                        where = f" ({', '.join(e.checks)})"
                    named = repo_path
                    if isinstance(e, PageIriError):
                        where = f" ({e.check})"
                        named = _named_in_log(repo_path, [e.check])
                    logger.error(f"playbook file failed: {named}: {type(e).__name__}{where}")
                    continue
                exists, stored = _stored_content_sha(neo4j_client, plan["doc_id"])
                if exists and stored != plan["content_sha256"]:
                    # A node with no stored hash is treated as changed: unknown
                    # content is never overwritten in place.
                    counts["skipped_changed"] += 1
                    logger.warning(f"{repo_path}: stored content differs; skipped "
                                   "(re-ingest wipe is frozen, this asset never deletes)")
                    continue
                # A chunk with no vector cannot be retrieved, and retrieval is the
                # purpose: refuse it, and write no graph tier for that file.
                try:
                    for chunk in plan["chunks"]:
                        _index_chunk(weaviate_client, collection, {
                            "text": chunk["text"], "doc_id": plan["doc_id"],
                            "chunk_id": chunk["chunk_id"], "domain": row.domain_type,
                            "heading": chunk["heading"], "section_id": chunk["section_id"],
                            "source": chunk["source"], "path": chunk["path"],
                        }, require_vector=True)
                        counts["chunks_indexed"] += 1
                except MissingVectorError:
                    counts["failed"] += 1
                    logger.error(f"playbook file failed: {repo_path}: MissingVectorError")
                    continue
                for item in plan["cypher"]:
                    neo4j_client.execute_query(item["query"], item.get("params", {}))
                counts["documents_written"] += 1
                if writer_on:
                    try:
                        stored = write_new_document(
                            neo4j_client, weaviate_client, plan["structure"],
                            doc_id=plan["doc_id"], domain=plan["domain"],
                            domain_label=plan["domain_label"], ingest_id=context.run_id)
                    except PiecesExistError as e:
                        pieces["pieces_skipped_existing"] += 1
                        logger.warning(f"{repo_path}: pieces skipped: already in {e.store} "
                                       "(this writer only creates)")
                    except PieceWriteError as e:
                        counts["failed"] += 1
                        logger.error(f"playbook pieces failed: {_named_in_log(repo_path, e.checks)}: "
                                     f"{type(e).__name__} ({', '.join(e.checks)})")
                        continue
                    else:
                        pieces["pieces_written"] += stored["pieces"]
                        pieces["piece_vector_rows"] += stored["vector_rows"]
                for kind, n in counts_by_kind(plan.get("structure", [])).items():
                    structure_counts[kind] = structure_counts.get(kind, 0) + n
                for name, n in plan.get("review", {}).items():
                    review_counts[name] = review_counts.get(name, 0) + n
    finally:
        for c in (neo4j_client, weaviate_client):
            close = getattr(c, "close", None)
            if callable(close):
                close()

    summary = (f"{len(files)} scanned, {counts['documents_written']} written, "
               f"{counts['skipped_changed']} skipped_changed, {counts['failed']} failed")
    if counts["failed"]:
        raise PlaybookIngestError(f"playbook ingest had failures: {summary}")
    structure_meta = {}
    if structure_on:
        # Counted for the files that were written. The pieces are stored only
        # with the piece writer on; otherwise written stays 0.
        structure_meta = {"structure_pieces_planned": sum(structure_counts.values()),
                          "structure_pieces_written": pieces["pieces_written"],
                          "piece_vector_rows": pieces["piece_vector_rows"],
                          "pieces_skipped_existing": pieces["pieces_skipped_existing"]}
        structure_meta.update({f"structure_{k}s": v for k, v in sorted(structure_counts.items())})
        # Review counts for the written files; the ledger is only read.
        structure_meta.update({f"review_{k}": review_counts.get(k, 0) for k in REVIEW_KEYS})
    return MaterializeResult(metadata={
        **structure_meta,
        "revision": revision, "repo": clone.git_repo_url,
        "files_scanned": len(files),
        **{f"skipped_{r}": sum(1 for v in skipped.values() if v == r) for r in SKIP_REASONS},
        "documents_written": counts["documents_written"],
        "chunks_indexed": counts["chunks_indexed"],
        "skipped_changed": counts["skipped_changed"],
        "failed": counts["failed"],
    })


playbook_ingest_job = define_asset_job(
    name="playbook_ingest_job", selection=AssetSelection.assets(ingest_playbook_repo))
