"""The platform's documentation pages, stored as pieces. SWITCHED OFF.

Each page in the platform repository's pages folder is read as a playbook file
(docs/contracts/playbook-structure.md): its sections, procedures, steps, marked
warnings and terms are extracted and conservation-checked, and the piece writer
stores them, create-only. Every piece names its page in ``page_iri``, read from
the page's ``iri: docs:<name>`` front matter, and the reader asks ``can_read``
on that page (saf, 2027-01-01). ``access_scope`` is a declared label that
admits nobody, and no reader list is copied.

Only pieces are written. The playbook asset's older tiers (Playbook, Section
and Chunk nodes, and DocumentChunk vector rows) are not, because those rows
carry no page and a reader of them would never ask ``can_read``.

OFF unless the deployment sets ``DOCS_PAGES_INGEST_ENABLED=true``. The switch
is read from the environment when the asset runs and is not a config field,
so a run's config cannot turn it on. ``docs_pages_ingest_job`` is registered,
and no sensor or schedule launches it.

The declarations that decide what is stored under a page's name and whose
grants it carries (the repository, the branch, TLS verification, the pages
folder, the not-pages, the access scope and the page IRI namespace) are read from the
environment when the asset runs, like the switch, and are not config fields.
A run config that names one is refused at launch (saf, 2027-01-02). Only the
token's user name stays config: it changes who signs in, not what is stored.

A page is a regular file directly in the pages folder. A link is skipped and
counted by reason, never read, wherever it points: its ``iri:`` front matter
would choose the grant, and it lives in the file the link points at.
"""

import logging
import os
import tempfile
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

from dagster import (
    AssetSelection, Config, MaterializeResult, asset, define_asset_job,
)

from doc_tools.assets.playbook_ingestion import (
    SHARED, PageIriError, PlaybookIngestError, _named_in_log, clone_playbook_repo,
    failure_line, page_iri_ok, plan_playbook, read_page_iri, repo_name_from_url,
    shared_page_iris,
)
from doc_tools.utils.dagster_resources import Neo4jResource, WeaviateResource
from doc_tools.utils.md_chunks import MarkdownChunkError
from doc_tools.utils.piece_writer import (
    PiecesExistError, PieceWriteError, write_new_document,
)

logger = logging.getLogger(__name__)

ENABLED_ENV = "DOCS_PAGES_INGEST_ENABLED"
URL_ENV = "DOCS_PAGES_GIT_REPO_URL"
BRANCH_ENV = "DOCS_PAGES_GIT_BRANCH"
SSL_VERIFY_ENV = "DOCS_PAGES_GIT_SSL_VERIFY"
DEFAULT_BRANCH = "main"
PAGES_PATH_ENV = "DOCS_PAGES_PATH_IN_REPO"
NOT_PAGES_ENV = "DOCS_PAGES_NOT_PAGES"
SCOPE_ENV = "DOCS_PAGES_ACCESS_SCOPE"
NAMESPACE_ENV = "DOCS_PAGES_IRI_NAMESPACE"
TOKEN_ENV = "DOCS_PAGES_GIT_TOKEN"
PAGE_SUFFIX = ".md"

# Set by the deployment, never by whoever launches a run: read from the
# environment at run time, and no config field carries them.
DEPLOYMENT_DECLARED = {
    "git_repo_url": URL_ENV,
    "git_branch": BRANCH_ENV,
    "git_ssl_verify": SSL_VERIFY_ENV,
    "pages_path_in_repo": PAGES_PATH_ENV,
    # File names in the pages folder that are not pages, comma-separated, as
    # the platform's own page generator lists them. A markdown file that is
    # not named here is a page, and a page with no front matter fails. From
    # the deployment: leaving out one of two files that share a name would let
    # the other be stored under it.
    "not_pages": NOT_PAGES_ENV,
    "access_scope": SCOPE_ENV,
    "page_iri_namespace": NAMESPACE_ENV,
}

# Why a markdown entry in the pages folder was skipped without being read.
SKIP_LINK = "link"                      # a link whose target is in the pages folder
SKIP_OUTSIDE = "outside_folder"         # a link whose target is not directly in it,
                                        # or that never resolves (a loop)
SKIP_NOT_A_FILE = "not_a_regular_file"  # a folder, or anything else not a file
SKIP_REASONS = (SKIP_LINK, SKIP_OUTSIDE, SKIP_NOT_A_FILE)


class DocsPagesIngestError(RuntimeError):
    """The run is refused, or a page failed. Names a path or a check, never content."""


class DocsPagesIngestionConfig(Config):
    # NOT HERE: the repository, the branch, TLS verification, the pages
    # folder, the not-pages, the access scope and the page IRI namespace
    # (DEPLOYMENT_DECLARED). Dagster refuses a run config that names a field
    # the class does not have, at launch.
    # NO token field, as for the playbook source: the token is read from the
    # environment at clone time and nowhere else.
    git_token_username: str = os.getenv("DOCS_PAGES_GIT_TOKEN_USERNAME", "x-access-token")


def switched_on() -> bool:
    return os.environ.get(ENABLED_ENV, "").strip().lower() == "true"


def from_deployment(field: str) -> str:
    """One of the deployment declarations, read now from the environment."""
    return os.environ.get(DEPLOYMENT_DECLARED[field], "").strip()


def ssl_verified() -> bool:
    """TLS verification is on unless the deployment sets exactly ``false``.

    Any other value, or none, keeps it on: a misspelling never turns it off."""
    return from_deployment("git_ssl_verify").lower() != "false"


def parse_not_pages(value: str) -> frozenset:
    """The declared file names. A name is a file name in the pages folder, never a path."""
    names = frozenset(n.strip() for n in value.split(",") if n.strip())
    for name in names:
        if "/" in name or "\\" in name or name in (".", ".."):
            raise DocsPagesIngestError(
                f"{NOT_PAGES_ENV}: a not-page is a file name in the pages folder, not a path")
    return names


def scan_pages(root, pages_path: str, not_pages):
    """The pages directly in ``pages_path``, and the entries skipped unread.

    Returns ``(pages, skipped)``: the sorted repo-relative paths of the regular
    markdown files directly in the folder, and ``{repo path: reason}`` for each
    markdown entry that is not one (SKIP_REASONS). Not recursive, and the
    declared not-pages are left out: the same files the platform's page
    generator reads. A link is never followed to read it. The pages path
    itself must name a folder inside the repository with no link on the way."""
    root_p = Path(root).resolve()
    parts = PurePosixPath(pages_path).parts
    if not parts or PurePosixPath(pages_path).is_absolute() or ".." in parts:
        raise DocsPagesIngestError("the pages path must name a folder inside the repository")
    base = root_p.joinpath(*parts)
    try:
        through_a_link = base.resolve() != base
    except (OSError, RuntimeError):     # a link loop: it resolves nowhere
        through_a_link = True
    if through_a_link:
        raise DocsPagesIngestError("the pages path must name a folder inside the repository, "
                                   "and reach it through no link")
    if not base.is_dir():
        raise DocsPagesIngestError(f"the pages path {pages_path!r} is not a folder in the clone")

    def rel(p):
        return PurePosixPath(*p.relative_to(root_p).parts).as_posix()

    pages, skipped = [], {}
    for p in base.iterdir():
        if p.suffix != PAGE_SUFFIX or p.name in not_pages:
            continue
        if p.is_symlink():
            try:
                inside = p.resolve().parent == base
            except (OSError, RuntimeError):   # a link loop: it resolves nowhere
                inside = False
            skipped[rel(p)] = SKIP_LINK if inside else SKIP_OUTSIDE
        elif not p.is_file():
            skipped[rel(p)] = SKIP_NOT_A_FILE
        else:
            pages.append(rel(p))
    return sorted(pages), skipped


@asset(group_name="docs_pages_ingestion")
def ingest_docs_pages(context, config: DocsPagesIngestionConfig,
                      neo4j: Neo4jResource, weaviate: WeaviateResource) -> MaterializeResult:
    """Clone the platform repository and store each documentation page as pieces."""
    if not switched_on():
        raise DocsPagesIngestError(
            f"the documentation pages ingest is switched off; {ENABLED_ENV} is not set")
    repo_url = from_deployment("git_repo_url")
    if not repo_url:
        raise DocsPagesIngestError(f"no repository is declared: the deployment sets {URL_ENV}")
    scope = from_deployment("access_scope")
    if not scope:
        raise DocsPagesIngestError(
            f"no access scope is declared ({SCOPE_ENV}); a source with no declared scope is refused")
    namespace = from_deployment("page_iri_namespace")
    if not namespace or not page_iri_ok(namespace):
        raise DocsPagesIngestError(
            f"no usable page IRI namespace is declared ({NAMESPACE_ENV}); "
            "a page IRI is never guessed")
    pages_path = from_deployment("pages_path_in_repo")
    if not pages_path:
        raise DocsPagesIngestError(
            f"no pages path is declared ({PAGES_PATH_ENV}); pages are never looked for from the root")
    not_pages = parse_not_pages(from_deployment("not_pages"))
    repo_name = repo_name_from_url(repo_url)
    clone = SimpleNamespace(git_repo_url=repo_url,
                            git_branch=from_deployment("git_branch") or DEFAULT_BRANCH,
                            git_token_username=config.git_token_username,
                            git_ssl_verify=ssl_verified())
    counts = dict(pages_written=0, pieces_written=0, piece_vector_rows=0,
                  pages_skipped_existing=0, failed=0)
    counts.update({f"skipped_{r}": 0 for r in SKIP_REASONS})

    neo4j_client = neo4j.get_client()
    weaviate_client = weaviate.get_client()
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            revision = clone_playbook_repo(clone, tmpdir, token_env=TOKEN_ENV)
            files, skipped = scan_pages(tmpdir, pages_path, not_pages)
            for repo_path, reason in sorted(skipped.items()):
                counts[f"skipped_{reason}"] += 1
                logger.warning(f"{repo_path}: not a page, skipped unread ({reason})")
            if not files:
                raise DocsPagesIngestError("no page matched the scan (an empty scan is not success)")
            # Every page's name is read before any is written, so both pages
            # that share one are refused. A page whose name cannot be read
            # fails in its own turn below.
            declared = {}
            for repo_path in files:
                try:
                    declared[repo_path] = read_page_iri(
                        (Path(tmpdir) / repo_path).read_text(encoding="utf-8"),
                        namespace, repo_path)
                except (PageIriError, UnicodeDecodeError):
                    pass
            shared = shared_page_iris(declared.values())
            for repo_path in files:
                try:
                    if declared.get(repo_path) in shared:
                        raise PageIriError(repo_path, SHARED)
                    text = (Path(tmpdir) / repo_path).read_text(encoding="utf-8")
                    plan = plan_playbook(text, repo_name, repo_url, repo_path,
                                         revision, structure_scope=scope,
                                         page_iri_namespace=namespace)
                except (PlaybookIngestError, MarkdownChunkError, UnicodeDecodeError) as e:
                    counts["failed"] += 1
                    logger.error(f"docs page failed: {failure_line(repo_path, e)}")
                    continue
                try:
                    stored = write_new_document(
                        neo4j_client, weaviate_client, plan["structure"],
                        doc_id=plan["doc_id"], domain=plan["domain"],
                        domain_label=plan["domain_label"], ingest_id=context.run_id)
                except PiecesExistError as e:
                    counts["pages_skipped_existing"] += 1
                    logger.warning(f"{repo_path}: pieces skipped: already in {e.store} "
                                   "(this writer only creates)")
                except PieceWriteError as e:
                    counts["failed"] += 1
                    logger.error(f"docs page pieces failed: {_named_in_log(repo_path, e.checks)}: "
                                 f"{type(e).__name__} ({', '.join(e.checks)})")
                else:
                    counts["pages_written"] += 1
                    counts["pieces_written"] += stored["pieces"]
                    counts["piece_vector_rows"] += stored["vector_rows"]
    finally:
        for c in (neo4j_client, weaviate_client):
            close = getattr(c, "close", None)
            if callable(close):
                close()

    if counts["failed"]:
        raise DocsPagesIngestError(
            f"docs pages ingest had failures: {len(files)} scanned, "
            f"{counts['pages_written']} written, {counts['failed']} failed")
    return MaterializeResult(metadata={"revision": revision, "files_scanned": len(files),
                                       **counts})


docs_pages_ingest_job = define_asset_job(
    name="docs_pages_ingest_job", selection=AssetSelection.assets(ingest_docs_pages))
