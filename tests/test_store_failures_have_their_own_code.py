"""A failure at the store-write and roll-up sites is coded as a store failure.

7f's read of #249 (2026-12-14), taken up by the architect 2026-12-15:
`reason_phrase` was written for model calls. Fed a store error, it coded a
store timeout (httpx `ReadTimeout`) as "call_cancelled — the call was
cancelled before it answered", and it would code any store error carrying a
`status_code` as "model_endpoint_refused". These two sites only ever talk to a
store (the graph writes, and a roll-up that is Neo4j queries alone), so they
get their own code. As before, no part of the exception's message is shown.
"""
import httpx

from unittest.mock import MagicMock, patch

from doc_tools.assets.semantic_assets import GraphWriteError, LinkWriteError
from doc_tools.plugins.manufacturing import ManufacturingPlugin
from doc_tools.utils.pass_failure import (
    PASS_FAILURE_CODES,
    STORE_WRITE_FAILED,
    store_write_phrase,
)

from tests.test_graph_write_seal import _manifest
from tests.test_no_raw_model_text_in_the_review_record import DOC_SENTINEL
from tests.test_no_raw_model_text_on_the_training_path import (
    _neo4j_failing_after_parent,
    _one_failed_post,
    _run,
)

SENTENCE = "the store did not complete the write"


class _StoreStatusError(Exception):
    """A store client's error that carries an HTTP status, as some clients' do."""
    status_code = 503


def _no_rollup():
    return [patch.object(ManufacturingPlugin, "execute_pass2_rollup", MagicMock())]


# --------------------------------------------------------------------------- #
# The phrase
# --------------------------------------------------------------------------- #

def test_the_store_phrase_is_a_code_a_fixed_sentence_and_the_type():
    assert store_write_phrase(RuntimeError(DOC_SENTINEL)) == (
        f"store_write_failed — {SENTENCE} (RuntimeError)")


def test_a_timeout_and_a_status_are_store_failures_not_model_codes():
    for exc, name in ((httpx.ReadTimeout(DOC_SENTINEL), "ReadTimeout"),
                      (_StoreStatusError(DOC_SENTINEL), "_StoreStatusError")):
        phrase = store_write_phrase(exc)
        assert phrase == f"store_write_failed — {SENTENCE} ({name})"
        assert DOC_SENTINEL not in phrase


def test_the_store_phrase_is_bounded_and_total():
    long_type = type("E" * 300, (Exception,), {})
    assert len(store_write_phrase(long_type())) <= 160

    class _Hostile(Exception):
        def __str__(self):
            raise RuntimeError("no")

    assert store_write_phrase(_Hostile()).startswith("store_write_failed — ")


def test_the_review_record_codes_are_unchanged():
    """The store code is for the ingest row's detail only. The review record's
    code set is a contract a card renderer switches on, and it does not grow."""
    assert STORE_WRITE_FAILED == "store_write_failed"
    assert STORE_WRITE_FAILED not in PASS_FAILURE_CODES


# --------------------------------------------------------------------------- #
# The two sites, through the asset
# --------------------------------------------------------------------------- #

def test_a_store_timeout_on_a_graph_write_is_a_store_failure():
    err, status = _run(_manifest(), _no_rollup(),
                       neo4j=_neo4j_failing_after_parent(lambda: httpx.ReadTimeout(DOC_SENTINEL)))
    assert isinstance(err, GraphWriteError), repr(err)
    detail = _one_failed_post(status, "graph_write")
    assert f"first error: store_write_failed — {SENTENCE} (ReadTimeout)" in detail
    assert "call_cancelled" not in detail and DOC_SENTINEL not in str(err)


def test_a_store_timeout_on_a_jena_write_is_a_store_failure():
    # gov's ask on #253 (2026-12-16): the Jena write site is a second call
    # into the helper, so it is driven on its own. The plugin is made to emit
    # one SPARQL update and no Cypher, and Jena's update times out.
    jena = MagicMock()
    jena.get_client.return_value.execute_update.side_effect = httpx.ReadTimeout(DOC_SENTINEL)
    err, status = _run(_manifest(), _no_rollup() + [
        patch.object(ManufacturingPlugin, "to_graph_queries",
                     MagicMock(return_value=([], ["INSERT DATA {}"])))], jena=jena)
    assert jena.get_client.return_value.execute_update.call_count == 1
    assert isinstance(err, GraphWriteError), repr(err)
    detail = _one_failed_post(status, "graph_write")
    assert "jena (1 of 1 queries)" in detail and "neo4j" not in detail
    assert f"first error: store_write_failed — {SENTENCE} (ReadTimeout)" in detail
    assert "call_cancelled" not in detail and DOC_SENTINEL not in str(err)


def test_a_store_error_with_a_status_on_a_graph_write_is_a_store_failure():
    err, status = _run(_manifest(), _no_rollup(),
                       neo4j=_neo4j_failing_after_parent(lambda: _StoreStatusError(DOC_SENTINEL)))
    assert isinstance(err, GraphWriteError), repr(err)
    detail = _one_failed_post(status, "graph_write")
    assert f"store_write_failed — {SENTENCE} (_StoreStatusError)" in detail
    assert "model_endpoint_refused" not in detail


def test_a_store_timeout_in_the_rollup_is_a_store_failure():
    err, status = _run(_manifest(), [
        patch.object(ManufacturingPlugin, "execute_pass2_rollup",
                     MagicMock(side_effect=httpx.ReadTimeout(DOC_SENTINEL)))])
    assert isinstance(err, LinkWriteError), repr(err)
    detail = _one_failed_post(status, "link_write")
    assert detail.startswith(f"store_write_failed — {SENTENCE} (ReadTimeout)")
    assert "call_cancelled" not in detail and DOC_SENTINEL not in str(err)
