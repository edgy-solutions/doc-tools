"""Seal: a failure on the training path reaches a person as a code, never as text.

Ruling of 2026-11-18 (the architect, via Chris): a failure reason that a person
reads is a code and a bounded message; raw prompts and raw model output stay in
the logs. `tests/test_no_raw_model_text_in_the_review_record.py` seals the
review record and the ingest row's classifier. This file seals what was left:
the `detail` and `reason` of the `failed` stage post, and the text of the
exception that fails the run, wherever the training path builds them.

The exception used is BAML's real `BamlValidationError`, whose `__str__` carries
the rendered prompt (the slide's words) and the model's reply. Each test plants
it at one site and asserts that neither sentinel comes out the other side, and
that the failure is still reported as a failure.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from dagster import build_asset_context

from doc_tools.assets import semantic_assets
from doc_tools.assets.semantic_assets import (
    AugmentationError,
    GraphWriteError,
    LinkWriteError,
    build_knowledge_graph,
)
from doc_tools.config import IngestionConfig
from doc_tools.passes.structural import OutlineBuildError, build_outline
from doc_tools.plugins.manufacturing import ManufacturingPlugin
from doc_tools.plugins.training import CourseAugmentation, TrainingPlugin

from tests.test_graph_write_seal import _failed_posts, _manifest
from tests.test_no_raw_model_text_in_the_review_record import (
    DOC_SENTINEL,
    REPLY_SENTINEL,
    _baml_validation_error,
)

CID = "sha256:" + "c" * 64
CODE = "model_output_invalid"


def _clean(text):
    """No slide words, no model reply, and nothing of BAML's envelope."""
    assert DOC_SENTINEL not in text, text
    assert REPLY_SENTINEL not in text, text
    assert "raw_output" not in text and "prompt" not in text, text
    return True


@pytest.fixture(autouse=True)
def _file_prompts(monkeypatch):
    monkeypatch.setenv("PROMPT_SOURCE", "file")
    monkeypatch.delenv("TRAINING_CONCEPT_CONCURRENCY", raising=False)


def test_the_planted_error_really_carries_both_sentinels():
    """Without this the file would pass against an error that leaks nothing."""
    text = str(_baml_validation_error())
    assert DOC_SENTINEL in text and REPLY_SENTINEL in text


# --------------------------------------------------------------------------- #
# The plugin: concept calls and the two outline chunk loops
# --------------------------------------------------------------------------- #

def _raise_baml(*_a, **_k):
    raise _baml_validation_error()


def test_a_failed_concept_call_records_a_code_per_page(monkeypatch, capsys):
    plugin = TrainingPlugin(domain_type="training")
    monkeypatch.setattr(plugin, "_extract_section", _raise_baml)
    res = plugin.augment_course({1: "a", 2: "b"}, {1: f"{CID}_p1", 2: f"{CID}_p2"}, [], CID)
    assert not res.nodes and set(res.failures) == {1, 2}
    for reason in res.failures.values():
        assert _clean(reason)
        assert reason.startswith(CODE + " — ") and "BamlValidationError" in reason
    # The reply stays available to whoever reads the log; the prompt does not.
    out = capsys.readouterr().out
    assert REPLY_SENTINEL in out and DOC_SENTINEL not in out


def _outline_stub(monkeypatch):
    from doc_tools.baml_client import sync_client
    monkeypatch.setattr(sync_client.b, "ExtractOutline", _raise_baml, raising=False)


def test_a_failed_raw_text_outline_chunk_records_a_code(monkeypatch, capsys):
    _outline_stub(monkeypatch)
    plugin = TrainingPlugin(domain_type="training")
    outlines, failures = plugin._extract_raw_text_outlines("word " * 400, 500, 50)
    assert not outlines and failures
    for f in failures:
        assert _clean(f)
        assert f.startswith("chunk ") and CODE in f and "BamlValidationError" in f
    out = capsys.readouterr().out
    assert REPLY_SENTINEL in out and DOC_SENTINEL not in out


def test_a_failed_element_outline_chunk_records_a_code(monkeypatch, capsys):
    _outline_stub(monkeypatch)
    plugin = TrainingPlugin(domain_type="training")
    elements = [{"type": "NarrativeText", "text": "word " * 40, "metadata": {"page_number": i}}
                for i in range(1, 6)]
    outlines, failures = plugin.execute_global_pass(elements, 300)
    assert not outlines and failures
    for f in failures:
        assert _clean(f)
        assert f.startswith("chunk ") and CODE in f and "BamlValidationError" in f
    out = capsys.readouterr().out
    assert REPLY_SENTINEL in out and DOC_SENTINEL not in out


# --------------------------------------------------------------------------- #
# The outline pass
# --------------------------------------------------------------------------- #

def test_an_outline_call_that_raises_is_a_code_and_keeps_its_cause():
    with pytest.raises(OutlineBuildError) as info:
        build_outline(None, _raise_baml)
    assert _clean(str(info.value))
    assert CODE in str(info.value) and "BamlValidationError" in str(info.value)
    # The traceback, which is a log, still chains to the real error.
    assert type(info.value.__cause__).__name__ == "BamlValidationError"


def test_an_outline_with_failed_chunks_still_refuses_to_build():
    with pytest.raises(OutlineBuildError) as info:
        build_outline(None, lambda: ([], [f"chunk 1/2: {CODE} — x (BamlValidationError)"]))
    assert "1 outline chunk(s) failed" in str(info.value)


# --------------------------------------------------------------------------- #
# The asset: what is posted to the ingest row, and what fails the run
# --------------------------------------------------------------------------- #

def _run(manifest, patches, *, neo4j=None, jena=None):
    status = MagicMock()
    patches = [patch("doc_tools.utils.dagster_resources.IngestStatusResource",
                     return_value=status)] + list(patches)
    cfg = IngestionConfig(graph_node_label="WorkInstruction", graph_child_label="Page",
                          vector_collection_name="DocumentChunk", bucket="b")
    caught = None
    for p in patches:
        p.start()
    try:
        build_knowledge_graph(
            build_asset_context(), cfg, manifest,
            s3=MagicMock(), neo4j=neo4j or MagicMock(), weaviate=MagicMock(),
            llm=MagicMock(), jena=jena or MagicMock())
    except Exception as e:  # noqa: BLE001
        caught = e
    finally:
        for p in reversed(patches):
            p.stop()
    return caught, status


def _one_failed_post(status, reason_code):
    posts = _failed_posts(status)
    assert len(posts) == 1, posts
    kw = posts[0].kwargs
    assert kw["reason_code"] == reason_code
    assert kw["detail"].strip() and _clean(kw["detail"]) and _clean(kw["reason"])
    return kw["detail"]


def test_a_per_chunk_augment_failure_posts_a_code():
    err, status = _run(_manifest(), [
        patch.object(ManufacturingPlugin, "execute_pass2_rollup", MagicMock()),
        patch.object(ManufacturingPlugin, "augment", _raise_baml)])
    assert isinstance(err, AugmentationError), repr(err)
    assert str(err).startswith("failed:concept_parse") and _clean(str(err))
    detail = _one_failed_post(status, "concept_parse")
    assert "doc-1_p" in detail and CODE in detail and "BamlValidationError" in detail


def _course_manifest():
    m = _manifest()
    m["metadata"] = {"content_kind": "course"}
    return m


def _training_patches(**plugin_patches):
    base = {"process_fulltext": MagicMock(return_value=[]),
            "execute_pass2_rollup": MagicMock()}
    base.update(plugin_patches)
    return [patch.object(TrainingPlugin, k, v) for k, v in base.items()] + [
        patch("doc_tools.utils.embed.embed_document", return_value=[0.1, 0.2]),
        patch.object(semantic_assets, "_run_concept_alignment", MagicMock()),
    ]


def test_the_harness_really_takes_the_training_path():
    seen = MagicMock(return_value=CourseAugmentation())
    _run(_course_manifest(), _training_patches(augment_course=seen))
    assert seen.called


def test_a_course_whose_concept_pass_raises_posts_a_code():
    err, status = _run(_course_manifest(), _training_patches(augment_course=_raise_baml))
    assert isinstance(err, AugmentationError), repr(err)
    assert _clean(str(err))
    detail = _one_failed_post(status, "concept_parse")
    assert CODE in detail and "BamlValidationError" in detail


def test_a_course_with_a_failed_page_posts_the_plugins_code_unchanged():
    def _fail_every_page(self, texts, chunk_ids, sections, course_id, config=None):
        return CourseAugmentation(failures={p: f"{CODE} — x (BamlValidationError)" for p in texts})

    err, status = _run(_course_manifest(), _training_patches(augment_course=_fail_every_page))
    assert isinstance(err, AugmentationError), repr(err)
    detail = _one_failed_post(status, "concept_parse")
    assert f"first error: {CODE} — x (BamlValidationError)" in detail


def _neo4j_failing_after_parent(exc_factory):
    neo4j = MagicMock()
    calls = {"n": 0}

    def _fail_after_parent(*a, **k):
        calls["n"] += 1
        if calls["n"] > 1:
            raise exc_factory()

    neo4j.get_client.return_value.execute_query.side_effect = _fail_after_parent
    return neo4j


def test_a_failed_store_write_posts_a_code():
    err, status = _run(
        _manifest(), [patch.object(ManufacturingPlugin, "execute_pass2_rollup", MagicMock())],
        neo4j=_neo4j_failing_after_parent(_baml_validation_error))
    assert isinstance(err, GraphWriteError), repr(err)
    assert _clean(str(err))
    detail = _one_failed_post(status, "graph_write")
    assert "neo4j (" in detail and "BamlValidationError" in detail


def test_a_failed_store_write_does_not_echo_an_ordinary_message_either():
    """A driver error can quote the statement it refused, and a statement on this
    path carries slide text. So no message is echoed, whatever its type."""
    err, status = _run(
        _manifest(), [patch.object(ManufacturingPlugin, "execute_pass2_rollup", MagicMock())],
        neo4j=_neo4j_failing_after_parent(lambda: RuntimeError(DOC_SENTINEL)))
    assert isinstance(err, GraphWriteError), repr(err)
    detail = _one_failed_post(status, "graph_write")
    assert "RuntimeError" in detail and _clean(str(err))


def test_a_failed_rollup_posts_a_code():
    err, status = _run(_manifest(), [
        patch.object(ManufacturingPlugin, "execute_pass2_rollup",
                     MagicMock(side_effect=_raise_baml))])
    assert isinstance(err, LinkWriteError), repr(err)
    assert str(err).startswith("failed:link_write") and _clean(str(err))
    detail = _one_failed_post(status, "link_write")
    assert "BamlValidationError" in detail


def test_an_error_carrying_model_text_that_escapes_the_build_is_stamped_as_a_code():
    with patch.object(semantic_assets, "_build_knowledge_graph_impl", side_effect=_raise_baml):
        err, status = _run(_manifest(), [])
    assert type(err).__name__ == "BamlValidationError"  # the run still fails, unmasked
    detail = _one_failed_post(status, "extraction_failed")
    assert CODE in detail and "BamlValidationError" in detail


def test_our_own_message_that_escapes_the_build_is_still_stamped_whole():
    """The stamp exists to carry this repo's own guard text; only an error that
    carries model text changed."""
    own = OutlineBuildError("doc_id='d': the Section outline was not built")
    with patch.object(semantic_assets, "_build_knowledge_graph_impl", side_effect=own):
        _err, status = _run(_manifest(), [])
    assert "the Section outline was not built" in _one_failed_post(status, "extraction_failed")
