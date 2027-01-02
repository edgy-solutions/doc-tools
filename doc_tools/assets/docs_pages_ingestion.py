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
"""

import logging
import os
import tempfile
from pathlib import Path, PurePosixPath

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
TOKEN_ENV = "DOCS_PAGES_GIT_TOKEN"
PAGE_SUFFIX = ".md"


class DocsPagesIngestError(RuntimeError):
    """The run is refused, or a page failed. Names a path or a check, never content."""


class DocsPagesIngestionConfig(Config):
    git_repo_url: str = os.getenv(URL_ENV, "")
    git_branch: str = os.getenv("DOCS_PAGES_GIT_BRANCH", "main")
    # NO token field, as for the playbook source: the token is read from the
    # environment at clone time and nowhere else.
    git_token_username: str = os.getenv("DOCS_PAGES_GIT_TOKEN_USERNAME", "x-access-token")
    git_ssl_verify: bool = os.getenv("DOCS_PAGES_GIT_SSL_VERIFY", "true").lower() == "true"
    # The folder that holds the pages, relative to the repository root.
    # Required: the pages are never looked for from the root.
    pages_path_in_repo: str = os.getenv("DOCS_PAGES_PATH_IN_REPO", "")
    # File names in that folder that are not pages, comma-separated, as the
    # platform's own page generator lists them. A markdown file that is not
    # named here is a page, and a page with no front matter fails.
    not_pages: str = os.getenv("DOCS_PAGES_NOT_PAGES", "")
    # The declared label every piece carries. Required, and it admits nobody.
    access_scope: str = os.getenv("DOCS_PAGES_ACCESS_SCOPE", "")
    # The full IRI that ``docs:`` stands for, exactly as the page grants are
    # keyed. Required; never defaulted in code.
    page_iri_namespace: str = os.getenv("DOCS_PAGES_IRI_NAMESPACE", "")


def switched_on() -> bool:
    return os.environ.get(ENABLED_ENV, "").strip().lower() == "true"


def parse_not_pages(value: str) -> frozenset:
    """The declared file names. A name is a file name in the pages folder, never a path."""
    names = frozenset(n.strip() for n in value.split(",") if n.strip())
    for name in names:
        if "/" in name or "\\" in name or name in (".", ".."):
            raise DocsPagesIngestError(
                "DOCS_PAGES_NOT_PAGES: a not-page is a file name in the pages folder, not a path")
    return names


def scan_pages(root, pages_path: str, not_pages) -> list:
    """Sorted repo-relative paths of the markdown files directly in ``pages_path``.

    Not recursive, and the declared not-pages are left out: the same files the
    platform's page generator reads."""
    root_p = Path(root).resolve()
    base = (root_p / pages_path).resolve()
    if base == root_p or root_p not in base.parents:
        raise DocsPagesIngestError("the pages path must name a folder inside the repository")
    if not base.is_dir():
        raise DocsPagesIngestError(f"the pages path {pages_path!r} is not a folder in the clone")
    found = [p for p in base.iterdir()
             if p.is_file() and p.suffix == PAGE_SUFFIX and p.name not in not_pages]
    return sorted(PurePosixPath(*p.relative_to(root_p).parts).as_posix() for p in found)


@asset(group_name="docs_pages_ingestion")
def ingest_docs_pages(context, config: DocsPagesIngestionConfig,
                      neo4j: Neo4jResource, weaviate: WeaviateResource) -> MaterializeResult:
    """Clone the platform repository and store each documentation page as pieces."""
    if not switched_on():
        raise DocsPagesIngestError(
            f"the documentation pages ingest is switched off; {ENABLED_ENV} is not set")
    if not config.git_repo_url:
        raise DocsPagesIngestError(f"git_repo_url is empty: set {URL_ENV} or the run config")
    scope = config.access_scope.strip()
    if not scope:
        raise DocsPagesIngestError(
            "no access scope is declared; a source with no declared scope is refused")
    namespace = config.page_iri_namespace.strip()
    if not namespace or not page_iri_ok(namespace):
        raise DocsPagesIngestError(
            "no usable page IRI namespace is declared; a page IRI is never guessed")
    pages_path = config.pages_path_in_repo.strip()
    if not pages_path:
        raise DocsPagesIngestError("no pages path is declared; pages are never looked for from the root")
    not_pages = parse_not_pages(config.not_pages)
    repo_name = repo_name_from_url(config.git_repo_url)
    counts = dict(pages_written=0, pieces_written=0, piece_vector_rows=0,
                  pages_skipped_existing=0, failed=0)

    neo4j_client = neo4j.get_client()
    weaviate_client = weaviate.get_client()
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            revision = clone_playbook_repo(config, tmpdir, token_env=TOKEN_ENV)
            files = scan_pages(tmpdir, pages_path, not_pages)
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
                    plan = plan_playbook(text, repo_name, config.git_repo_url, repo_path,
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
