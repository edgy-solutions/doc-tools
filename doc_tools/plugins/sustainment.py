"""Sustainment (PCN/PDN) extraction — two-pass, provenance-aware.

Pass 1  ExtractHeader (gpt-oss, text-only)  -> header fields
Pass 2  ExtractParts  (Gemma, multimodal)   -> affected-parts table rows
The final SustainmentNotice is assembled + reconciled HERE in Python.

Design notes:
  * Router: run the vision parts pass only when unstructured detected >=1 Table
    element AND a vision endpoint is configured. No table -> header-only, UNLESS
    the text itself advertises affected parts (an "Affected Parts"-labelled section
    plus an MPN-shaped token — see _has_part_shaped_text) — the PCN24-029 shape,
    a single MPN with no table at all, which used to be lost silently.
  * Per-crop parts calls + dedup: a page-spanning table becomes multiple crops;
    each crop is extracted independently and parts are de-duplicated across
    crops (repeated headers / continued rows). Per-crop also keeps each call's
    OCR+image well inside the vision model's context (e.g. gemma 32k).
  * Models are fully config-driven (BAML clients read LLM_* / VISION_LLM_* env);
    images go as base64 so any OpenAI-compatible backend works — Ollama,
    LiteLLM, vLLM, OpenAI. Nothing is hardcoded.
  * ltb_date ownership (empirical, MinIO corpus scan): per-row primary,
    doc-level fallback (sustainment_merge.reconcile_ltb).
  * Validation -> review lane, never a silent mock. On any failure the node is
    flagged needs_review with reasons; the old MOCK-PDN-123 fabrication is gone.
  * Provenance: every located value carries a verbatim *_source snippet resolved
    to a page + bbox by doc_tools.utils.provenance (Phase 5 review.json).
"""
import io
import os
import re
import time
from typing import List, Optional, Tuple, Any, Dict

from pydantic import BaseModel, Field

from doc_tools.plugins.base import AugmentationPlugin, PromptUnavailableError
from doc_tools.plugins.models import BaseSection, DocumentNode
from doc_tools.utils.jena_client import (
    escape_sparql_string,
    safe_iri_local,
    safe_iri_ref_component,
)
from doc_tools.utils import provenance
from doc_tools.utils.pass_failure import (
    classify_pass_failure,
    reason_phrase,
    telemetry_text,
)
from doc_tools.utils import sustainment_normalize as norm
from doc_tools.utils import sustainment_header_trust as header_trust
from doc_tools.passes import sustainment as sustainment_passes
from doc_tools.utils import notice_identity
from doc_tools.utils.ltb_candidates import ltb_candidates, render_candidate_block
from doc_tools.utils import table_text_layer as text_layer
from doc_tools.utils import text_layer_health
from doc_tools.utils import parts_text_list
from doc_tools.utils import witness_regions
from doc_tools.utils.sustainment_merge import (
    header_to_dict, part_to_dict, dequote_parts, dedup_parts, reconcile_ltb, clean_replacements,
    build_review_items, validate_count, empty_header,
)

# Telemetry (invincible-agent ADR-0038) — the thin seam lives in doc_tools.telemetry so the mapping
# and the projected-values contract can be unit-tested without the plugin's heavy
# imports (that test is the vocabulary-owner truth check). When the leaf / Langfuse
# is absent these are no-ops, so file-mode keeps its zero-Langfuse-dependency.
from doc_tools.telemetry import traced, set_trace_standard, observed_trace, MAPPING, build_trace_values


# --------------------------------------------------------------------------- #
# Mirror models (carry _source, revision, doc_level_ltb_date + the review lane)
# --------------------------------------------------------------------------- #
class PartImpact(BaseModel):
    affected_mpn: str
    affected_mpn_source: Optional[str] = None
    replacement_mpn: Optional[str] = None
    replacement_mpn_source: Optional[str] = None
    # The CUSTOMER's own id for this row's affected part: an alias, never a replacement and
    # never a second affected part. Row field + review surface ONLY -- deliberately absent
    # from every graph write below (component IRIs are shared across notices, so a wrongly
    # written alias could not be withdrawn).
    customer_mpn: Optional[str] = None
    customer_mpn_source: Optional[str] = None
    ltb_date: Optional[str] = None
    ltb_date_source: Optional[str] = None


class SustainmentNotice(BaseModel):
    doc_id: str
    doc_type: str
    revision: Optional[str] = None
    pub_date: str
    mfr: str
    # Optional with a None default: an absent parent is the common case, and the notice
    # that forced this field (EOL-36) is itself one where the parent is real but unnamed.
    mfr_parent: Optional[str] = None
    categories: List[str]
    summary: str
    doc_level_ltb_date: Optional[str] = None
    impacted_parts: List[PartImpact]


class SustainmentAugmentation(BaseModel):
    notice: SustainmentNotice
    review: dict = Field(default_factory=dict)          # review.json payload
    needs_review: bool = False
    review_reasons: List[str] = Field(default_factory=list)
    stats: dict = Field(default_factory=dict)           # router / coverage instrumentation


def _fetch_image_b64(s3_client, s3_url: str):
    """('image/png'|'image/jpeg', base64str) for an s3://bucket/key crop, or (None, None).

    base64 (not a URL) so the image is portable across Ollama / LiteLLM / vLLM /
    OpenAI — the backend never has to fetch it.
    """
    if not s3_url or not str(s3_url).startswith("s3://"):
        return None, None
    _, _, rest = str(s3_url).partition("s3://")
    bkt, _, key = rest.partition("/")
    try:
        data = s3_client.get_object(Bucket=bkt, Key=key)["Body"].read()
    except Exception as e:  # noqa: BLE001
        print(f"[SustainmentPlugin] failed to fetch crop {s3_url}: {e}")
        return None, None
    import base64
    ext = os.path.splitext(key)[1].lower()
    media = "image/jpeg" if ext in (".jpg", ".jpeg") else "image/png"
    return media, base64.b64encode(data).decode("ascii")


# How many times a FAST REJECTION is re-sent. Not attempts -- retries, so the bound is
# `1 + N` calls.
#
# REGION: raised from 1 to 3 on the architect's order of 2026-11-17. The measured
# rejection rate is one fire in three (see `_read_one_region`), so one retry still loses
# a region read on about 1 fire in 9 and the lost field is `mfr`, which the corpus gate
# then sees move between fires. Four calls take it to ~1 in 81 on the same arithmetic.
# The cost of the extra calls is small for the reason the retry is safe at all: a
# rejection comes back FAST, and a slow failure (a timeout) is never retried, so the
# worst case this bound adds is three quick 400s, not three 300 s stalls.
#
# PARTS: deliberately left at 1. The same host behaviour is measured there
# (`_extract_parts_once`), but the 2026-11-17 order is scoped to the region read and a
# parts crop is the expensive call -- raising it is its own change, wanting its own
# evidence.
REGION_READ_RETRIES = 3
PARTS_CROP_RETRIES = 1


def _is_vision_timeout(exc: BaseException) -> bool:
    """Is this the ~300 s server-side stall rather than a fast rejection?

    ONE reader for both call sites, so they cannot disagree about what a timeout is --
    the property their docstrings have claimed of each other since the retries were
    added. Discriminates on the CLASS NAME rather than an imported type: BAML's error
    hierarchy is vendored and generated, and importing from it here would couple the
    retry to a module the tests cannot construct (see `_FakeB.RAISE_TIMEOUT` in
    `tests/test_second_witness_wiring.py`, which fakes a timeout by name for exactly
    this reason).
    """
    return "timeout" in type(exc).__name__.lower()


def _call_with_bounded_retries(call, *, retries: int, what: str):
    """`call()`, re-sent up to `retries` times on a FAST REJECTION only.

    Returns whatever `call()` returns. Raises if the last attempt raises, and raises
    IMMEDIATELY on a timeout without consuming the budget -- so a caller that counts a
    failure still counts exactly one. `call` must build its own per-attempt options
    where that matters (the parts path needs a fresh collector per attempt).
    """
    for attempt in range(1, retries + 2):
        try:
            return call()
        except Exception as e:  # noqa: BLE001
            if _is_vision_timeout(e) or attempt == retries + 1:
                raise
            print(f"[SustainmentPlugin] {what}: attempt {attempt} of {retries + 1} "
                  f"failed ({e}) — re-sending the SAME bytes, which is the measured "
                  f"shape of this failure")


def _read_one_region(b, Image, media: str, b64: str, instructions: str, name: str):
    """ONE region read, with a BOUNDED retry, and the retry is measured rather than hopeful.

    The vision host returns `400 Bad Request: Failed to load image or audio file` on
    crops it accepts perfectly well seconds later. Measured 2026-10-01 against the
    sandbox host: the header-block crop built ONCE and sent EIGHT times -- byte-identical
    input, same sha256, a valid JPEG that decodes locally at 2392x729 -- succeeded on
    every call in a tight loop, while the same crop built the same way lost one fire in
    three to a 400. So the rejection is not a property of the image, and a second attempt
    is the correct response rather than a guess.

    The bound is `REGION_READ_RETRIES` (3 since 2026-11-17, was 1): at a measured one in
    three, a single retry still loses the region on roughly one fire in nine, and what it
    loses is the header field the corpus gate then reports as unstable.

    This matters more than a corroborator's retry would: the region now SUPPLIES the
    header value, so dropping it does not weaken a check, it publishes the damaged text
    layer's reading (`TE Connecvity`, and a print stamp for a notice date).

    A TIMEOUT is NOT retried. There is a hard ~300s server-side ceiling that is not ours
    and not configurable from this repo, and retrying into it turns a 300s stall into a
    600s one for the same answer. Only a fast rejection earns another call.

    The parts crop has the same retry in `_extract_parts_once` with its own bound; both
    go through `_call_with_bounded_retries`, so they cannot disagree about what a timeout
    is.
    """
    def _attempt():
        return b.ReadRegion(region_image=Image.from_base64(media, b64),
                            system_instructions=instructions,
                            baml_options=_vision_call_opts()[0])

    return _call_with_bounded_retries(_attempt, retries=REGION_READ_RETRIES,
                                      what=f"region {name}")


def _extract_parts_once(b, ocr, html, images, prompt):
    """ONE `ExtractParts` crop read, with ONE retry on a fast rejection. Returns
    `(res, collector)` for the attempt that answered.

    Same retry as `_read_one_region`, for the same measured host behaviour: onsemi_Generic_
    IPCN25300X.pdf lost 17 parts in the 2026-10-26 09:33Z gate run (fire 2) when the sixth
    `ExtractParts` call -- the one crop carrying 17 of its 19 MPNs -- came back HTTP 400
    `Failed to load image or audio file`, 0 rows, 2/19, `crops_failed=1`. The crop geometry
    was identical in all six fires of the two runs, so the rejection is not a property of
    the image, and the parts path used to accept whatever the first call returned.

    A fresh `_vision_call_opts()` is built PER ATTEMPT: a reused collector would report the
    first attempt's token usage against the second attempt's rows, and
    `_vision_output_tokens` drives the truncation decision.

    A TIMEOUT is NOT retried. There is a hard ~300s server-side ceiling that is not ours,
    and retrying into it turns a 300s stall into a 600s one for the same answer; it is
    detected by the same reader `_read_one_region` uses (`_is_vision_timeout`), so the
    two cannot disagree. If the last attempt also raises, it propagates and the caller
    counts the crop failed, which is the correct outcome.

    The bound is `PARTS_CROP_RETRIES` and is still ONE: the 2026-11-17 order that raised
    the region bound to three is scoped to the region read, and this is the expensive
    call.
    """
    def _attempt():
        opts, collector = _vision_call_opts()
        res = b.ExtractParts(ocr_text=ocr, html_table=html, table_images=images,
                             system_instructions=prompt, baml_options=opts)
        return res, collector

    return _call_with_bounded_retries(_attempt, retries=PARTS_CROP_RETRIES,
                                      what="ExtractParts")


def _best_declined_grid(declines_by_page, page_no):
    """The declined grid on `page_no` with the most rows, or None. Only declines at or
    above MIN_ROW_SHORT_BASELINE count.

    ONE definition of "what tier 1 counted on this page", used by BOTH the in-loop
    re-sample of a short crop and the post-loop row-short detector, so a crop can never
    be re-sampled against one number and then judged against another.
    """
    ds = [d for d in (declines_by_page.get(page_no) or [])
          if (d.get("n_rows") or 0) >= MIN_ROW_SHORT_BASELINE]
    return max(ds, key=lambda d: d["n_rows"]) if ds else None


def _crop_region_b64(s3_client, s3_url: str, region: dict):
    """('image/jpeg', base64str) for ONE region cut out of a stored page render.

    The crop happens HERE, at witness time, rather than at ingest: the regions are
    located from the text layer's element geometry, which the plugin has in process, so
    cropping on demand needs no new ingest artifact and no re-ingest to change which
    regions get asked about. The stored page raster is the only input.

    Re-encoded at quality 95 rather than the page's own 85 because this is the detail
    read; the page is already a JPEG, and compounding a second lossy pass at 85 over the
    small text this crop exists to make legible is exactly the wrong place to save bytes.

    Returns (None, None) on anything unexpected -- a missing render, a page whose
    dimensions disagree with the text layer's, a degenerate box -- so the caller loses
    this one region and keeps the others.
    """
    if not s3_url or not str(s3_url).startswith("s3://"):
        return None, None
    _, _, rest = str(s3_url).partition("s3://")
    bkt, _, key = rest.partition("/")
    try:
        data = s3_client.get_object(Bucket=bkt, Key=key)["Body"].read()
    except Exception as e:  # noqa: BLE001
        print(f"[SustainmentPlugin] failed to fetch page render {s3_url}: {e}")
        return None, None
    import base64
    try:
        from PIL import Image as PILImage
        with PILImage.open(io.BytesIO(data)) as img:
            box = witness_regions.region_pixel_box(region, img.width, img.height)
            if not box:
                print(f"[SustainmentPlugin] region {region.get('name')}: no usable crop "
                      f"box in a {img.width}x{img.height} render (the page raster and the "
                      f"text layer disagree about the page shape)")
                return None, None
            crop = img.convert("RGB").crop(box)
            buf = io.BytesIO()
            crop.save(buf, format="JPEG", quality=95)
    except Exception as e:  # noqa: BLE001
        print(f"[SustainmentPlugin] failed to crop region {region.get('name')} "
              f"from {s3_url}: {e}")
        return None, None
    return "image/jpeg", base64.b64encode(buf.getvalue()).decode("ascii")


# Output BOUND for the vision pass. MEASURED at both ends (Diodes PCN 2683, 2026-07-29/30):
#
#   * RUNAWAY IS REAL: the dense tables (37 and 41 rows) do not converge. Locally they blew
#     past 6000 tokens still generating; the WORK vLLM log shows ~6.5 MINUTES of continuous
#     output on one crop (~16,000+ tokens) at `Running: 1 reqs, Waiting: 0` — so it is the
#     decode, not queueing.
#   * THE BUDGET IS SMALL: work generates at ~46 tok/s (observed, single-stream 31B), and
#     LiteLLM cuts the client off at 60s. That is a ceiling of ~2,700 tokens — far less than
#     the "H200 is fast so tokens are cheap" intuition suggests.
#
# So the bound must satisfy: (prefill + max_tokens/throughput) < the infra timeout. At
# 46 tok/s with a 60s ceiling and a few seconds of prefill, 2048 lands near ~45s and
# COMPLETES; 4096 would need ~89s and would still be killed — a cap that never fires is
# not a cap. Tune VISION_MAX_TOKENS per deployment: it is a function of that deployment's
# throughput and timeout, not a universal constant.
#
# NB a legitimately huge table can exceed this (Diodes p3 is THREE (EOL, Replacement)
# column-pairs per row => ~111 parts => ~3,900 tokens, which simply does not fit in a 60s
# 46 tok/s budget). That is correct behaviour here: it truncates, is DETECTED, and the
# reviewer is told parts may be missing — instead of 3x60s of retries and an opaque
# timeout. Actually EXTRACTING those parts wants the text-layer path (these notices are
# born-digital; pdfplumber reads the same tables exactly, in under a second), not a
# bigger token budget.
#
# MEASURED ELSEWHERE, 2026-09-22 — the "per deployment" caveat above is not
# hypothetical, and the sandbox is the worked example. Against Ollama on a
# discrete Radeon (no LiteLLM, 600s client timeout, 17-21 tok/s measured over 8
# crops) the binding constraint is ~12,000 tokens, not ~2,700, and the two
# densest crops in the corpus emit 2,840 and 3,472 tokens. There 2048 truncated
# both: PCN23-002 returned 0 of 18 parts and onsemi_Generic_IPCN25300X 2 of 19.
# values-sandbox.yaml therefore sets 8192. This default is deliberately NOT
# changed — it is right for the 46 tok/s + 60s deployment described above, and
# the two deployments disagree by 4x on throughput and 10x on timeout.
VISION_MAX_TOKENS = int(os.getenv("VISION_MAX_TOKENS", "2048"))

# Greedy decoding for the HEADER pass. NOT a tuning knob -- an identity requirement.
#
# `ExtractHeader` (client `LLM`, gpt-oss) reads the SAME 1713 input tokens every fire and
# answers differently. On `EOL-36_BYV34-400,-BYV34-500` it produced `mfr` = "TT Electronics"
# against a SEMELAB document -- a value that is not in the PDF at all -- and flipped
# `doc_type` PCN/PDN/PCN across repeated fires on identical input. The client set no
# temperature, so the server default applied and the call SAMPLED; a sampled header means
# doc_id, mfr and doc_type -- all identity/routing fields -- can come back different on a
# re-run of the same document.
#
# Deliberately NOT env-overridable, same reasoning as `VISION_TEMPERATURE` would be: an env
# knob is a way for the pin to be quietly undone in the one environment where it matters.
HEADER_TEMPERATURE = 0

# Request bound for the HEADER pass, in milliseconds.
#
# Measured on the 10-19 nightly: 15/15 ExtractHeader calls returned in 19 274-36 300 ms,
# so the healthy p100 is 36 300 ms and 90 s is ~2.5x the healthy worst case. The observed
# cut was 300 001-300 008 ms against a fire budget of 2 794-3 201 s -- i.e. ~10% of a fire
# spent returning nothing.
#
# A SEPARATE key from `LLM_REQUEST_TIMEOUT_MS` because that one is shared with the vision
# client, whose `VISION_MAX_TOKENS` sizing (charts/doc-tools/values-sandbox.yaml) depends
# on the 600 s default: lowering the shared key would convert a DETECTED vision truncation
# into an undetected vision timeout.
HEADER_TIMEOUT_MS_DEFAULT = 90_000

# Seed for the HEADER pass.
#
# Temperature 0 alone left three fires disagreeing on byte-identical input. A seed removes
# one source of that and does NOT make the call deterministic -- a probe at temperature 0
# with seed 0 still produced three different outputs. One variable removed, not a
# determinism guarantee.
HEADER_SEED = 0

# Greedy decoding for the parts pass. NOT a tuning knob -- an identity requirement.
#
# Measured 2026-09-27 on pin sha256:0136991e: `ADI_PDN_23_0120` emitted 'AD7873ACPZ' in
# one corpus run and '7873ACPZ' in two others from BYTE-IDENTICAL input -- same prompt,
# 1299 in-tokens in all three, and that notice has no tier-1 activity at all, so no code
# path differed between the runs. The client set no temperature, so the server default
# applied and the call SAMPLED.
#
# That makes a corpus score a draw rather than a measurement: 898/898 can pass or fail on
# unchanged code, and a gate that happens to land heads is worse than no gate, because it
# certifies whatever was sampled. Every "898/898" recorded before this date is one sample,
# not a property of the extractor.
#
# Why this notice is sampling-sensitive at all: its stored table cell is CLIPPED on the
# left edge -- the header reads 'del' for 'Model', the cell reads '7873ACPZ' for
# 'AD7873ACPZ' -- so the model must RECOVER two missing characters from context. Greedy
# decoding makes that recovery repeatable; it does not make it correct. The clipping is
# the real defect and is fixed separately.
#
# Deliberately NOT env-overridable, unlike the cap above: an env knob is a way for the
# gate to be quietly unpinned in the one environment where it matters.
#
# The closing note here used to read that the text client (`client<llm> LLM` in
# baml_src/main.baml) "still samples ... named in the PR rather than changed here". It is
# now pinned too -- see HEADER_TEMPERATURE above -- because leaving it sampling produced a
# fabricated manufacturer. Neither client is pinned in main.baml: both are built at runtime
# through `baml_py.ClientRegistry`, so no other domain sharing `LLM` is affected.
VISION_TEMPERATURE = 0

# Seed for the VISION pass, on the architect's order of 2026-11-17.
#
# The vision client was the LAST sampling path in this repo with a temperature pinned and
# no seed, and it is the one that decides a header field: on a degraded text layer `mfr`
# is published only if `ReadRegion` -- this client -- corroborates it, and the two
# non-corroborating branches of `require_mfr_witness_agreement` both write null. So a
# document whose bytes never change got `mfr` or null depending on one unseeded call.
# Measured over six fires of two images (2026-11-11 and 2026-11-15): everything
# deterministic was identical -- parts 512/512, crop seal identical, 3 of 10 documents
# degraded every time -- while TYC's written `mfr` read
# `TE Connectivity | null | TE Connectivity` from IDENTICAL raw text-layer input in fires
# 1 and 2.
#
# Same caveat as HEADER_SEED, and it is not a formality: temperature 0 WITH seed 0 still
# produced three different outputs on the header client. One variable removed, not a
# determinism guarantee -- and the host-level 400 this repo also retries (see
# `_read_one_region`) is a separate cause that a seed cannot touch.
#
# Deliberately NOT env-overridable, for the reason the temperature above is not.
VISION_SEED = 0

# Early warning for the bound above. Truncation is only detectable AT the cap, by
# which point rows are already lost; a crop that emits close to the cap is the last
# observable state before that happens, and the ratio is the ONLY signal available
# ahead of the loss. A denser table than any yet seen would cross the cap silently
# otherwise — it fails open, so nothing would be raised. 0.85 comes from the
# measured corpus: the densest crop emits 3,472 tokens, which is 85% of 4096 and
# 42% of the 8192 the sandbox now sets, so a crop at or above this ratio is outside
# everything that has been observed and is worth a human look.
VISION_NEAR_CAP_RATIO = float(os.getenv("VISION_NEAR_CAP_RATIO", "0.85"))

# The row-short cross-check's baseline floor. A DECLINED grid is, by definition, one
# whose columns could not be decided — `n_rows` is a lower bound salvaged from an
# otherwise-discarded table, not a confident count. Below this many rows that count is
# not strong enough evidence to accuse the vision pass of dropping something: measured
# 2026-09-23, three findings on onsemi_Generic_IPCN25300X (tier1 1 vs vision 0, tier1 4
# vs vision 0 x2) were all noise from thin declines (n_rows 1 and 4) on pages vision read
# correctly. This is a DELIBERATE threshold that trades detecting small shortfalls for
# not manufacturing false ones — a real 2-or-3-row loss below the floor goes unflagged.
MIN_ROW_SHORT_BASELINE = 5


# THE PCN24-029 ROUTER GAP. That notice prints a single MPN, `TC4-1TX+`, under the label
# "MODELS AFFECTED" with no table at all — not a borderless table unstructured missed, an
# honest absence of one. `provenance.table_elements` therefore returns zero Table
# elements, the router's `elif not tables:` branch takes the header-only path, and vision
# is never invoked. The document's only part number is silently lost with nothing to flag
# it: no crop failed, because no crop was ever attempted.
#
# Vocabulary, not a regex on the MPN alone, because an MPN-shaped token appears in plenty
# of table-less prose that carries no affected part (a revision string, a date code, a
# document number) — see AFFECTED_HEADERS in table_text_layer.py for the same design
# choice applied to column headers. A label is what turns "this text contains an
# alphanumeric token" into "this document is ADVERTISING an affected part".
# The vocabulary lives in doc_tools/utils/parts_text_list.py (AFFECTED_HEADING_RE), a
# widening of the former eight-string tuple that also admits "Affected ADI Models".


def _has_part_shaped_text(full_text: str) -> bool:
    """True only when full_text BOTH names an affected-parts section AND carries at
    least one MPN-shaped token — the gate that routes a table-less document like
    PCN24-029 to vision instead of silently taking the header-only path.

    BOTH conditions are required, and this gate is deliberately TIGHT rather than loose:
    every table-less document that passes it costs a FULL vision call (~100s measured on
    the deployed endpoint — see VISION_MAX_TOKENS above), so a loose gate turns every
    ordinary header-only notice — the common case, a process-change notification with no
    parts list at all — into a slow one for nothing. The label is what distinguishes "this
    document advertises affected parts" from "this document merely contains alphanumeric
    tokens": a document number, a revision code or a footer date-stamp all look exactly
    like an MPN to a plausibility floor that only checks shape.
    """
    text = full_text or ""
    if not parts_text_list.names_affected_section(text):
        return False
    for token in re.split(r"[\s,]+", text):
        token = token.strip()
        # A LETTER **and** a digit, not `looks_like_mpn` alone. That helper's floor is
        # "contains a digit", which is the right floor for a cell already known to sit in
        # a parts column but far too low here, where the candidate is any whitespace-
        # delimited token in the whole document: `2026` clears it, and so does every page
        # number, revision count and date fragment on the page. Requiring both classes of
        # character is what actually implements the tightness this gate is FOR — `TC4-1TX+`
        # passes, a bare year does not.
        if (len(token) >= 4 and text_layer.looks_like_mpn(token)
                and any(ch.isalpha() for ch in token)):
            return True
    return False


def _text_list_pages(manifest, s3_client, bucket, full_text):
    """[(page_number, text)] for the text-list salvage. Per page when the source PDF can be
    opened (so rows carry text_layer_page); on ANY failure, [(None, full_text)]. Never raises."""
    fallback = [(None, full_text or "")]
    try:
        key = (manifest or {}).get("source_key")
        if not key or s3_client is None or not bucket:
            return fallback
        import pdfplumber  # noqa: PLC0415 — heavy import, only on this path
        body = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()
        out = []
        with pdfplumber.open(io.BytesIO(body)) as pdf:
            for pno, page in enumerate(pdf.pages, start=1):
                out.append((pno, page.extract_text() or ""))
        return out or fallback
    except Exception:  # noqa: BLE001
        return fallback


def _vision_call_opts():
    """(baml_options, collector) for the VISION pass: an output bound + truncation detection.

    Returns a collector because BAML **FAILS OPEN** on a truncated response — verified
    against the live model: a response cut at the cap raised NOTHING and returned a
    short/empty list. So a bound WITHOUT a truncation check would silently hand back
    "25 of 41 parts" as though it were the whole table — fabricated completeness, the
    exact laundering the review chain exists to prevent. The caller MUST treat a
    truncated call as a FAILED crop (see _extract_parts).

    `finish_reason` is not exposed by the collector for this provider, so truncation is
    detected as `usage.output_tokens >= VISION_MAX_TOKENS` — provider-independent and
    using what IS observable.

    The bound is applied via ClientRegistry rather than in `main.baml` DELIBERATELY: it
    keeps ONE source of truth (this constant) for both the cap and the check, and avoids
    the BAML deploy seam where an edited .baml is not live until `baml-cli generate` runs.
    """
    from baml_py import AbortController, ClientRegistry, Collector
    ms = int(os.getenv("LLM_REQUEST_TIMEOUT_MS", "600000"))
    cr = ClientRegistry()
    cr.add_llm_client("VisionBounded", "openai-generic", {
        "base_url": os.environ.get("VISION_LLM_BASE_URL", ""),
        "api_key": os.environ.get("VISION_LLM_API_KEY", "") or "any",
        "model": os.environ.get("VISION_LLM_MODEL", ""),
        "max_tokens": VISION_MAX_TOKENS,
        "temperature": VISION_TEMPERATURE,
        # TOP LEVEL, not inside a nested `options` dict: `seed` is a standard
        # OpenAI-compatible REQUEST parameter, and the nesting on the header client is
        # the Ollama `num_ctx` passthrough, not where a request parameter goes. See
        # VISION_SEED for what this does and does not buy.
        "seed": VISION_SEED,
    })
    cr.set_primary("VisionBounded")
    collector = Collector(name="vision")
    return ({"abort_controller": AbortController(timeout_ms=ms),
             "client_registry": cr, "collector": collector}, collector)


def _vision_output_tokens(collector) -> Optional[int]:
    """Output tokens of the collector's last call, or None if unavailable (never raises —
    a missing usage figure must not itself break an extraction)."""
    try:
        return collector.last.usage.output_tokens
    except Exception:  # noqa: BLE001
        return None


def _baml_call_opts() -> dict:
    """Fresh BAML call options with a generous request timeout.

    Dense-table vision extraction on a 31B model is slow and was 408-timing-out
    on multi-row crops under the default request ceiling. AbortController is
    single-use ('once aborted, forever aborted'), so build a fresh one per call.
    Tunable via LLM_REQUEST_TIMEOUT_MS (default 600000 = 10 min).
    """
    from baml_py import AbortController
    ms = int(os.getenv("LLM_REQUEST_TIMEOUT_MS", "600000"))
    return {"abort_controller": AbortController(timeout_ms=ms)}


def _header_call_opts() -> dict:
    """BAML call options for the HEADER pass: greedy decoding via ClientRegistry.

    Fixes two observed defects, both from the SAME root cause (an un-pinned temperature
    on identical 1713-token input): a fabricated `mfr` ("TT Electronics" against a
    SEMELAB document — not present anywhere in the PDF), and `doc_type` flipping
    PCN/PDN/PCN across repeated fires with nothing about the document changed.

    The bound is applied via ClientRegistry rather than in `main.baml`, for the SAME
    reason as `_vision_call_opts`: it keeps the pin live on pod restart, with no
    `baml-cli generate` deploy seam between an edited `.baml` file and the running
    pod. `main.baml`'s declared `client<llm> LLM` block is mirrored here field-for-field
    (including the Ollama-only `num_ctx` passthrough) so registering this client does
    not silently drop config the declared one carries.

    No Collector: unlike the vision pass, there is no truncation check on this pass.
    """
    from baml_py import AbortController, ClientRegistry
    ms = header_bound_ms()
    cr = ClientRegistry()
    options = {
        "base_url": os.environ.get("LLM_BASE_URL", ""),
        "api_key": os.environ.get("LLM_API_KEY", "") or "any",
        "model": os.environ.get("LLM_MODEL", ""),
        "temperature": HEADER_TEMPERATURE,
        # `seed` is a standard OpenAI-compatible REQUEST parameter and belongs at the top
        # level, NOT inside the nested `options` dict below (that nesting is the Ollama
        # `num_ctx` passthrough). See HEADER_SEED: one variable removed, not determinism.
        "seed": HEADER_SEED,
    }
    num_ctx = os.environ.get("LLM_NUM_CTX")
    if num_ctx:
        try:
            options["options"] = {"num_ctx": int(num_ctx)}
        except ValueError:
            pass
    cr.add_llm_client("HeaderBounded", "openai-generic", options)
    cr.set_primary("HeaderBounded")
    return {"abort_controller": AbortController(timeout_ms=ms), "client_registry": cr}


# How much of the bound a cancelled header pass must have burned for the cancel to be
# OURS.
#
# The three origins the architect named -- a client disconnect, a task-group cancel from
# a sibling failure, a cancellation token shared with a stage that finished early -- are
# all EARLY: they fire when their triggering event happens, at no particular elapsed
# time. `_header_call_opts`' AbortController fires at `header_bound_ms()` and nowhere
# else. So elapsed-against-the-bound separates them, and elapsed is the measurement
# NOTHING recorded before this: `stats` carried no header timing at all, and the reason
# the plugin wrote was the time-free `header pass failed: AbortError` -- byte-identical
# on `onsemi_Generic_IPCN25300X` (2026-10-25 fire) and on 24_0003, so the persisted
# record alone cannot tell the origins apart on either case. (That reason now reads
# `header pass failed: call_cancelled — ...` plus the elapsed detail this block
# classifies; the origin is in `stats["header_pass"]`, and the point stands that the
# 2026-10-25 record could not have told them apart.)
#
# Measured on the 2026-10-25 fire by subtraction from the BAML log, because nothing
# recorded it directly: the last timestamped line before the cancelled notice is
# 03:34:15.694 and the cancel is 03:35:45.903 -- a 90.2 s gap against a 90 000 ms bound.
# The nine healthy calls in that same fire returned in 19 139-55 016 ms. So that cancel
# was our own ceiling, not anything external, and the bound is ~1.6x the healthy worst
# case rather than the ~2.5x `HEADER_TIMEOUT_MS_DEFAULT`'s comment claims from the 10-19
# nightly. 0.9 of the bound, not 1.0: the elapsed measured here starts before BAML's own
# clock does (the stub is explicit that "the timeout will only start AFTER the object is
# passed to a BAML function"), so our figure is the bound PLUS setup, never less, and the
# margin exists for the opposite direction -- a cancel at 81 s with a 55 s healthy worst
# case is still ours, not a disconnect.
_CANCEL_AT_BOUND_FRACTION = 0.9


def header_bound_ms() -> int:
    """The header pass's request bound, read exactly as `_header_call_opts` reads it.

    One reader for both sites: the classification below is only meaningful against the
    bound the call was actually made with, so a drift between the two would silently
    turn every cancel into an `early_cancel`.
    """
    return int(os.getenv("HEADER_REQUEST_TIMEOUT_MS", str(HEADER_TIMEOUT_MS_DEFAULT)))


def looks_cancelled(exc: BaseException) -> bool:
    """Was the header pass CANCELLED rather than answered or refused?

    Matched on the exception TYPE first, because the message carries nothing: the live
    cut surfaced as `AbortError` whose `str()` is the bare string `AbortError` -- no
    elapsed, no cause, no "operation cancelled". That is why the message check is a
    fallback and not the test, and why `tests/test_mfr_survives_a_cut_header.py` can
    stand in with a `TimeoutError`: both are the same class of event here.
    """
    name = type(exc).__name__.lower()
    if "abort" in name or "cancel" in name or "timeout" in name:
        return True
    text = str(exc).lower()
    return any(m in text for m in ("abort", "cancelled", "canceled", "timed out"))


def classify_header_cancel(elapsed_ms: int, bound_ms: int) -> str:
    """`client_bound` if the cancel landed at our own ceiling, `early_cancel` if not.

    `early_cancel` is the interesting verdict and the one the architect's three
    hypotheses predict: a cancel arriving well inside the bound was raised by something
    other than our AbortController, and the elapsed time recorded beside it is the
    evidence for which something.
    """
    if bound_ms > 0 and elapsed_ms >= bound_ms * _CANCEL_AT_BOUND_FRACTION:
        return "client_bound"
    return "early_cancel"


def _grid_to_text(grid: List[List[Any]]) -> str:
    """A tab-separated rendering of a declined grid in which every index the model is asked
    to return is PRINTED IN THE TEXT rather than counted.

    Data columns are headed `c0 c1 c2 …`, and each row is labelled `[row N]`. Both halves
    are load-bearing:

    - The row label MUST NOT read as a data column. The first version of this function put
      a bare `str(i)` in the leading tab-separated field, which shows the model a table
      whose first column is the row number — an open invitation to answer `1` for the FIRST
      data column. That off-by-one would silently hand back the replacement column as
      `affected_col`, mispairing every row, and NO test can catch it: the label call is
      stubbed in tests, so the defect lives only in the wording the model actually sees.
    - A printed `cN` heading means `affected_col` is READ OFF the grid instead of inferred
      by counting, which is the difference between a model that miscounts and a model that
      copies.

    `n_cols`, `_valid_grid_roles` and the emission loop in `_extract_parts` are all
    DATA-relative (`row[affected_col]`), so this rendering is the single place the two
    conventions could drift apart. `tests/test_grid_forwarding_seal.py` pins the contract.
    """
    n_cols = max((len(r) for r in grid), default=0)
    lines = ["[row]\t" + "\t".join(f"c{j}" for j in range(n_cols))]
    for i, row in enumerate(grid):
        cells = [(c or "").strip() for c in row] + [""] * (n_cols - len(row))
        lines.append(f"[row {i}]\t" + "\t".join(cells))
    return "\n".join(lines)


def _valid_grid_roles(roles: Any, n_cols: int) -> bool:
    """True when every column index `LabelGridColumns` returned is IN RANGE of the grid it
    was given. A model can name a column that does not exist (miscounting, or echoing a
    stale n_cols); trusting that would either read garbage out of the wrong column or raise
    a plain IndexError deep in the row-emission loop. Checked up front and treated as a
    label failure (falls back to the pixel path) rather than either of those.

    `header_rows` is deliberately NOT validated here — per the spec, an out-of-range header
    row index is silently ignored at emission time rather than failing the whole label.

    A NULL `affected_col` is NOT an invalid label and is not rejected here: it is the
    model declining the table, handled separately by the caller. See
    `_GRID_NO_PARTS_COL_NOTE`.
    """
    if roles.affected_col is None:
        return True
    if not (0 <= roles.affected_col < n_cols):
        return False
    for col in (roles.replacement_col, roles.customer_col, roles.ltb_date_col):
        if col is not None and not (0 <= col < n_cols):
            return False
    return True


# Why `affected_col` is allowed to come back NULL.
#
# Measured on the 9-notice corpus at pin sha256:0136991e (507013f), which scored
# 897/898 where the previous pin scored 898/898. The single regression:
# onsemi_Generic_IPCN25300X emitted `'20kAlSiCu, 40kAlSi'` — a wire-bond material — as
# an affected MPN. The label call's own `reason` explained exactly why: "'Before Change
# Description' in c3 (affected state) and 'After Change Description' in c4". That table
# is a CHANGE-DESCRIPTION table. It has no parts column at all.
#
# The model was not wrong; it was not ALLOWED to be right. `affected_col` was a required
# int and the prompt said "Always pick your best candidate, even if you are not fully
# certain", so a declined non-parts table could only ever produce a guess, and the grid
# then faithfully emitted whatever sat in the guessed column. That is the SAME defect
# this whole feature was built to fix, one tier along: tier 1 could not say "declined"
# and returned [], so tier 2 could not say "no parts here" and returned a row.
#
# `looks_like_mpn` is not the fix. It let this string through (it has one space and 18
# characters, under `_is_prose_cell`'s 3-space/30-char thresholds), and tightening a
# predicate that tier 1 uses everywhere to catch one wire-bond alloy trades a precision
# bug for a recall risk across all 898 parts.
#
# So: null `affected_col` means "this table has no affected-part column". The page then
# DEGRADES TO THE PIXEL PATH rather than emitting nothing, which is deliberate and
# recall-safe — the pixel path is what ran before grid forwarding existed and what
# scored 898/898, and on this very table it correctly returned []. A model wrongly
# declining a real parts table therefore costs a vision call, never a row.
_GRID_NO_PARTS_COL_NOTE = __doc__


# --------------------------------------------------------------------------- #
# Plugin
# --------------------------------------------------------------------------- #
class SustainmentPlugin(AugmentationPlugin):
    """PCN/PDN two-pass extraction with a router, merge, validation + review lane."""

    # The prompt files this plugin's extraction actually uses. Declared here so
    # AugmentationPlugin._ensure_prompts_available (called once, at the top of
    # process_fulltext below) can validate BOTH exist up front and name every
    # missing one at once, rather than discovering a missing prompt lazily, deep
    # inside a per-document extraction call that a broad handler is waiting to
    # degrade instead of raise.
    REQUIRED_PROMPT_FILES = [
        "prompts/sustainment_header_instructions.md",
        "prompts/sustainment_parts_instructions.md",
        "prompts/sustainment_grid_columns_instructions.md",
        "prompts/sustainment_transcribe_page.md",
        "prompts/sustainment_read_region.md",
    ]

    @traced(name="extract header (gpt-oss)")
    def _extract_header(self, full_text: str):
        from doc_tools.baml_client.sync_client import b
        prompt = self._get_dynamic_prompt(
            prompt_name="sustainment_header_instructions",
            fallback_file="prompts/sustainment_header_instructions.md",
        )
        prompt += render_candidate_block(ltb_candidates(full_text))
        return b.ExtractHeader(doc=full_text, system_instructions=prompt,
                               baml_options=_header_call_opts())

    def _extract_header_once_more_if_cancelled(
            self, full_text: str, reasons: List[str],
            doc_flags: List[str]) -> Tuple[Any, dict]:
        """The header pass, retried ONCE when the first attempt was CANCELLED.

        This reverses half of `da7c1ee`'s refuse-never-retry contract, on the
        architect's order of 2026-10-24, and only the retry half: a cancelled pass is
        still REFUSED if the second attempt is cancelled too, and the text-layer arm
        still runs regardless, so nothing here weakens
        `tests/test_mfr_survives_a_cut_header.py`'s guarantee that a document which
        names its own manufacturer keeps `mfr` through a cut.

        Why the reversal is right on the measurement rather than on principle: the one
        cancel in the 2026-10-25 corpus fire cost `onsemi_Generic_IPCN25300X` its `mfr`
        -- scored `absent`, the single non-passing field of sixteen -- on a page the
        model had answered on every other fire. One cancelled attempt is not evidence
        that the next one fails; the nine healthy calls in that same fire returned in
        19.1-55.0 s, i.e. inside the bound with room, so a retry is the likely-to-answer
        move and not a hope. The cost it adds is bounded and paid only on a cancel: one
        extra attempt on one notice, at most `bound_ms` more.

        Retried on a CANCEL only. A pass that was answered badly -- a refusal, a 400, a
        malformed response -- gets no second attempt: nothing about it suggests a
        different outcome, and the order was specifically about a cancel.

        Returns `(header_or_None, record)`. `record` lands in `stats["header_pass"]` and
        is the first header TIMING anything in this pipeline persists.
        """
        bound_ms = header_bound_ms()
        attempts: List[dict] = []
        header = None
        for n in (1, 2):
            t0 = time.monotonic()
            try:
                header = self._extract_header(full_text)
                attempts.append({"n": n, "outcome": "ok",
                                 "elapsed_ms": int((time.monotonic() - t0) * 1000)})
                break
            except PromptUnavailableError:
                # A missing prompt file is a CONFIGURATION defect, not a per-document
                # extraction failure -- it affects every document identically and no
                # retry fixes it. The broad `except Exception` below exists to degrade
                # a genuine per-document failure (a vision timeout, a bad response); it
                # must not also absorb this, or a deployment error silently looks like
                # a normal 0-parts run. See
                # doc_tools/plugins/base.py::PromptUnavailableError.
                raise
            except Exception as e:  # noqa: BLE001
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                cancelled = looks_cancelled(e)
                code, message = classify_pass_failure(e, cancelled=cancelled)
                # TELEMETRY, which is where the ruling of 2026-11-18 puts the raw
                # text -- and the only place it existed before was the RECORD, so
                # this line is what keeps the diagnosis available at all.
                print("[SustainmentPlugin] header pass attempt %d failed (%s): %s"
                      % (n, code, telemetry_text(e)))
                attempts.append({
                    "n": n,
                    "outcome": "cancelled" if cancelled else "failed",
                    "elapsed_ms": elapsed_ms,
                    # The type name stays: it is a class name, not model output,
                    # and on the live cut it was the ONLY thing `str(e)` held.
                    "error_type": type(e).__name__,
                    # `"error": str(e)` stood here until 2026-11-18. `stats` is
                    # copied onto review.json (`semantic_assets.py`'s
                    # `review_payload["stats"]`), so that one key published the
                    # rendered prompt -- the document's own text -- and the
                    # model's reply into a record a person reads, whenever the
                    # raise was a BAML validation or finish-reason error.
                    "reason_code": code,
                    "reason": message,
                    "origin": (classify_header_cancel(elapsed_ms, bound_ms)
                               if cancelled else "error"),
                })
                header = None
                if not (cancelled and n == 1):
                    break
        last = attempts[-1]
        record = {
            "attempts": attempts,
            "bound_ms": bound_ms,
            "outcome": last["outcome"],
            "elapsed_ms": last["elapsed_ms"],
            "origin": last.get("origin"),
            "retried": len(attempts) > 1,
            "cut_then_recovered": len(attempts) > 1 and last["outcome"] == "ok",
        }
        if last["outcome"] == "ok":
            if record["cut_then_recovered"]:
                first = attempts[0]
                # Phrased WITHOUT the words "header pass failed" deliberately.
                # `scripts/pcn_corpus_gate.py`'s `_HEADER_WIDE_DECLARATION_MARKERS` matches
                # that phrase as a SUBSTRING of `review_reasons`, and a declaration
                # about the header buys that notice's header fields an exemption from
                # correctness in the gate. A pass that was cut and then ANSWERED has no
                # header problem to declare, so it must not claim the exemption -- its
                # fields are scored like anyone else's. The cut is still on the record,
                # here and in `stats["header_pass"]`.
                reasons.append(
                    "header pass cut after %d ms on attempt 1 of 2 (bound %d ms, "
                    "cancel origin %s); the retry answered in %d ms"
                    % (first["elapsed_ms"], bound_ms, first["origin"],
                       record["elapsed_ms"]))
            return header, record
        if last["outcome"] == "cancelled":
            detail = (" (cancelled after %d ms against a %d ms bound, cancel origin "
                      "%s; attempt %d of %d, and a cancelled first attempt is retried "
                      "once)" % (last["elapsed_ms"], bound_ms, last["origin"],
                                 last["n"], len(attempts)))
        else:
            detail = (" (after %d ms, attempt %d of %d; not a cancel, so not retried)"
                      % (last["elapsed_ms"], last["n"], len(attempts)))
        # The `header pass failed: ` prefix is kept EXACTLY as `da7c1ee` wrote it: the
        # gate matches it as a substring to see that the product declared a header
        # problem, and the detail is appended after it rather than woven into it.
        #
        # What follows the prefix changed on 2026-11-18, by ruling: a CODE and a
        # bounded message in place of `str(e)`. The prefix, the detail and the
        # declaration's meaning are untouched -- only the echo is gone.
        reasons.append("header pass failed: %s — %s%s"
                       % (last["reason_code"], last["reason"], detail))
        doc_flags.append("header extraction failed: %s — %s"
                         % (last["reason_code"], last["reason"]))
        return None, record

    def _extract_parts_text_layer(self, manifest: Optional[dict], s3_client,
                                  bucket: Optional[str]) -> Tuple[List[dict], dict]:
        """TIER 1: read the parts tables from the PDF's own TEXT LAYER (deterministic).

        These notices are born-digital — their tables are not pictures of tables. Measured
        on Diodes PCN 2683: the vision pass produced ZERO parts at work (runaway decode
        killed at 60s) while the text layer yielded 402 parts with exact per-cell bboxes
        in under a second. So vision is the FALLBACK for scans, not the default for text.

        Returns ([], stats) when the tier does not apply — no source PDF, no text layer,
        or no recognizable parts table — and the caller falls through to vision. Never
        raises: a tier-1 miss must degrade to tier 2, not fail the document.
        """
        stats = {"text_layer_pages": 0, "text_layer_parts": 0, "text_layer_used": False}
        key = (manifest or {}).get("source_key")
        if not key or s3_client is None or not bucket:
            return [], stats
        try:
            import pdfplumber  # noqa: PLC0415 — heavy import, only on the text-layer path
        except Exception as e:  # noqa: BLE001
            # LOUD, not silent. A missing tier-1 dependency means EVERY born-digital
            # document silently falls through to the vision path — which on dense tables
            # fabricates (measured: 84 invented MPNs, 100 of 111 real ones missed). A
            # quiet degrade here would hide a deployment error behind plausible garbage.
            print(f"[SustainmentPlugin] TEXT-LAYER TIER UNAVAILABLE — pdfplumber not importable "
                  f"({e}). Every born-digital notice will fall back to the vision pass, which is "
                  f"slower AND less accurate on dense tables. Install pdfplumber.")
            stats["text_layer_unavailable"] = True
            return [], stats
        try:
            body = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()
            parts: List[dict] = []
            declines: List[dict] = []
            with pdfplumber.open(io.BytesIO(body)) as pdf:
                def _born_digital_pages():
                    """(page_number, page) for the pages tier 1 can actually read."""
                    for pno, page in enumerate(pdf.pages, start=1):
                        if not text_layer.page_has_text_layer(page):
                            continue
                        stats["text_layer_pages"] += 1
                        yield pno, page
                # parts_and_declines_from_pages OWNS the page loop because a parts table
                # spanning pages prints its header only once: page 2 onwards is an
                # anonymous grid, and read per-page every column of an `EOL | Replacement`
                # continuation was emitted as a discontinued part (measured: 34% of one
                # notice's 402). It ALSO carries forward every table whose columns could
                # not be decided — that decline's row count is the router's only
                # independent check on the vision pass, so it must survive even when this
                # tier ends up producing zero parts (see the stats.update below).
                parts, declines = text_layer.parts_and_declines_from_pages(_born_digital_pages())
        except Exception as e:  # noqa: BLE001 — degrade to vision, never fail the doc
            print(f"[SustainmentPlugin] text-layer pass unavailable ({e}); falling back to vision")
            return [], stats
        # LOAD-BEARING ORDER: this is set BEFORE the `if not parts` early return below,
        # because a decline IS the case where `parts` is empty — pdfplumber read a table
        # and could not decide its columns, so it produced zero rows. Setting this after
        # that return would mean the one case this detector exists for never reaches it.
        stats["text_layer_declines"] = declines
        if not parts:
            return [], stats
        stats["text_layer_parts"] = len(parts)
        stats["text_layer_used"] = True
        # Shape to the same per-part dict the vision pass produces. The bbox/page ride
        # along as PROVENANCE — strictly better than string-matching an MPN against a
        # positioned OCR index, and tight to the CELL rather than the whole table.
        out = [{
            "affected_mpn": p["affected_mpn"],
            "affected_mpn_source": p["affected_mpn"],   # verbatim: the cell IS the source
            "replacement_mpn": p.get("replacement_mpn"),
            "replacement_mpn_source": p.get("replacement_mpn"),
            "customer_mpn": p.get("customer_mpn"),
            "customer_mpn_source": p.get("customer_mpn"),
            "ltb_date": None,          # per-row dates are not a column in this shape;
            "ltb_date_source": None,   # the header pass supplies the doc-level date
            "text_layer_bbox": p.get("bbox"),
            "text_layer_replacement_bbox": p.get("replacement_bbox"),
            "text_layer_customer_bbox": p.get("customer_bbox"),
            "text_layer_page": p.get("page_number"),
            "text_layer_page_dims": p.get("page_dims"),
        } for p in parts]
        return out, stats
    def _forward_declined_grids(self, tl_declines, tables, manifest, s3_client,
                                grid_prompt) -> Tuple[List[dict], set, dict]:
        """GRID FORWARDING, extracted so the mixed-notice dispatch can reach it.

        Labels the columns of each page's declined tier-1 grids with vision and emits
        the part rows VERBATIM from the grid. Returns (parts, handled_pages, counters);
        `counters` carries grid_forwarded / grid_label_failed / grid_rows_emitted /
        grid_no_parts_col and `rows_by_page` (page -> rows emitted, the vision path's
        row-short cross-check input). Degrade-never-fail: a page that fails falls out
        of `handled_pages` and any partial rows it emitted are rolled back.
        """
        from doc_tools.baml_client.sync_client import b
        from baml_py import Image
        embedded = (manifest or {}).get("embedded_images", {}) or {}
        all_parts: List[dict] = []
        grid_forwarded, grid_label_failed, grid_rows_emitted = 0, 0, 0
        grid_no_parts_col = 0
        rows_by_page: Dict[Any, int] = {}
        declines_by_page: Dict[Any, List[dict]] = {}
        for d in (tl_declines or []):
            declines_by_page.setdefault(d.get("page_number"), []).append(d)

        # GRID FORWARDING. A page carrying >=1 declined grid gets its columns LABELED by
        # vision instead of having its parts RE-READ from a fresh crop — the whole point of
        # this branch (see table_text_layer.GridDecline / is_part_row docstrings): a
        # clipped or re-cut crop can cost a column label, but it can no longer cost a row,
        # because every part string below comes verbatim out of `grid`, never out of
        # LabelGridColumns' response. Runs BEFORE the ordinary per-crop loop so that loop
        # can skip every element on a page this succeeded for (`grid_handled_pages`) —
        # ExtractParts must not also run for a page tier 2 already handled by labeling.
        elements_by_page: Dict[Any, List[dict]] = {}
        for el in tables:
            elements_by_page.setdefault((el.get("metadata") or {}).get("page_number"), []).append(el)

        grid_handled_pages: set = set()
        for page_no, page_declines in declines_by_page.items():
            page_images = []
            for el in elements_by_page.get(page_no, []):
                url = provenance.resolve_element_image(el, embedded)
                if url:
                    media, b64 = _fetch_image_b64(s3_client, url)
                    if b64:
                        page_images.append(Image.from_base64(media, b64))
            # `page_images` may end up EMPTY (no crop was ever made, or its fetch failed) —
            # that is fine and expected: the prompt tells the model to label from the grid
            # text alone when the image is unusable, and the grid text is what carries the
            # real evidence anyway.
            page_ok = True
            page_emitted = 0
            for d in page_declines:
                grid = d.get("grid") or []
                if not grid:
                    continue
                n_cols = max((len(r) for r in grid), default=0)
                if n_cols == 0:
                    continue
                try:
                    opts, collector = _vision_call_opts()
                    roles = b.LabelGridColumns(
                        grid_text=_grid_to_text(grid), n_cols=n_cols,
                        table_images=page_images, system_instructions=grid_prompt,
                        baml_options=opts,
                    )
                    used = _vision_output_tokens(collector)
                    if used is not None and used >= VISION_MAX_TOKENS:
                        print(f"[SustainmentPlugin] LabelGridColumns TRUNCATED on page "
                              f"{page_no} — degrading this page to the pixel path")
                        page_ok = False
                        continue
                    if not _valid_grid_roles(roles, n_cols):
                        print(f"[SustainmentPlugin] LabelGridColumns returned an "
                              f"out-of-range column index on page {page_no} "
                              f"(affected_col={roles.affected_col!r}, "
                              f"replacement_col={roles.replacement_col!r}, "
                              f"customer_col={roles.customer_col!r}, "
                              f"ltb_date_col={roles.ltb_date_col!r}, n_cols={n_cols}) — "
                              f"degrading this page to the pixel path")
                        page_ok = False
                        continue
                except Exception as e:  # noqa: BLE001 — degrade, never fail the document
                    print(f"[SustainmentPlugin] LabelGridColumns failed on page "
                          f"{page_no}: {e} — degrading this page to the pixel path")
                    page_ok = False
                    continue
                if roles.affected_col is None:
                    # The model declined the table: no affected-part column exists (a
                    # change-description table, a spec table, a revision-history table).
                    # Counted apart from grid_label_failed because it is not a failure —
                    # it is the answer, and the one the old required-int schema could not
                    # express. See _GRID_NO_PARTS_COL_NOTE.
                    print(f"[SustainmentPlugin] LabelGridColumns reports NO affected-part "
                          f"column on page {page_no} ({roles.reason!r}) — degrading this "
                          f"page to the pixel path")
                    grid_no_parts_col += 1
                    page_ok = False
                    continue
                # header_rows entries out of range are IGNORED, not a validation failure —
                # the model naming a header row that does not exist costs nothing, unlike
                # an out-of-range affected_col/replacement_col/ltb_date_col above.
                header_rows = {i for i in (roles.header_rows or []) if 0 <= i < len(grid)}
                for i, row in enumerate(grid):
                    if i in header_rows or not text_layer.is_part_row(row):
                        continue
                    a_col = roles.affected_col
                    affected = (row[a_col] or "").strip() if a_col < len(row) else ""
                    if not affected or not text_layer.looks_like_mpn(affected):
                        continue
                    rep = None
                    r_col = roles.replacement_col
                    if r_col is not None and r_col < len(row):
                        rep = (row[r_col] or "").strip() or None
                    cust = None
                    c_col = roles.customer_col
                    if c_col is not None and c_col < len(row):
                        cust = (row[c_col] or "").strip() or None
                    ltb = None
                    l_col = roles.ltb_date_col
                    if l_col is not None and l_col < len(row):
                        ltb = (row[l_col] or "").strip() or None
                    # VERBATIM, both value and "source" — the grid cell IS the source, and
                    # NEVER pixels. Stripped of surrounding whitespace only: no
                    # normalization, no case change, no hyphen fixing (see the GridDecline
                    # / GridColumnRoles docstrings for why this is the entire point).
                    all_parts.append({
                        "affected_mpn": affected, "affected_mpn_source": affected,
                        "replacement_mpn": rep, "replacement_mpn_source": rep,
                        "customer_mpn": cust, "customer_mpn_source": cust,
                        "ltb_date": ltb, "ltb_date_source": ltb,
                    })
                    page_emitted += 1
            if page_ok and page_emitted > 0:
                grid_forwarded += 1
                grid_rows_emitted += page_emitted
                rows_by_page[page_no] = rows_by_page.get(page_no, 0) + page_emitted
                grid_handled_pages.add(page_no)
            else:
                # DEGRADE, NEVER FAIL: a label failure, a truncation, a bad validation, or
                # simply zero rows emitted all fall through to the EXISTING pixel path for
                # every element on this page — this page's grid attempt (if any rows WERE
                # emitted before a later decline on the same page failed) must not survive
                # as a partial result sitting alongside a full pixel-path re-read of the
                # same page.
                grid_label_failed += 1
                if page_emitted:
                    del all_parts[-page_emitted:]

        return all_parts, grid_handled_pages, {
            "grid_forwarded": grid_forwarded, "grid_label_failed": grid_label_failed,
            "grid_rows_emitted": grid_rows_emitted,
            "grid_no_parts_col": grid_no_parts_col, "rows_by_page": rows_by_page}


    @traced(name="extract parts vision (gemma)")
    def _extract_parts(self, tables: List[dict], manifest: Optional[dict],
                       s3_client, full_text: str,
                       tl_declines: Optional[List[dict]] = None,
                       bucket: Optional[str] = None) -> Tuple[List[dict], dict]:
        from doc_tools.baml_client.sync_client import b
        from baml_py import Image
        prompt = self._get_dynamic_prompt(
            prompt_name="sustainment_parts_instructions",
            fallback_file="prompts/sustainment_parts_instructions.md",
        )
        grid_prompt = self._get_dynamic_prompt(
            prompt_name="sustainment_grid_columns_instructions",
            fallback_file="prompts/sustainment_grid_columns_instructions.md",
        )
        embedded = (manifest or {}).get("embedded_images", {}) or {}
        all_parts: List[dict] = []
        n_crops, missing, failed, truncated, near_cap = 0, 0, 0, 0, 0
        grid_forwarded, grid_label_failed, grid_rows_emitted = 0, 0, 0
        grid_no_parts_col = 0
        resampled, resample_recovered = 0, 0
        resample_detail: List[dict] = []
        tl_repairs: List[dict] = []
        # The row-short cross-check needs, PER PAGE, how many rows vision actually
        # returned and whether that page's crop is already known-bad (failed/truncated).
        # Keyed on the crop's page_number (from unstructured metadata) rather than on the
        # crop itself, because tier 1's declines are also page-scoped — a table can span
        # one crop and one pdfplumber grid on the same page, and that page number is the
        # only key both sides share.
        rows_by_page: Dict[Any, int] = {}
        failed_pages: set = set()

        # ONE map, built ONCE: page_number -> this page's declined grids (tier 1 saw the
        # table, exact cell text and all, but could not decide what the columns MEANT).
        # The row-short cross-check further below used to rebuild an equivalent map from
        # `tl_declines` AFTER this loop finished; it now reuses THIS one instead of
        # rebuilding it, so the two paths cannot drift apart on what "this page's declines"
        # means.
        declines_by_page: Dict[Any, List[dict]] = {}
        for d in (tl_declines or []):
            declines_by_page.setdefault(d.get("page_number"), []).append(d)

        # GRID FORWARDING lives in _forward_declined_grids (shared with the mixed-notice
        # dispatch). Runs BEFORE the per-crop loop so that loop can skip every page it
        # handled (`grid_handled_pages`).
        all_parts, grid_handled_pages, _gc = self._forward_declined_grids(
            tl_declines, tables, manifest, s3_client, grid_prompt)
        grid_forwarded = _gc["grid_forwarded"]
        grid_label_failed = _gc["grid_label_failed"]
        grid_rows_emitted = _gc["grid_rows_emitted"]
        grid_no_parts_col = _gc["grid_no_parts_col"]
        rows_by_page = _gc["rows_by_page"]

        # The page TEXT LAYER, tokenized once for the clipped-crop repair below. Built
        # from `full_text` and NOT from any `text_as_html`: on a cut crop the HTML carries
        # the SAME cut, so checking a clipped string against it would confirm the cut
        # rather than catch it (measured on ADI_PDN_23_0120 -- see prefer_text_layer_mpn).
        doc_tokens = text_layer.doc_text_tokens(full_text)
        for el in tables:
            meta = el.get("metadata") or {}
            page_no = meta.get("page_number")
            if page_no in grid_handled_pages:
                # Already extracted, verbatim, from the grid above — ExtractParts (the
                # pixel path) must NOT also run for this page, or its re-read from pixels
                # could reintroduce exactly the misread this whole change exists to stop.
                continue
            html = meta.get("text_as_html", "") or ""
            ocr = el.get("text", "") or full_text
            images = []
            url = provenance.resolve_element_image(el, embedded)
            if url:
                media, b64 = _fetch_image_b64(s3_client, url)
                if b64:
                    images.append(Image.from_base64(media, b64))
                    n_crops += 1
                else:
                    missing += 1
            else:
                missing += 1  # borderless / undetected-crop table -> OCR+HTML only
            try:
                res, collector = _extract_parts_once(b, ocr, html, images, prompt)
                # TRUNCATION IS A FAILURE, NOT A PARTIAL SUCCESS. BAML fails OPEN here:
                # a response cut at the cap parses to whatever complete objects it can
                # and raises nothing, so accepting it would report "25 of 41 parts" as
                # the whole table — a silent partial that looks clean, which is the one
                # thing this pipeline must never produce. Drop the rows and count the
                # crop failed; that flags the doc and the reviewer is TOLD parts may be
                # missing (doc_flags -> the review card's warning banner).
                used = _vision_output_tokens(collector)
                if used is not None and used >= VISION_MAX_TOKENS:
                    failed += 1
                    truncated += 1
                    failed_pages.add(page_no)
                    print(f"[SustainmentPlugin] ExtractParts TRUNCATED at the {VISION_MAX_TOKENS}-token "
                          f"bound (runaway decode on a dense table) — discarding this crop's "
                          f"{len(res or [])} partial row(s) rather than reporting them as complete")
                    continue
                # Not truncated, but close enough that the next document of this
                # shape may not be. Recorded per crop so the ratio is visible in
                # logs before it ever becomes a loss.
                if used is not None:
                    ratio = used / VISION_MAX_TOKENS
                    if ratio >= VISION_NEAR_CAP_RATIO:
                        near_cap += 1
                        print(f"[SustainmentPlugin] ExtractParts NEAR CAP: {used}/"
                              f"{VISION_MAX_TOKENS} output tokens ({ratio:.0%}) — this crop "
                              f"completed, but a denser table would truncate and lose rows")
                # RE-SAMPLE A SHORT CROP ONCE. Measured on onsemi_Generic_IPCN25300X.pdf:
                # the same prompt (2563 input tokens) on the same crop in the same
                # invocation returned 8 rows in one fire and 17 in the next, both with
                # StopReason `stop`, so a short read is the host being unreliable and not a
                # property of the image. Only the page's FIRST successful crop is compared:
                # a later crop of a banded table is expected to return fewer rows than the
                # page total. The bar is `_best_declined_grid`, the SAME number the post-loop
                # row-short detector judges against.
                best = _best_declined_grid(declines_by_page, page_no)
                if (best is not None and rows_by_page.get(page_no, 0) == 0
                        and len(res or []) < best["n_rows"]):
                    resampled += 1
                    first_rows = len(res or [])
                    second_rows, kept = None, "first"
                    # A re-sample must never be able to make a crop worse than not
                    # re-sampling it: on ANY exception the first attempt's rows are kept.
                    try:
                        res2, collector2 = _extract_parts_once(b, ocr, html, images, prompt)
                        used2 = _vision_output_tokens(collector2)
                        second_rows = len(res2 or [])
                        truncated2 = used2 is not None and used2 >= VISION_MAX_TOKENS
                        # Never merged: the two are reads of the same crop, so
                        # concatenating them would double every row they share.
                        if not truncated2 and second_rows > first_rows:
                            res, kept = res2, "second"
                            resample_recovered += 1
                    except Exception as e2:  # noqa: BLE001
                        print(f"[SustainmentPlugin] re-sample on page {page_no} raised "
                              f"({e2}) — keeping the first attempt's {first_rows} row(s)")
                    print(f"[SustainmentPlugin] re-sampled a short crop on page {page_no}: "
                          f"tier 1 counted {best['n_rows']}, first attempt {first_rows}, "
                          f"second attempt {second_rows} — kept the {kept}")
                    resample_detail.append({"page_number": page_no,
                                            "tier1_rows": best["n_rows"],
                                            "first_rows": first_rows,
                                            "second_rows": second_rows, "kept": kept})
                # SUCCESS PATH ONLY — a page that reaches here neither truncated nor
                # raised, so its row count is a fair thing to compare against tier 1's.
                # Accumulated rather than assigned: a table that spans multiple crops on
                # the SAME page (a dense table banded into pieces) must not have its
                # later crops overwrite the count from its earlier ones.
                rows_by_page[page_no] = rows_by_page.get(page_no, 0) + len(res or [])
                for p in (res or []):
                    d = part_to_dict(p)
                    # PIXEL PATH ONLY. The grid path above reads its strings from
                    # pdfplumber cells, which are never clipped, so it needs no repair;
                    # these rows came from an IMAGE that may have been cut through the
                    # glyphs on any edge.
                    # The `_source` companions are repaired by the SAME rule, not copied
                    # from the repaired value. They are the provenance JOIN KEY (see the
                    # @description in sustainment.baml): build_review_items feeds them to
                    # resolve_value, which string-matches them against the positioned OCR
                    # index to place the reviewer's highlight box. A clipped fragment left
                    # there resolves to the wrong span or to nothing at all, so the fix
                    # would be invisible on the review card even though the MPN was right.
                    # Repairing them independently rather than assigning the new value
                    # keeps every field held to the same evidence, with no special case.
                    # The audit trail of what the model actually returned is in
                    # `text_layer_repair_detail`, which records every field it changed.
                    for key in ("affected_mpn", "affected_mpn_source",
                                "replacement_mpn", "replacement_mpn_source",
                                "customer_mpn", "customer_mpn_source"):
                        was = d.get(key)
                        now = text_layer.prefer_text_layer_mpn(was, doc_tokens)
                        if now != was:
                            d[key] = now
                            tl_repairs.append({"page_number": page_no, "field": key,
                                               "from": was, "to": now})
                            print(f"[SustainmentPlugin] clipped-crop repair on page "
                                  f"{page_no}: {key} {was!r} -> {now!r} (absent verbatim "
                                  f"from the text layer; unique longer MPN there)")
                    all_parts.append(d)
            except Exception as e:  # noqa: BLE001
                # A per-crop failure (commonly a vision timeout on a dense table)
                # loses that crop's rows. Count it so process_fulltext can flag
                # the doc needs_review — a silent partial must never look clean.
                failed += 1
                failed_pages.add(page_no)
                print(f"[SustainmentPlugin] ExtractParts failed on a table crop: {e}")
        # crops_truncated is a SUBSET of crops_failed, surfaced separately because it names a
        # DIFFERENT cause with a different fix: not "the model was slow / errored" but "the
        # decode did not converge on this table". Distinguishing them is how we'll know whether
        # banding (or a text-layer path) actually helps, instead of inferring it.
        #
        # ROW-COUNT CROSS-CHECK — the silent class this pipeline previously had no way to
        # see. Every failure path above (truncated, missing image, an outright exception)
        # already produces a signal; this one does not. A crop can complete, raise
        # nothing, and STILL come back with fewer rows than pdfplumber counted on the
        # SAME page — the `SYTX9-122HP-1+` shape on PCN23-002: the last row of the table,
        # sitting immediately above the page footer, dropped with needs_review=False and
        # nothing in crops_failed or crops_truncated to say so. Tier 1's decline record
        # (a table it saw but declined to parse — NOT an empty table) carries exactly the
        # row count needed to catch this, so it is compared here.
        #
        # AGGREGATED PER PAGE, not per decline: `tl_declines` has one entry per declined
        # TABLE, but `rows_by_page` is a PAGE total — a page with 3 declined tables was
        # producing up to 3 findings against the same one page total (measured: 2 of
        # onsemi_Generic_IPCN25300X's 3 false positives on 2026-09-23 were exactly this,
        # both declines on its page 2 compared separately against the same page-2 vision
        # count). Grouping by page and taking MAX (not sum) across that page's declines
        # is the fix — the page total covers at least the largest table on it; summing
        # would false-positive whenever one page holds several declined tables.
        # Reuses the SAME declines_by_page map built above (before the grid-forwarding
        # loop) rather than rebuilding it — one map, filtered per-purpose here, so the
        # grid-forwarding path and this cross-check can never disagree about what tier 1
        # declined on a given page.
        row_short: List[Dict[str, Any]] = []
        for page, all_ds in declines_by_page.items():
            # Baseline floor: a DECLINED grid is one whose columns could not be
            # decided, so its row count is not confident enough evidence to accuse
            # the vision pass below this many rows — see MIN_ROW_SHORT_BASELINE.
            best = _best_declined_grid(declines_by_page, page)
            if best is None:
                continue
            n_declines = sum(1 for d in all_ds
                             if (d.get("n_rows") or 0) >= MIN_ROW_SHORT_BASELINE)
            if page not in rows_by_page:
                continue  # vision never produced a successful crop for this page at all
            if page in failed_pages:
                # A crop that failed or truncated on this page is ALREADY covered by
                # PARTS MAY BE MISSING above; double-flagging it here would blur what
                # THIS signal means. row_short exists to name the OTHER class — a crop
                # that completed, reported no error, and still came back short — so a
                # page already known bad for a different, louder reason is skipped.
                continue
            if rows_by_page[page] < best["n_rows"]:
                row_short.append({"page_number": page, "tier1_rows": best["n_rows"],
                                  "vision_rows": rows_by_page[page], "n_declines": n_declines})
        # PER-ROW boxes for vision rows that have no cell geometry (IDT: one flattened
        # cell, so every row would otherwise share the enclosing table rectangle). Only
        # a COUNT goes into the stats: the word index must not bloat the manifests.
        word_bboxes = self._attach_word_boxes(all_parts, manifest, s3_client, bucket)
        return all_parts, {"n_crops_used": n_crops, "crops_missing": missing,
                           "crops_failed": failed, "crops_truncated": truncated,
                           "crops_near_cap": near_cap, "crops_row_short": len(row_short),
                           "row_short_detail": row_short,
                           "crops_resampled": resampled,
                           "crops_resample_recovered": resample_recovered,
                           "resample_detail": resample_detail,
                           "grid_forwarded": grid_forwarded, "grid_label_failed": grid_label_failed,
                           "grid_rows_emitted": grid_rows_emitted,
                           "grid_no_parts_col": grid_no_parts_col,
                           "text_layer_repairs": len(tl_repairs),
                           "text_layer_repair_detail": tl_repairs,
                           "text_layer_word_bboxes": word_bboxes}

    def _attach_word_boxes(self, parts: List[dict], manifest: Optional[dict], s3_client,
                           bucket: Optional[str]) -> int:
        """Attach exact-match PDF word boxes to vision rows lacking cell geometry.

        Returns how many parts got an affected-MPN box. Any failure degrades to the
        current behaviour (no boxes): this is provenance, never a reason to fail a doc.
        """
        try:
            targets = [p for p in parts if not p.get("text_layer_bbox")]
            if not targets:
                return 0
            key = (manifest or {}).get("source_key")
            if not key or s3_client is None or not bucket:
                return 0
            import pdfplumber  # noqa: PLC0415 — heavy import, only on this path
            mpns = set()
            for p in targets:
                for k in ("affected_mpn", "replacement_mpn", "customer_mpn"):
                    if p.get(k):
                        mpns.add(p[k])
            body = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()
            with pdfplumber.open(io.BytesIO(body)) as pdf:
                def _born_digital_pages():
                    for pno, page in enumerate(pdf.pages, start=1):
                        if text_layer.page_has_text_layer(page):
                            yield pno, page
                boxes = text_layer.word_boxes_for_mpns(_born_digital_pages(), mpns)
            n = 0
            for p in targets:
                hit = boxes.get(p.get("affected_mpn"))
                if hit:
                    p["text_layer_word_bbox"] = hit["bbox"]
                    p["text_layer_word_page"] = hit["page_number"]
                    p["text_layer_word_page_dims"] = hit["page_dims"]
                    n += 1
                rep = boxes.get(p.get("replacement_mpn"))
                # Only usable when it sits on the same page as the affected box, since
                # the review item reuses the affected box's page and page_dims.
                if rep and hit and rep["page_number"] == hit["page_number"]:
                    p["text_layer_word_replacement_bbox"] = rep["bbox"]
                cust = boxes.get(p.get("customer_mpn"))
                if cust and hit and cust["page_number"] == hit["page_number"]:
                    p["text_layer_word_customer_bbox"] = cust["bbox"]
            return n
        except Exception as e:  # noqa: BLE001 — degrade to no boxes, never fail the doc
            print(f"[SustainmentPlugin] word-box attachment unavailable ({e}); rows keep table-level provenance")
            return 0

    def _transcribe_pages_witness(self, manifest: Optional[dict], s3_client) -> List[dict]:
        """THE SECOND WITNESS: one positioned-index record per page, read from the page's
        own PIXELS via TranscribePage, for `sustainment_header_trust.refuse_unsourced_header_values`
        to consult when the text layer fails to corroborate a header value (see
        `doc_tools.utils.text_layer_health` and that module's docstring).

        Built ONLY on demand by the caller — this method does no gating of its own beyond
        the cheap short-circuits below (no manifest, no page renders, no vision endpoint).
        The document-level "is this worth paying for" decision (is the text layer actually
        degraded) lives in `_extract_fulltext`, once, not here: this method has no opinion
        on when it should run, only on how to run it.

        Never raises. Each page is fetched and transcribed independently and wrapped in its
        own try/except, so one bad page (a failed fetch, a vision timeout, a truncated
        response) costs that page's corroboration and nothing else — the whole point of a
        witness is to be there for the OTHER pages when one page goes missing.

        Returns records shaped like `provenance.build_positioned_index`'s output, but built
        directly rather than routed through it: that function derives `region` from an
        `unstructured` element `type` ("Table" -> "table", else "narrative"), and neither
        reading applies to a whole-page transcription, which is exactly why `region` here is
        the third value, "page_image" — so a resolver can tell a page-pixel witness apart
        from either half of the ordinary text layer.
        """
        if not manifest:
            return []
        pages = manifest.get("pages") or []
        if not pages:
            return []
        if not os.getenv("VISION_LLM_BASE_URL"):
            return []

        from doc_tools.baml_client.sync_client import b
        from baml_py import Image
        prompt = self._get_dynamic_prompt(
            prompt_name="sustainment_transcribe_page",
            fallback_file="prompts/sustainment_transcribe_page.md",
        )

        witness: List[dict] = []
        for entry in pages:
            page_no = entry.get("page")
            try:
                url = entry.get("s3_url")
                media, b64 = _fetch_image_b64(s3_client, url)
                if not b64:
                    continue
                img = Image.from_base64(media, b64)
                opts, _collector = _vision_call_opts()
                text = b.TranscribePage(page_image=img, system_instructions=prompt,
                                        baml_options=opts)
            except Exception as e:  # noqa: BLE001 — one bad page must not lose the others
                print(f"[SustainmentPlugin] TranscribePage failed on page {page_no}: {e} — "
                      f"this page will not corroborate any header value")
                continue
            witness.append({
                "element_id": f"page_ocr_{page_no}",
                "type": "PageTranscription",
                "region": "page_image",
                "page_number": page_no,
                "bbox": None,
                "page_width": entry.get("width"),
                "page_height": entry.get("height"),
                "text": text or "",
                "text_as_html": "",
            })
        return witness

    def _read_regions_witness(self, index: List[dict], manifest: Optional[dict],
                              s3_client,
                              lost_regions: Optional[List[dict]] = None) -> List[dict]:
        """THE SECOND WITNESS FOR HEADER FIELDS: one record per located REGION, read from
        a CROP of the page rather than from the whole page.

        This replaces `_transcribe_pages_witness` as the witness that header corroboration
        consults. That method remains, and is still built alongside this one, because it
        serves the OTHER half of a degraded document -- `text_layer_health
        .uncorroborated_parts`, which needs the whole page's text, not a header block.

        WHY THE SPLIT. Measured against the live host on TYC-PCN-24-210412 (2026-10-01):
        asked about the whole page, the model answers `10-Jan-2024` for a date the page
        prints as `10-Jun-2024` -- twice -- and asked about a CROP of that page's header
        block it answers `10-Jun-2024`. Same model, same host, same token. Raising the page
        render from 150 to 200 DPI fixed two other dates on that page and never fixed this
        one, so what was wrong was the amount of page in the frame. A header value is a
        row-level read and now gets a row-level image.

        Never raises, and for the same reason as the page witness: each region is cropped
        and asked independently inside its own try/except, so one region's failure costs
        only the fields that region would have answered. `witness_regions.locate_regions`
        omits a region it cannot find, so an unfamiliar layout degrades to fewer regions
        rather than to a wrong crop.

        Returns `provenance.build_positioned_index`-shaped records so
        `refuse_unsourced_header_values` consults them through exactly the same containment
        path it uses for the text layer. Two differences from the page witness's records,
        both deliberate: `region` is `"region_image"`, a fourth value beside "table",
        "narrative" and "page_image", so a resolver can tell which kind of witness answered;
        and `bbox` is the region's REAL box in layout pixels rather than None, so a value
        corroborated here resolves to a location a reviewer can be shown, which a
        whole-page transcription could never give.

        `lost_regions`, when a list is passed, collects one record per region that was
        LOCATED but could not be read. That out-param is not bookkeeping: since the
        regions became the SUPPLIER of header values rather than only a cross-check, a
        region that fails is a header field silently falling back to the damaged text
        layer -- measured on TYC, where one fire in three lost the header block to a host
        400 and published `TE Connecvity` and the print-stamp date while the other two
        fires were correct, with nothing in the record to say why. Returning the list
        rather than raising keeps the standing rule that one region must not lose the
        others.
        """
        if not manifest:
            return []
        pages = {p.get("page"): p for p in (manifest.get("pages") or []) if p.get("page")}
        if not pages:
            return []
        if not os.getenv("VISION_LLM_BASE_URL"):
            return []
        regions = witness_regions.locate_regions(index)
        if not regions:
            print("[SustainmentPlugin] region witness: no header region could be located "
                  "from the text layer's geometry — no header value will be corroborated")
            return []

        from doc_tools.baml_client.sync_client import b
        from baml_py import Image
        markdown = self._get_dynamic_prompt(
            prompt_name="sustainment_read_region",
            fallback_file="prompts/sustainment_read_region.md",
        )
        try:
            witness_regions.validate_region_prompt(markdown)
        except ValueError as e:
            # A region asked with no instructions still ANSWERS, and the document then
            # looks like a near-pass while the witness reads nothing it was asked to.
            # Refusing to run is the honest outcome; `tests/test_witness_regions.py`
            # pins the committed prompt so this cannot first be discovered here.
            print(f"[SustainmentPlugin] region witness DISABLED for this document: {e}")
            return []

        witness: List[dict] = []

        def _lost(region, why):
            """Record a located-but-unread region, and say which fields went with it."""
            fields = list(region.get("fields") or [])
            print(f"[SustainmentPlugin] region {region['name']} "
                  f"(page {region.get('page_number')}) LOST: {why} — the fields this "
                  f"region answers ({', '.join(fields) or 'none'}) keep whatever the "
                  f"damaged text layer said, uncorroborated and unsupplied")
            if lost_regions is not None:
                lost_regions.append({"name": region["name"],
                                     "page_number": region.get("page_number"),
                                     "fields": fields,
                                     "why": str(why)})

        for region in regions:
            name = region["name"]
            try:
                entry = pages.get(region["page_number"])
                if not entry:
                    _lost(region, f"page {region['page_number']} has no render in the "
                                  f"manifest")
                    continue
                media, b64 = _crop_region_b64(s3_client, entry.get("s3_url"), region)
                if not b64:
                    _lost(region, "the crop could not be cut from the stored page render")
                    continue
                text = _read_one_region(b, Image, media, b64, witness_regions.region_prompt(
                    markdown, region["prompt_section"]), name)
            except Exception as e:  # noqa: BLE001 — one region must not lose the others
                _lost(region, e)
                continue
            witness.append({
                "element_id": f"page_region_{region['page_number']}_{name}",
                "type": "RegionTranscription",
                "region": "region_image",
                "page_number": region["page_number"],
                "bbox": region["bbox"],
                "page_width": region.get("page_width"),
                "page_height": region.get("page_height"),
                "text": text or "",
                "text_as_html": "",
            })
        return witness

    def _apply_vision_stats(self, ps: dict, n_tables: int, reasons: List[str],
                            doc_flags: List[str]) -> bool:
        """Turn one vision pass's per-crop counters into reviewer-facing reasons (and,
        where warranted, the doc_flags banner). Extracted so this logic exists exactly
        ONCE: both the normal table-crop path and the router's text-only path (item 2,
        PCN24-029 — a document with no Table element but part-shaped prose) run vision and
        both need the SAME post-hoc accounting; before this method they would otherwise
        have to duplicate it or drift apart.

        Returns whether these counters force needs_review; the caller ORs it into its own
        running flag rather than this method setting it directly, because callers also
        have OTHER reasons (a header failure, an unclassifiable doc_type) to set it.
        """
        needs_review = False
        if ps.get("crops_failed"):
            trunc = ps.get("crops_truncated") or 0
            cause = (f"{trunc} of them hit the {VISION_MAX_TOKENS}-token output bound "
                     f"(the model did not converge on a dense table)" if trunc
                     else "e.g. vision timeout")
            msg = (f"{ps['crops_failed']}/{n_tables} table crops failed "
                   f"({cause}) — extracted parts are likely INCOMPLETE")
            reasons.append(msg)
            # THE reviewer-facing case: a partial parts list is indistinguishable from
            # a complete one unless we say so. Parts MISSING here get no disposition
            # and nobody would know.
            doc_flags.append(f"PARTS MAY BE MISSING: {msg}")
            needs_review = True
        # Deliberately NOT a doc_flag: nothing is known to be missing here,
        # and "PARTS MAY BE MISSING" on a complete extraction would train
        # reviewers to ignore the banner that means it. This is a flag for
        # us — the cap needs raising before a document of this shape loses
        # rows — so it sets needs_review and says why, without claiming loss.
        if ps.get("crops_near_cap"):
            reasons.append(
                f"{ps['crops_near_cap']}/{n_tables} table crops emitted "
                f">={VISION_NEAR_CAP_RATIO:.0%} of the {VISION_MAX_TOKENS}-token output "
                f"bound — parts appear COMPLETE, but this corpus is approaching the cap "
                f"and a denser table would truncate silently")
            needs_review = True
        # ROW-SHORT — a DIFFERENT class from both of the above, and it gets a DIFFERENT
        # treatment on purpose. crops_failed means a crop produced no usable result at
        # all; this means a crop completed cleanly, raised nothing, and STILL returned
        # fewer rows than tier 1 counted on the same page (the SYTX9-122HP-1+ shape on
        # PCN23-002: dropped silently, nothing in crops_failed or crops_truncated). The
        # banner (doc_flags -> "PARTS MAY BE MISSING") is reserved for the FAILED case;
        # spending it on every row-count disagreement as well would blunt the one signal
        # reviewers are trained to stop and act on. So this sets needs_review and states
        # exactly what disagreed, in review_reasons, without claiming a banner-worthy loss.
        if ps.get("crops_row_short"):
            for d in ps.get("row_short_detail") or []:
                # "on this page", NOT "in this table": tier1_rows is one declined grid's
                # count, but vision_rows is the page TOTAL across every crop that landed
                # there. On a page carrying two declined tables the two numbers are not
                # measuring the same span, and the comparison is deliberately the
                # conservative direction — it under-reports (a page whose total clears the
                # largest single table's count never flags, even if a smaller table on it
                # lost rows) rather than inventing a shortfall. Say what is actually being
                # compared so a reviewer reading this line is not told a table lost rows
                # when what disagreed was a page.
                reasons.append(
                    f"page {d['page_number']}: tier 1's text layer saw {d['tier1_rows']} "
                    f"MPN-bearing row(s) in a table it could not parse, vision returned "
                    f"{d['vision_rows']} row(s) for that page — at least "
                    f"{d['tier1_rows'] - d['vision_rows']} row(s) may be missing")
            needs_review = True
        return needs_review

    def _apply_text_layer_stats(self, text_layer_assessment: dict, reasons: List[str],
                                doc_flags: List[str]) -> bool:
        """Turn ONE `text_layer_health.assess_elements` result into a reviewer-facing
        reason. Deliberately given the SAME treatment as `crops_near_cap` above, and for
        the same reason: nothing here is KNOWN to be missing, so this never earns the
        doc_flags banner. What a degraded text layer (TYC-PCN-24-210412: worst judged
        ligature retention 0.128, the font drops the `ti` pair) actually does is
        different from — and more dangerous than — the crops_failed case doc_flags
        exists for: a failed crop is visibly absent, but a dropped ligature produces a
        DIFFERENT, well-formed, plausible string with entirely correct provenance in its
        place. Nothing downstream can tell a misread value from a correct one by looking
        at it; only the second witness (the page-image transcription gated on this same
        assessment, and the parts-side corroboration check that follows it) can catch the
        ones it happens to corroborate, and an uncorroborated miss is not proof the rest
        of the document is clean. So this sets needs_review and says what is actually
        known — a MISREAD risk on every verbatim value from this document — rather than
        folding into the narrower, witness-gated doc_flags banner, which would both
        overclaim (it only checks parts that were actually witnessed) and train reviewers
        to stop trusting doc_flags on documents where nothing was ever proven missing.

        Returns whether this forces needs_review, same calling convention as
        `_apply_vision_stats`.
        """
        if not text_layer_assessment["text_layer_degraded"]:
            return False
        reasons.append(
            f"text layer degraded (worst judged ligature retention "
            f"{text_layer_assessment['text_layer_retention']}, threshold "
            f"{text_layer_health.DEGRADED_THRESHOLD}): verbatim values read from this "
            f"document's text layer — part numbers, dates, manufacturer names — may be "
            f"MISREAD, not missing. The extraction can silently substitute a different, "
            f"well-formed string for what is actually printed; treat every value from "
            f"this document as unverified until checked against the PDF")
        return True

    def process_fulltext(self, full_text: str, doc_id: str, metadata: Dict[str, Any] = None,
                         elements: List[Dict[str, Any]] = None, manifest: Dict[str, Any] = None,
                         s3_client: Any = None, bucket: str = None) -> List[DocumentNode]:
        # v4 extraction-trace JOIN (invincible-agent ADR-0038): open the trace on doc_id via
        # create_trace_id(seed=doc_id), so THIS extraction and the downstream review (which
        # seeds on the same doc_id it reads from review.json.trace_id) land ONE unified trace —
        # bucket -> extraction -> review. The header/parts @traced passes nest as child spans;
        # the end set_trace_standard enriches. Fail-soft: observed_trace never blocks extraction.
        #
        # RE-RUNS APPEND TO THE SAME TRACE — BY DESIGN, AND IT LOOKS LIKE DATA LOSS.
        # The seed is the doc_id, so the langfuse trace id is DETERMINISTIC per document:
        # re-extracting the same doc does not create a new trace, it adds spans to the
        # existing one. In the Langfuse UI a trace is timestamped by its FIRST observation,
        # so a re-run never floats to the top of a recency-sorted list — it silently thickens
        # a trace dated whenever that doc was first processed. Cost a full afternoon on
        # 2026-08-06: SDK version, dependency locks, worker uptime and the ingestion pipeline
        # were all investigated for "missing traces" that were never missing.
        # TO FIND A RE-RUN: search by the seeded trace id (create_trace_id(seed=doc_id)) or by
        # the doc, NOT by recency.
        # IF YOU EVER WANT ONE TRACE PER RUN: the lever is the seed (e.g. f"{doc_id}:{run_id}"),
        # but that BREAKS the review join above unless the review seeds identically — it
        # re-derives from review.json.trace_id. Prefer tagging/naming spans per run so runs stay
        # separable INSIDE the unified trace; the join is the reason this seed exists.
        # First-use validation: raises PromptUnavailableError (loudly, naming every
        # missing file) before any per-document work starts, rather than letting a
        # missing prompt surface lazily inside a broad per-document except clause.
        self._ensure_prompts_available()
        with observed_trace(MAPPING, {"request_key": doc_id}, name="sustainment extraction"):
            return self._extract_fulltext(full_text, doc_id, metadata=metadata, elements=elements,
                                          manifest=manifest, s3_client=s3_client, bucket=bucket)

    def _extract_fulltext(self, full_text: str, doc_id: str, metadata: Dict[str, Any] = None,
                          elements: List[Dict[str, Any]] = None, manifest: Dict[str, Any] = None,
                          s3_client: Any = None, bucket: str = None) -> List[DocumentNode]:
        index = provenance.build_positioned_index(elements)
        # MEASURED against this SAME index, not the raw elements: a damaged text layer
        # (TYC-PCN-24-210412's dropped `ti` ligature) is a property of the text this
        # document's extraction actually produced, and the positioned index is what every
        # downstream verbatim check (including the witness gate below) reads against.
        text_layer_assessment = sustainment_passes.assessment(
            sustainment_passes.text_layer(elements))
        ocr_norm = provenance._norm(full_text)
        stats = {"n_tables": 0, "n_crops_used": 0, "crops_missing": 0, "crops_failed": 0,
                 "crops_truncated": 0, "crops_near_cap": 0, "crops_row_short": 0,
                 "crops_resampled": 0, "crops_resample_recovered": 0,
                 "resample_detail": [],
                 "vision_used": False, "grid_forwarded": 0, "grid_label_failed": 0,
                 "grid_rows_emitted": 0, "grid_no_parts_col": 0,
                 "text_layer_repairs": 0, "text_layer_repair_detail": []}
        stats["text_layer_degraded"] = text_layer_assessment["text_layer_degraded"]
        stats["text_layer_retention"] = text_layer_assessment["text_layer_retention"]
        stats["text_layer_detail"] = text_layer_assessment["text_layer_detail"]
        reasons: List[str] = []
        needs_review = False
        # The doc-level reasons that FORCE review — i.e. the extraction telling us its own
        # output is not fully trustworthy (header failed, a vision crop timed out, parts pass
        # died). These MUST REACH THE REVIEWER: if a review proceeds on degraded extraction,
        # the human deciding dispositions has to see the degradation, or a partial parts list
        # reads as a complete one. `reasons` keeps EVERYTHING for the record (advisory notes,
        # per-item detail); this is the reviewer-facing subset. Live case: Diodes PCN 2683 —
        # "2/5 table crops failed, extracted parts are likely INCOMPLETE" was recorded and
        # then reached nobody, because nothing downstream carried review_reasons at all.
        doc_flags: List[str] = []

        # DEGRADED TEXT LAYER: recorded HERE, right where the assessment lands, so it
        # covers every verbatim read this method goes on to do — see
        # `_apply_text_layer_stats` for why this gets needs_review but never doc_flags.
        if self._apply_text_layer_stats(text_layer_assessment, reasons, doc_flags):
            needs_review = True

        # ---- Pass 1: header (text-only, gpt-oss) ----
        # One CANCELLED attempt is retried; see
        # `_extract_header_once_more_if_cancelled`. `stats["header_pass"]` carries the
        # elapsed, the bound and the cancel origin — the first header timing anything
        # persists, and the measurement that decides whether a cancel was our own
        # ceiling or something external.
        header, stats["header_pass"] = self._extract_header_once_more_if_cancelled(
            full_text, reasons, doc_flags)
        if header is None:
            needs_review = True
        header_d = header_to_dict(header) if header is not None else empty_header(doc_id)
        # The architect's clause of 2026-10-17: the notice id comes from
        # EXTRACTION, never from the filename; not extracted -> null, and the
        # consumer's title falls back to the drop id. Capture the header's own
        # doc_id BEFORE the key fallback below runs. On a failed header pass
        # `empty_header(doc_id)` seeds the pipeline doc_id, which must not be
        # read as extracted. Measured: fa231498 / 0096a523 are two 606-byte
        # PDFs named PCN23-002.pdf whose header pass produced nothing, and the
        # review payload presented `PCN23-002` as "the raw printed notice number".
        if header is None:
            header_d["doc_id_extracted"] = None
        else:
            _extracted = header_d.get("doc_id")
            header_d["doc_id_extracted"] = (
                str(_extracted).strip() or None) if _extracted is not None else None
        # ITEM 1 of the 2026-10-20 ruling, doc_id's half: the DOCUMENT is primary and
        # the model is corroboration and fallback. Same shape as `doc_type_from_titles`
        # below and `mfr_from_document` in the trust pipeline -- a notice number is
        # PRINTED once and does not sample, where the model's doc_id came back
        # different across fires on byte-identical input.
        #
        # GATED OFF on a degraded text layer, for the same reason `_DOCUMENT_WINS` is:
        # a damaged layer corroborates itself (TYC prints `TE Connecvity`), so on a
        # document whose layer is MEASURED degraded the text layer is not a witness to
        # anything and the model's claim stands as the only reading.
        _doc_id_doc, _doc_id_doc_source = (None, None)
        if not text_layer_assessment["text_layer_degraded"]:
            _doc_id_doc, _doc_id_doc_source = header_trust.doc_id_from_document(index)
        header_d["doc_id_document"] = _doc_id_doc
        header_d["doc_id_document_source"] = _doc_id_doc_source
        # Precedence: the document's own printing, then the model's claim, then -- for
        # the KEY only -- the pipeline doc_id. `doc_id_origin` records which, and it is
        # what the identity triple consults below: a filename-keyed doc_id has origin
        # None and is NOT an identity claim.
        if _doc_id_doc:
            header_d["doc_id"] = _doc_id_doc
            header_d["doc_id_origin"] = "document"
        elif header_d.get("doc_id_extracted"):
            header_d["doc_id"] = header_d["doc_id_extracted"]
            header_d["doc_id_origin"] = "model"
        else:
            header_d["doc_id_origin"] = None
        # CLAUSES 1 and 2 of the architect's precedence ruling of 2026-10-24, doc_id's
        # half. A disagreement now FORCES review, with both values in the reason, and so
        # does a doc_id the model filled alone. This REVERSES the note that stood here
        # ("Disagreement is REPORTED and does NOT force review"), and the reason that
        # note gave has not gone away — it is now a cost the ruling accepts rather than a
        # reason not to flag:
        #
        #   `needs_review=True` is consumed by the corpus gate as an EXEMPTION. So every
        #   flag raised on an UNSCORED identity field can exempt a notice whose SCORED
        #   fields are wrong. Flagging doc_id disagreement therefore buys a human a look
        #   at the right thing and sells the gate a reason to stop looking. That trade is
        #   the architect's to make and is made; it is recorded here because the next
        #   person to read a green gate beside a flagged notice needs to know why.
        if _doc_id_doc and header_d.get("doc_id_extracted"):
            _agrees = (norm.normalize_doc_id(_doc_id_doc)
                       == norm.normalize_doc_id(header_d["doc_id_extracted"]))
            if not _agrees:
                reasons.append(
                    f"doc_id taken from the document ({_doc_id_doc!r}, printed at "
                    f"{_doc_id_doc_source!r}); the header pass said "
                    f"{header_d['doc_id_extracted']!r}, not used"
                )
                needs_review = True
        else:
            _agrees = None
        # CLAUSE 2: model-filled means no text-layer reading stands behind it.
        if header_d["doc_id_origin"] == "model":
            reasons.append(
                f"doc_id filled by the header pass ({header_d['doc_id_extracted']!r}); "
                f"the document does not print a notice number this arm can read"
            )
            needs_review = True
        # Instrumented because the corpus gate has no header ground truth for doc_id.
        stats["doc_id_arm"] = {
            "origin": header_d["doc_id_origin"],
            "document_value": _doc_id_doc,
            "model_value": header_d.get("doc_id_extracted"),
            "agrees": _agrees,
            "gated_off_degraded": bool(text_layer_assessment["text_layer_degraded"]),
        }
        # The KEY fallback stays: doc_id is a KEY (workflow id, MinIO prefix,
        # graph IRI, provenance index) and must never be null.
        if not header_d.get("doc_id"):
            header_d["doc_id"] = doc_id
        # ONE authoritative, key-safe doc_id. Both sources are messy — the LLM's
        # 'as printed' number (spaces / '#') or a path-derived fallback — and
        # doc_id is a KEY for the workflow id, the MinIO prefix, the graph IRI and
        # the provenance index. Normalize HERE so every downstream consumer keys
        # on the SAME clean slug; stash the raw printed form for faithful display.
        # `doc_id_raw` is the DISPLAY field, so it honours the 2026-10-17
        # clause: the extracted printed form or None, never the filename-seeded
        # key (fa231498 / 0096a523: `PCN23-002` from a filename, header empty).
        header_d["doc_id_raw"] = (_doc_id_doc if header_d["doc_id_origin"] == "document"
                                  else header_d.get("doc_id_extracted"))
        header_d["doc_id"] = norm.normalize_doc_id(header_d.get("doc_id"))
        # doc_type is derived from the DOCUMENT'S OWN TITLE, not from the header model's
        # `doc_type` field: that field flipped PCN/PDN/PCN across repeated fires on
        # byte-identical input (see HEADER_TEMPERATURE's comment above and the module
        # docstring of `sustainment_header_trust`). A vendor's title is printed once and
        # does not sample. `header_to_dict` still normalizes the model's raw label via
        # `norm.normalize_doc_type` — that normalization is harmless and kept for the
        # `header_d["doc_type"]` slot's default shape — but the plugin OVERRIDES it right
        # here, and the model's own label survives only inside the reason text below when
        # it is not used, never as the value actually routed on.
        derived, dt_source = header_trust.doc_type_from_titles(
            header_trust.headline_candidates(elements))
        if derived:
            header_d["doc_type"] = derived
            header_d["doc_type_source"] = dt_source
        else:
            # No usable title evidence (or the title itself disagrees with itself — an
            # explicit code alongside the opposite keyword class). Keep the existing
            # routing default of PCN, but say so explicitly and KEEP forcing review:
            # doc_type SELECTS THE DISPOSITION RULESET, so a defaulted value is a real
            # risk to whoever reviews this notice, not a cosmetic gap.
            raw_label = getattr(header, "doc_type", None) if header is not None else None
            model_label = getattr(raw_label, "value", raw_label)  # unwrap the DocType enum
            evidence_desc = {"title-ambiguous": "ambiguous",
                             "no-title-evidence": "none"}.get(dt_source, dt_source)
            header_d["doc_type"] = "PCN"
            header_d["doc_type_source"] = dt_source
            reasons.append(
                f"doc_type not derivable from the document title (title evidence "
                f"{evidence_desc}; the header pass said {model_label!r}, not used) "
                f"— defaulted to PCN"
            )
            doc_flags.append("notice type could not be classified — defaulted to PCN "
                             "(dispositions proposed under PCN rules may be wrong)")
            needs_review = True

        # FINDING 13, item 1 (2026-11-18): a failed header pass must not leave every
        # part without a disposition proposal. `empty_header` sets `categories: []`,
        # and every PCN rule matches on a change category, so the proposer returns
        # UNCLASSIFIABLE for every part -- the parts pass's whole result unusable
        # because a DIFFERENT pass died. Recover the categories deterministically from
        # the document's own text where it supports them, and attest where the value
        # came from in `categories_source` (same shape as `doc_type_source` above: the
        # field keeps its usable value, a provenance field says where it came from).
        #
        # ONLY on the failed-header path, and `header_trust.categories_from_text`
        # documents why: a header that RETURNED an empty list made a judgment the
        # prompt asks it to make, and a keyword walk is not a better judge of it.
        # `needs_review` is already True here -- it was set the moment the pass failed
        # -- so what this adds is a usable proposal plus the banner that says the
        # categories behind it are keyword-derived.
        if header is None:
            cat_result = sustainment_passes.categories(full_text)
            recovered = sustainment_passes.category_list(cat_result)
            cat_source = sustainment_passes.category_source(cat_result)
            header_d["categories"] = recovered
            header_d["categories_source"] = cat_source
            if recovered:
                # One pass result, not two walks: the category list, the source and
                # these (category, term) pairs are all read from `cat_result`, so
                # they cannot disagree.
                signals = dict(cat_result.values)
                reasons.append(
                    "the header pass failed; change categories recovered from the "
                    "document text: "
                    + ", ".join(f"{cat} (term {term!r})"
                                for cat, term in signals.items())
                    + " — keyword-derived, NOT the header model's judgment"
                )
                doc_flags.append(
                    "change categories ("
                    + ", ".join(recovered)
                    + ") were derived from the document's text because the header "
                      "pass failed — check them before accepting the proposed "
                      "dispositions"
                )
            else:
                reasons.append(
                    "the header pass failed and the document text supports no change "
                    "category, so none was recovered — an invented category would "
                    "propose a disposition under the wrong rule"
                )
                doc_flags.append(
                    "no change category could be established (the header pass failed "
                    "and the text supports none) — every part will read as "
                    "needing a disposition"
                )

        # Refuse any header value (mfr / pub_date / doc_level_ltb_date) that is not
        # verbatim in the document, and do it HERE — as soon as the header dict is final.
        #
        # Two ordering constraints, and this is the only point that satisfies both:
        #   AFTER `index` (built at the top of this method), because "verbatim in the
        #   document" is decided against the positioned index and nothing else.
        #   BEFORE `reconcile_ltb` below, because that BACKFILLS every part lacking its own
        #   LTB date from `header_d["doc_level_ltb_date"]`. Refusing the header field after
        #   that point would null the header's copy while leaving the refused date written
        #   onto every part that inherited it — an unsourced value surviving in the data
        #   after the field it came from was rejected, which is precisely the defect the
        #   refusal exists to prevent, one hop further out.
        #
        # It is also before `build_review_items`, so a refused field produces NO review
        # item rather than a review item for a value already dropped.
        #
        # THE SECOND WITNESS is built HERE, gated on the SAME `text_layer_assessment`
        # computed at the top of this method against this document's `index` — never
        # unconditionally: an ungated witness would be a standing second chance for every
        # fabrication to be ratified by a noisy transcription (see
        # sustainment_header_trust's module docstring). A healthy document never pays for
        # a page-image vision call at all.
        #
        # TWO WITNESSES, SPLIT BY WHAT THEY ARE ASKED. Both are built from the same gate
        # and the same pixels, and they are NOT interchangeable:
        #   * `header_witness` — targeted questions on CROPS of the located header
        #     regions. This is what header corroboration consults. Whole-page
        #     transcription is NOT passed to the refusal any more: measured on
        #     TYC-PCN-24-210412, the model reads a date wrong from the whole page
        #     (`10-Jan-2024` for a printed `10-Jun-2024`, twice) and right from a crop of
        #     the block that prints it, so a page transcription is a second chance that
        #     can ratify the wrong value as readily as the right one.
        #   * `witness_index` — the whole-page transcription, still built, because
        #     `uncorroborated_parts` below needs the page's full text: part rows are
        #     spread across tables all over the document and a header crop contains none
        #     of them.
        header_witness = None
        witness_index = None
        lost_regions: List[dict] = []
        if text_layer_assessment["text_layer_degraded"]:
            header_witness = self._read_regions_witness(
                index, manifest, s3_client, lost_regions=lost_regions)
            witness_index = self._transcribe_pages_witness(manifest, s3_client)
        stats["witness_pages"] = len(witness_index) if witness_index else 0
        # Reported separately from `witness_pages` so a document that paid for a witness
        # and got NO region located (an unfamiliar masthead) is distinguishable from one
        # that was never degraded enough to pay — a zero here on a degraded document is
        # the signal that header corroboration had nothing to consult.
        stats["witness_regions"] = len(header_witness) if header_witness else 0
        # A LOCATED REGION THAT FAILED TO READ IS A REVIEWER-FACING FACT, not a log line.
        # The region supplies the header value on a degraded notice, so losing one means
        # the field keeps the damaged text layer's reading and the document publishes it.
        # Measured on TYC: one fire in three lost the header block to a transient host
        # 400 and wrote `TE Connecvity` plus the portal print stamp, while the other two
        # fires were correct -- and the only trace was `witness_regions=1` instead of 2,
        # which no reviewer reads. `needs_review` is already True here (the degraded text
        # layer set it), so what this adds is the BANNER and the reason: see
        # `_apply_text_layer_stats` for why degradation alone deliberately does not raise
        # one.
        stats["witness_regions_lost"] = len(lost_regions)
        for lost in lost_regions:
            fields = ", ".join(lost.get("fields") or []) or "none"
            reasons.append(
                f"region witness LOST the {lost['name']} region on page "
                f"{lost.get('page_number')} ({lost.get('why')}); header fields {fields} "
                f"were neither supplied nor corroborated and keep the damaged text "
                f"layer's reading")
        if lost_regions:
            doc_flags.append(
                "header region(s) could not be read on a document whose text layer is "
                "degraded ("
                + "; ".join(f"{l['name']}: {', '.join(l.get('fields') or []) or 'none'}"
                            for l in lost_regions)
                + ") — these header values are the damaged text layer's own")
            needs_review = True
        # `text_layer_degraded` is passed SEPARATELY from `witness_index` and is not
        # inferrable from it: the three no-witness paths above (no VISION_LLM_BASE_URL, no
        # page manifest, a transcription that failed) all hand the refusal a None witness
        # on a document that IS degraded, which would otherwise be indistinguishable from a
        # healthy one. The refusal uses it to switch OFF reading a manufacturer's name out
        # of the document's own headings — a damaged text layer cannot be trusted to spell
        # one (`TE Connecvity`).
        # SUPPLY BEFORE REFUSE, and in that order on purpose. The refusal is a filter:
        # it fixes precision only, and measured on TYC it cannot reach either shape that
        # made that notice wrong — a damaged text layer corroborating its own misspelling
        # (`TE Connecvity`), and a date that IS printed on the page but is the portal's
        # print stamp rather than the issue date. The region witness answers both
        # correctly. Writing it first means the refusal then runs over the SUPPLIED
        # values like any others, so nothing here is exempt from corroboration — the
        # supplier only changes where the candidate came from.
        trust_reasons: List[str] = []
        trust_reasons += header_trust.supply_header_from_regions(
            header_d, header_witness,
            text_layer_degraded=text_layer_assessment["text_layer_degraded"])
        # LABEL ECHOES, between supply and refuse, for two reasons. AFTER the region
        # supplier so an echo arriving from the REGION WITNESS is caught as well as one
        # from the model. BEFORE the unsourced refusal so it is reported as a label echo:
        # a label+value that is verbatim on the page SURVIVES the sourcing check and
        # would be handed on as a value. Hence also before require_mfr_witness_agreement,
        # so a label-echoed `mfr` never reaches the witness comparison.
        trust_reasons += header_trust.refuse_field_label_echoes(header_d)
        # TEXT-LAYER PRIMACY (the ruling of 2026-10-24, clauses 1 and 2) for the
        # identity fields this module holds an arm for. doc_id's half ran further up,
        # beside its key fallback; this is `mfr`, plus the clause-2 flag on the two
        # dates, which have no arm (see the section comment in the trust module for why
        # writing a pub_date arm is its own measured step and not a drive-by).
        #
        # BETWEEN the echo refusal and the unsourced refusal, and that is the only
        # position that reads correctly:
        #   AFTER the echoes, so a label-echoed model value has ALREADY been blanked by
        #   its own arm and is not then re-reported here as a "disagreement" — each arm
        #   says its own thing once, and a field that ends up absent is never described
        #   as "filled by the header pass".
        #   BEFORE the unsourced refusal, so a value this writes is corroborated by the
        #   ordinary verbatim path like any other. Primacy decides WHICH reading is the
        #   candidate; it exempts nothing from the sourcing check that follows.
        # It does not collide with the region supplier above: that runs only on a
        # measured-degraded layer and this one is gated OFF there.
        _primacy_reasons, _primacy_review, stats["header_identity_arms"] = (
            header_trust.apply_text_layer_primacy(
                header_d, index,
                text_layer_degraded=text_layer_assessment["text_layer_degraded"]))
        trust_reasons += _primacy_reasons
        if _primacy_review:
            needs_review = True
        # CLAUSE 3 of the same ruling: a model failure with a text-layer value present
        # "is not a failure of the field". The PASS failure stays recorded above — it is
        # true, and it bounds what the rest of this extraction could do — but on its own
        # it reads as "no identity was extracted", and that is measurably false. On ADI
        # `PCN-24_0003` the header pass died with an AbortError and `doc_id` is still
        # `PCN-24_0003`, read off the page. So name the survivors explicitly, and name
        # the casualties as absent rather than leaving a reader to infer either.
        if header is None:
            _arms = dict(stats["header_identity_arms"])
            _arms["doc_id"] = stats["doc_id_arm"]
            _from_text = sorted(f for f, a in _arms.items()
                                if a.get("origin") == "document")
            _absent = sorted(f for f, a in _arms.items() if a.get("origin") is None)
            if _from_text:
                trust_reasons.append(
                    "the header pass failed, but these identity fields are the text "
                    "layer's own reading and are not affected by it: "
                    + ", ".join(_from_text)
                )
            if _absent:
                # Absent, and never a filename: `doc_id_extracted` was set to None on a
                # failed pass further up, and `doc_id_raw` follows it, so nothing here
                # can present the pipeline key as an extracted value.
                trust_reasons.append(
                    "the header pass failed and the text layer yields no value for: "
                    + ", ".join(_absent) + " — absent, not defaulted"
                )
                needs_review = True
        trust_reasons += header_trust.refuse_unsourced_header_values(
            header_d, index, witness_index=header_witness,
            text_layer_degraded=text_layer_assessment["text_layer_degraded"])
        # AFTER the refusal, not before it. The refusal drops a value whose
        # citation does not hold up and says "refused"; this asks the separate
        # question of whether a value that SURVIVED the refusal is corroborated.
        # Ordered the other way round it pre-empts the refusal on any degraded
        # document -- mfr ends up withdrawn either way, so the outcome looks
        # right, but the reason a reader is given is the wrong one and the
        # refusal's own explanation never appears. Measured: that reordering
        # alone broke three assertions in tests/test_second_witness_wiring.py,
        # all three on the REASON and none on the value.
        _mfr_reasons, _mfr_review, stats["header_mfr_witness"] = (
            header_trust.require_mfr_witness_agreement(
                header_d, header_witness,
                text_layer_degraded=text_layer_assessment["text_layer_degraded"]))
        trust_reasons += _mfr_reasons
        # A WITHDRAWAL IS A REVIEW ITEM IN ITS OWN RIGHT (architect's order,
        # 2026-11-14). `mfr` has just been nulled on a document that published a value
        # a moment ago, and until now this arm raised no flag: the only reason TYC's
        # withdrawal was declared at all is that the degraded-layer arm sets
        # `needs_review` unconditionally, for its own reasons. A withdrawal on a
        # document that did not happen to be degraded for some other reason would have
        # been a silent null. The branch taken goes on `stats` beside the flag, because
        # the fire log's echoed tail does not reach TYC's header pass and the branch was
        # otherwise unobservable in anything a fire produced.
        if _mfr_review:
            needs_review = True
        # RE-ASSERT THE KEY-SAFE doc_id INVARIANT, because the trust pipeline above can
        # write this field and the normalization that guarantees it ran before the
        # pipeline, not after. `supply_header_from_regions` assigns `header_d["doc_id"]`
        # VERBATIM from the crop the region witness read, and nothing normalized it
        # again, so a crop that prints the form label with its value put the label into
        # a field documented as a KEY -- the workflow id, the MinIO prefix, the graph
        # IRI and the provenance index all key on it.
        #
        # MEASURED, and it is not an edge case: every published report from
        # 2026-10-02 to 2026-10-12 is red on exactly this, `doc_id` disagreeing across
        # the three fires as 'PCN-2683' vs 'PCN #: 2683' on the Diodes notice. WHICH
        # fire carries the raw form moves between runs (fires 1,2,1,1,2,2,3 over the
        # seven reports) because the region witness is a sampled vision pass, so it
        # read as flakiness for eleven days while being a missing re-normalization.
        # The two fires that agreed were the ones where the supplier did not overwrite
        # the already-normalized value.
        #
        # Idempotent, and NOT a repair of a bad value: `normalize_doc_id` only makes a
        # key safe, so 'PCN #: 2683' becomes 'PCN-2683' because that IS what the
        # document prints, while a genuinely wrong id stays wrong and is caught
        # elsewhere. `doc_id_raw` keeps the faithful printed form for display and is
        # deliberately left alone here.
        header_d["doc_id"] = norm.normalize_doc_id(header_d.get("doc_id"))
        # THE WITNESS LINE IN THE FIRE LOG, which is an ordered requirement and not a
        # nicety. These reasons used to reach review.json ONLY, and the corpus gate
        # reads two artifacts per fire -- the fire's stdout and corpus_f{N}.json, which
        # holds post-trust WRITTEN values. Measured at pin 6dc19712 on 2026-10-09:
        # `grep -a` for `region witness` and for `header.mfr` across all three fire
        # logs returned nothing, so whether fire 1's `mfr` was corroborated or merely
        # unchallenged was NOT IN EVIDENCE in anything that run produced. `print`, not
        # a logger, because stdout is what `pcn_corpus_gate.run_fires` captures
        # (stdout=logf, stderr=STDOUT) and what the two region-witness failure notices
        # above already use.
        print("[SustainmentPlugin] " + header_trust.header_witness_summary(
            header_d, header_witness,
            text_layer_degraded=text_layer_assessment["text_layer_degraded"]))
        for _r in trust_reasons:
            print(f"[SustainmentPlugin] header trust: {_r}")
        reasons += trust_reasons

        # Level-2 dedupe identity (doc_tools/utils/notice_identity.py): a deterministic
        # (mfr, doc_id, revision) key computed HERE, at the header pass, because that is
        # the only place it CAN be computed — a sensor sees an S3 object, not a header,
        # and the key needs the (possibly refused-and-nulled) header fields above. Put on
        # `stats` (and, via `review` below, into review.json) so the ingress-user lane
        # that owns dedupe can compare two arrivals without re-running extraction.
        # `build_identity` — not `notice_key` directly — because it ALSO decides whether
        # a key can be formed at all: a failed or partial header (mfr and/or doc_id
        # missing) must still ingest, so this never raises, and represents the key as
        # absent (key=None, `note` says why) rather than building a key out of empty
        # strings that would collide every failed document with every other.
        #
        # CONSEQUENCE, stated so it is not discovered as a surprise: because this runs
        # AFTER refuse_unsourced_header_values, a notice whose `mfr` was REFUSED (no
        # citation for the printed value) ends up with no dedupe key and is therefore
        # never matched against anything. That is the deliberate direction — declining to
        # key costs a missed duplicate, which the next arrival can still be compared
        # against once its own header is sourced; keying on a refused value costs a FALSE
        # match, which silently merges two different manufacturers' notices. Coverage is
        # currently total anyway: at pin 025be04a all nine corpus notices carry both an
        # mfr and a doc_id, with refusals 0.
        #
        # A filename is not an identity claim. `header_d["doc_id"]` is KEY-SAFE by
        # construction (filename-seeded above so the workflow id / MinIO prefix / graph
        # IRI / provenance index are never null), and that is exactly why it must not be
        # the identity triple's doc_id: a consumer cannot tell a filename from an
        # extracted notice number. `doc_id_extracted` is the model's own claim, set
        # before the key fallback and None on a cut, so it is the discriminator for
        # WHETHER a claim exists; the normalized key-safe form is still what we PASS, so
        # every key that formed before this change forms identically after it. The claim
        # is now the DOCUMENT's printing where the document prints it, the model's where
        # it does not, and None where neither does: `doc_id_origin` is the discriminator
        # and a filename-keyed value has origin None, exactly as before.
        _doc_id_claim = header_d.get("doc_id") if header_d.get("doc_id_origin") else None
        stats["notice_identity"] = notice_identity.build_identity(
            header_d.get("mfr"), _doc_id_claim, header_d.get("revision"))

        # ---- Router + Pass 2: parts (multimodal, Gemma) ----
        tables = provenance.table_elements(elements)
        stats["n_tables"] = len(tables)
        parts_d: List[dict] = []
        vision_ok = bool(os.getenv("VISION_LLM_BASE_URL"))
        # TIER 1 — the text layer, when the document has one. Deterministic, sub-second,
        # exact MPNs, per-cell provenance. Vision is the FALLBACK for scans; it is not the
        # default for text that is already machine-readable.
        tl_parts, tl_stats = self._extract_parts_text_layer(manifest, s3_client, bucket)
        stats.update(tl_stats)
        # tl_stats["text_layer_declines"] carries each decline's full `grid` (spec item 1) so
        # tier 2 can forward it verbatim instead of re-reading a crop. That grid must NOT ride
        # into `stats["text_layer_declines"]`: `stats` is persisted into extraction.json / the
        # review payload, and scripts/pcn_corpus_run.py reads that file as a corpus manifest —
        # embedding every declined table's full grid there would bloat it for no reader. Keep
        # the grid-bearing list local (tl_declines_with_grid) and hand THAT to _extract_parts;
        # what lands in `stats` is the same list with `grid` projected out.
        tl_declines_with_grid = tl_stats.get("text_layer_declines") or []
        stats["text_layer_declines"] = [
            {k: v for k, v in d.items() if k != "grid"} for d in tl_declines_with_grid
        ]
        if tl_parts:
            parts_d = tl_parts
            # MIXED NOTICE: tier 1 emitted parts AND declined a grid on some other page.
            # Forwarding reads every part string verbatim out of the grid (vision only
            # labels which column index means what), so running it here cannot reintroduce
            # a pixel misread. `tables` is deliberately NOT a condition: the grid rides on
            # the decline, not on a crop.
            if tl_declines_with_grid and vision_ok and s3_client is not None:
                try:
                    grid_prompt = self._get_dynamic_prompt(
                        prompt_name="sustainment_grid_columns_instructions",
                        fallback_file="prompts/sustainment_grid_columns_instructions.md",
                    )
                    fwd, _handled, fwd_counters = self._forward_declined_grids(
                        tl_declines_with_grid, tables, manifest, s3_client, grid_prompt)
                    if fwd:
                        parts_d = tl_parts + fwd
                    # PRE-dedup count: rows forwarded, NOT parts added -- dedup_parts runs
                    # below and may collapse some of them.
                    stats["grid_forwarded_mixed"] = len(fwd)
                    # rows_by_page is the vision path's row-short input; meaningless here
                    # (no crop was read), so it stays out of stats. _apply_vision_stats is
                    # deliberately not called: its counters are per-crop and all zero here.
                    stats.update({k: v for k, v in fwd_counters.items() if k != "rows_by_page"})
                except PromptUnavailableError:
                    # See the comment on the header pass's identical clause above.
                    raise
                except Exception as e:  # noqa: BLE001
                    # Outcome is today's behaviour (a declined grid left unlabeled), so
                    # this is recorded but deliberately does NOT set needs_review.
                    print("[SustainmentPlugin] mixed-notice grid forwarding failed: "
                          f"{telemetry_text(e)}")
                    reasons.append("mixed-notice grid forwarding failed: "
                                   f"{reason_phrase(e)}")
                    parts_d = tl_parts
        elif tables and vision_ok and s3_client is not None:
            try:
                parts_d, ps = self._extract_parts(tables, manifest, s3_client, full_text,
                                                  tl_declines_with_grid, bucket=bucket)
                stats.update(ps)
                stats["vision_used"] = True
                if self._apply_vision_stats(ps, len(tables), reasons, doc_flags):
                    needs_review = True
            except PromptUnavailableError:
                # See the comment on the header pass's identical clause above.
                raise
            except Exception as e:  # noqa: BLE001
                # Raw text to the LOG, a code and a bounded message to the record
                # (ruling 2026-11-18). The banner wording and the
                # `parts pass failed` marker are unchanged.
                print(f"[SustainmentPlugin] parts pass failed: {telemetry_text(e)}")
                phrase = reason_phrase(e)
                reasons.append(f"parts pass failed: {phrase}")
                doc_flags.append(f"PARTS MAY BE MISSING: the parts pass failed ({phrase})")
                needs_review = True
        elif tables and not vision_ok:
            reasons.append("tables present but VISION_LLM_BASE_URL unset — parts NOT extracted")
            doc_flags.append("PARTS NOT EXTRACTED: this document has parts tables but the vision "
                             "model was unavailable")
            needs_review = True
        elif not tables and vision_ok and s3_client is not None and _has_part_shaped_text(full_text):
            # THE PCN24-029 SHAPE (see _has_part_shaped_text above): a single MPN under
            # "MODELS AFFECTED" with no table at all, so unstructured detected zero Table
            # elements and the ordinary branches above never fire. Route to vision on the
            # text alone rather than silently taking the header-only path below.
            try:
                # A SYNTHETIC element, not a real Table one — there is no crop to point
                # at, because unstructured never detected a table to crop. With no
                # `metadata`, provenance.resolve_element_image returns None inside
                # _extract_parts and its EXISTING `missing += 1` branch already handles
                # that shape correctly: OCR + HTML only, no image. That degraded shape is
                # the INTENDED outcome of this path, not a bug tripping the missing-image
                # counter — there was never an image to have.
                synthetic = [{"text": full_text, "metadata": {}}]
                parts_d, ps = self._extract_parts(synthetic, manifest, s3_client, full_text,
                                                  tl_declines_with_grid, bucket=bucket)
                stats.update(ps)
                stats["vision_used"] = True
                stats["router_textonly_vision"] = True
                reasons.append("no Table element detected, but the text names an affected-parts "
                               "section and carries an MPN-shaped token — routed to vision on the "
                               "text alone (no crop image available)")
                if self._apply_vision_stats(ps, len(synthetic), reasons, doc_flags):
                    needs_review = True
            except PromptUnavailableError:
                # See the comment on the header pass's identical clause above.
                raise
            except Exception as e:  # noqa: BLE001
                # Raw text to the LOG, a code and a bounded message to the record
                # (ruling 2026-11-18). The banner wording and the
                # `parts pass failed` marker are unchanged.
                print(f"[SustainmentPlugin] parts pass failed: {telemetry_text(e)}")
                phrase = reason_phrase(e)
                reasons.append(f"parts pass failed: {phrase}")
                doc_flags.append(f"PARTS MAY BE MISSING: the parts pass failed ({phrase})")
                needs_review = True
        elif not tables:
            # No table detected -> header-only. Instrumented so the borderless
            # miss-rate is visible (Phase 0 decision #3: build the coordinate
            # page-crop fallback only if this fires on parts-bearing docs).
            reasons.append("no Table element detected — parts pass skipped (header-only)")

        # POST-CHAIN SALVAGE + ZERO-PART FLAG. Keyed on `not parts_d`, so it is unreachable
        # from any document that emitted parts (the whole scored corpus). Covers every
        # empty-parts shape: all tables lacked a parts column, no table at all, or a pass
        # that ran and returned nothing.
        if not parts_d:
            salvaged, ts = parts_text_list.salvage(
                _text_list_pages(manifest, s3_client, bucket, full_text))
            if salvaged:
                parts_d = salvaged
                stats.update(ts)
                stats["router_text_list_used"] = True
                reasons.append(
                    f"the parts pass emitted no parts, and the text names an affected-parts "
                    f"section — salvaged {len(salvaged)} Family/Model pairs from the text "
                    f"layer deterministically (no vision)")
                # No grid, no column header, no cell provenance: honest but weaker than
                # every other tier, so a human confirms the list.
                needs_review = True
                if ts.get("text_list_shortfall"):
                    reasons.append(f"text-list shortfall: {ts.get('text_list_shortfall_detail')}")
            elif (stats.get("vision_used") or stats.get("text_layer_used")
                  or stats.get("grid_forwarded")):
                # A parts pass actually RAN and emitted nothing. A header-only document
                # that ran no pass is deliberately not flagged.
                needs_review = True
                reasons.append(
                    f"the parts pass ran and emitted 0 parts (n_tables={stats.get('n_tables')}, "
                    f"grid_no_parts_col={stats.get('grid_no_parts_col')}) — the parts are not "
                    f"in any table this pass could read")
                if (parts_text_list.names_affected_section(full_text)
                        or parts_text_list.caption_part_count(full_text)):
                    doc_flags.append(
                        "PARTS MAY BE MISSING: the document advertises a parts list but the "
                        "parts pass emitted 0 parts")

        # De-quote the VALUES, whichever tier produced them — applied after the tiers
        # converge and BEFORE dedup, so a quoted and an unquoted copy of the same part
        # collapse into one row instead of surviving as two.
        n_dequoted = dequote_parts(parts_d)
        if n_dequoted:
            stats["parts_dequoted"] = n_dequoted

        # dedup across crops, then reconcile per-part LTB (per-row primary,
        # doc-level fallback)
        dedup_counts: dict = {}
        parts_d = clean_replacements(
            reconcile_ltb(dedup_parts(parts_d, counts=dedup_counts),
                          header_d.get("doc_level_ltb_date")))
        if dedup_counts.get("duplicate"):
            stats["parts_collapsed_duplicate"] = dedup_counts["duplicate"]
        if dedup_counts.get("no_mpn"):
            stats["parts_collapsed_no_mpn"] = dedup_counts["no_mpn"]

        # THE SECOND WITNESS, PARTS SIDE. The header check above can afford to drop an
        # unsupported value; this one deliberately cannot. Tier 1 reads MPNs straight out
        # of the text layer, so a dropped ligature does not produce a missing part — it
        # produces a DIFFERENT, well-formed, plausible MPN carrying entirely correct
        # per-cell provenance, and nothing downstream has any way to notice. 898 becomes
        # 897 with every check green. Only the pixels disagree, so the pixels get asked.
        #
        # It RAISES THE ROW rather than editing it: the corpus is scored on parts, and
        # rewriting an MPN on the strength of a vision transcription would put that score
        # at the mercy of the noisiest reader in the pipeline (see the function's
        # docstring). No witness means no findings — an absent witness is not evidence.
        uncorroborated = text_layer_health.uncorroborated_parts(parts_d, witness_index)
        stats["parts_uncorroborated"] = len(uncorroborated)
        stats["parts_uncorroborated_detail"] = uncorroborated
        if uncorroborated:
            listed = ", ".join(
                f"{u['field']}={u['mpn']!r} (p{u['page_number']})" for u in uncorroborated[:5])
            more = f" and {len(uncorroborated) - 5} more" if len(uncorroborated) > 5 else ""
            reasons.append(
                f"{len(uncorroborated)} part value(s) read from this document's DEGRADED text "
                f"layer are not corroborated by the page image: {listed}{more}")
            doc_flags.append(
                f"PART NUMBERS MAY BE MISREAD: this document's text layer is damaged "
                f"(retention {text_layer_assessment['text_layer_retention']}), and "
                f"{len(uncorroborated)} extracted part value(s) do not appear in the page "
                f"image — verify them against the PDF before use")
            needs_review = True

        # ---- Validation + review payload ----
        items, item_reasons = build_review_items(header_d, parts_d, index, ocr_norm)
        reasons += item_reasons
        cnt = validate_count(header_d, len(parts_d))
        if cnt:
            # INFORMATIONAL ONLY — deliberately does NOT set needs_review.
            # This cross-check reads the LLM-GENERATED summary, so its input varies run to
            # run for the SAME document: onsemi PD26044X1 reviewed fine once, then failed
            # later with nothing about the document changed. A gate whose input is
            # nondeterministic produces FLAKY refusals, and its two observed firings in
            # production were BOTH false positives (a part number's digits, then a year).
            # So it degrades to a note a human can read in review_reasons, never a flag.
            # A real under-extraction check wants a DETERMINISTIC reference — extracted rows
            # vs the parts TABLE's row count (structure vs structure), not prose vs structure.
            reasons.append(cnt)
        # `or reasons` REMOVED (2026-07-29): it promoted EVERY diagnostic — including notes the
        # code deliberately declines to flag on (the "no Table element detected" instrumentation
        # above explicitly sets no flag, then this line set it anyway) — into a doc-level review
        # flag, which downstream becomes a HARD REFUSAL. "We noted something" is not "a human must
        # review this"; conflating them made the file contradict its own stated intent and turned
        # one misparsed number into a refused notice (Qorvo 23-0171). Every review-forcing
        # condition now says so AT ITS OWN SITE; `reasons` stays the full, honest narrative
        # surfaced as review_reasons.
        if any(it["needs_review"] for it in items):
            needs_review = True

        # Telemetry (invincible-agent ADR-0038): project the extraction's provenance onto the trace
        # `traced` opened above — identity keyed on doc_id, honest-degradation as
        # scores (needs_review, crops_failed/n_tables). No-op when Langfuse is off;
        # emission never blocks the extraction (fail-soft-and-counted in the leaf).
        set_trace_standard(MAPPING, build_trace_values(
            doc_id=doc_id, header_d=header_d, stats=stats,
            needs_review=needs_review, domain=self.domain_type,
            prompt_refs=self.prompt_refs,
        ))

        review = {"doc_id": header_d.get("doc_id") or doc_id,
                  # PROVENANCE — the extractor that PRODUCED this artifact (invincible-agent ADR-0034).
                  #
                  # WHY IT LIVES IN THE ARTIFACT AND NOT IN THE READER'S ENVIRONMENT. The trust
                  # table is keyed on (vendor-format x pipeline_version) precisely so a rung
                  # earned under one extractor does not survive that extractor changing. The
                  # consumer side implemented that second component as an env var read at
                  # PROCESSING time — which describes the reader's deployment, not this
                  # artifact's producer. Re-drive a notice extracted last week on a sensor
                  # deployed today and it inherits today's version: an old extraction wearing a
                  # new extractor's trust, which inverts the guard's purpose.
                  #
                  # pipeline_version is PRODUCER-SIDE PROVENANCE, so it is stamped HERE, once, by
                  # the thing it describes — the same category as `requested_by` naming who
                  # actually decided rather than whoever happened to be running.
                  #
                  # Baked at container build (`DOC_TOOLS_VERSION` build-arg), never a deploy-time
                  # env var: the consumer's env-var attempt was UNSET on every pod, so its whole
                  # trust axis collapsed to one value. A sentinel default keeps an unstamped
                  # image visible in the corpus instead of plausible.
                  "pipeline_version": os.getenv("DOC_TOOLS_VERSION", "doc-tools@unstamped"),
                  # trace_id links this review.json to the extraction trace above:
                  # the sensor forwards it as X-Trace-Id so start_review joins the
                  # same trace (one trace: bucket -> extraction -> review -> queue).
                  # doc_id (the INPUT key), NOT the model-extracted header doc_id: it is the
                  # SAME seed process_fulltext opened observed_trace on, so the review composition
                  # (which seeds create_trace_id on this value) unifies with the extraction trace.
                  "trace_id": doc_id,
                  # the raw printed notice number ('PCN # 23-002') for DISPLAY;
                  # doc_id above is the normalized key. Display may prefer this.
                  # 2026-10-17 clause: extracted or null, NEVER a fallback to the key
                  # or the filename (fa231498 / 0096a523 showed `PCN23-002`, taken from
                  # the filename of a PDF whose header pass produced nothing). The
                  # consumer's title falls back to the drop id when this is null.
                  #
                  # 2026-10-20: reads `doc_id_raw`, NOT `doc_id_extracted`. The two
                  # differed the moment the text-layer arm landed: `doc_id_extracted`
                  # is the MODEL's claim and `doc_id_raw` is the claim that WON, which
                  # under a text-layer-primary arm is the document's own printing where
                  # the document prints it. The 2026-10-17 clause is unaffected and in
                  # fact tightened — `doc_id_raw` is None when `doc_id_origin` is None,
                  # so a filename-keyed doc_id still cannot be displayed as a printed
                  # notice number; it is now also impossible for the model's reading to
                  # be displayed while the document's reading is the one routed on.
                  "doc_id_raw": header_d.get("doc_id_raw"),
                  # doc_type + categories DRIVE the disposition proposer's rule match:
                  # every PCN rule requires a change category, so without these the
                  # proposer returns UNCLASSIFIABLE for every part and the UI shows
                  # 'needs a disposition' on all of them. review.json is the sensor's
                  # ONLY source for the start_review payload (the graph drops per-part
                  # needs_review), so these MUST live here, not only in the graph.
                  # Categories stringified to their enum values (== the ruleset's
                  # pcn:changeClass category keys: 'Material','Process',…).
                  "doc_type": header_d.get("doc_type") or "PCN",
                  # ATTESTATION, not a second copy of the value (invincible-agent ADR-0034 normalization).
                  #
                  # `doc_type` above DEFAULTS to "PCN" when the header pass extracted none — which
                  # makes "identified as a PCN" and "we did not know" the SAME VALUE downstream.
                  # That collision is why the trust key's doc_type segment could not be guarded:
                  # a check cannot separate identified from defaulted when both read `PCN`.
                  #
                  # Emitted as a SEPARATE provenance-bearing field rather than by changing
                  # `doc_type` to a sentinel, because `doc_type` DRIVES THE DISPOSITION PROPOSER
                  # (every PCN rule requires a change category keyed on it) — a sentinel there
                  # would turn every unextracted notice UNCLASSIFIABLE. Same shape as
                  # `review_state_source`: the classification field keeps its usable value, and a
                  # provenance field says where that value came from.
                  #
                  # The value now comes from the DOCUMENT'S OWN TITLE TEXT (see
                  # `sustainment_header_trust.doc_type_from_titles`), not from the header
                  # model's label — that label flipped PCN/PDN/PCN across repeated fires on
                  # identical input, so it is no longer trusted for routing. `header_d`
                  # carries the ACTUAL provenance of the value that landed in `doc_type` as
                  # `doc_type_source`: "title" (unambiguous title evidence), "title-ambiguous"
                  # (the title contradicts itself), or "no-title-evidence" (nothing to derive
                  # from). "extraction" is no longer a possible value for this field — there
                  # is no longer any path that trusts the model's raw label enough to attest
                  # to it. `empty_header` (the `header is None` path) sets no `doc_type_source`
                  # key at all, which the `or "defaulted"` fallback below covers the same way
                  # it always covered a missing value.
                  "doc_type_source": header_d.get("doc_type_source") or "defaulted",
                  "categories": [str(getattr(c, "value", c))
                                 for c in (header_d.get("categories") or [])],
                  # ATTESTATION for `categories`, for the same reason `doc_type_source`
                  # exists beside `doc_type`: "the header model judged these" and "we
                  # derived these from keywords because the header pass died" are
                  # otherwise the SAME VALUE downstream. "model" is the header-pass
                  # path (the model's own judgment, empty list included); "text" and
                  # "no-text-evidence" come from `categories_from_text` on the failed
                  # path. `header_d` carries no key at all on the model path, which the
                  # `or "model"` fallback covers.
                  "categories_source": header_d.get("categories_source") or "model",
                  # EXTRACTION-QUALITY WARNINGS the reviewer must see (the doc-level reasons
                  # that forced review). Distinct from `review_reasons`, which is the complete
                  # record including advisory notes and per-item detail — those either aren't
                  # trustworthy enough to act on (the count cross-check) or are already visible
                  # per row (the needs_review badge). If a review proceeds on degraded
                  # extraction, THIS is what tells the human so.
                  "doc_review_reasons": doc_flags,
                  "review_items": items,
                  # Level-2 dedupe identity (see the `stats["notice_identity"]` comment
                  # above, where this is computed) — same dict, duplicated onto the review
                  # payload because review.json, not extraction.json, is the sensor's
                  # documented contract for this lane (see the pipeline_version comment
                  # above this block for the same pattern: producer-side data belongs on
                  # the artifact a consumer actually reads).
                  "notice_identity": stats["notice_identity"],
                  # page rasters for the viewer are Phase 5.8 (needs a renderer);
                  # the data contract carries the field now, populated later.
                  "pages": []}

        notice = SustainmentNotice(
            doc_id=header_d.get("doc_id") or doc_id,
            doc_type=header_d.get("doc_type") or "PCN",
            revision=header_d.get("revision"),
            pub_date=header_d.get("pub_date") or "",
            mfr=header_d.get("mfr") or "",
            mfr_parent=header_d.get("mfr_parent"),
            categories=header_d.get("categories") or [],
            summary=header_d.get("summary") or "",
            doc_level_ltb_date=header_d.get("doc_level_ltb_date"),
            impacted_parts=[PartImpact(**p) for p in parts_d],
        )
        aug = SustainmentAugmentation(notice=notice, review=review, needs_review=needs_review,
                                      review_reasons=reasons, stats=stats)
        section = BaseSection(title="Sustainment Notice", level=0, page_start=0,
                              content="", node_id=doc_id)
        return [DocumentNode(base_extraction=section, domain_augmentation=aug)]

    def augment(self, section: BaseSection, config: Any = None) -> DocumentNode:
        # Sustainment is processed globally via process_fulltext; per-chunk augment is a no-op.
        return DocumentNode(base_extraction=section, domain_augmentation=None)

    def to_graph_queries(self, nodes: List[DocumentNode], config: Any, doc_id: str = "",
                         image_prefix: str = "",
                         provenance: Optional[Dict[str, Any]] = None) -> Tuple[List[str], List[str]]:
        """`provenance` is the invincible-agent ADR-0041 block (doc_tools/utils/ingest_provenance.py's
        `as_dict()` output) off the manifest — present only for documents that
        arrived via a non-vetted path (e.g. the ingress-user sensor). When absent
        (every call site predating invincible-agent ADR-0041, and every vetted sensor), this emits exactly
        what it emitted before this parameter existed — no stamp, no change. See
        doc_tools/assets/semantic_assets.py's DOMAINS_THAT_PERSIST_PROVENANCE for
        why SUSTAINMENT is the one domain allowed to receive a provenance-bearing
        manifest at all.
        """
        cypher_queries: List[dict] = []
        sparql_queries: List[str] = []

        for node in nodes:
            sec = node.base_extraction
            aug = node.domain_augmentation
            if not isinstance(aug, SustainmentAugmentation):
                continue
            notice = aug.notice
            section_id = sec.node_id or f"section_{sec.page_start}_{sec.title}"
            # ONE key for BOTH stores, normalized with the SAME function the Jena
            # IRI uses. doc_id is normalized at finalization, but the path fallback
            # can still deliver a fragment ('inbound/adi_23_0120'), and until now
            # the IRI normalized while the Neo4j :SustainmentNotice id took doc_id
            # VERBATIM -- so the same notice was keyed two ways and never joined
            # across the two stores. Both :SustainmentNotice MERGE sites below (the
            # edge query and the invincible-agent ADR-0041 provenance query) use this, and so does the IRI.
            notice_graph_key = norm.normalize_doc_id(notice.doc_id)

            cypher_queries.append({
                "query": f"""
                MERGE (p:{config.graph_node_label}:{self.domain_label} {{id: $section_id}})
                SET p.title = $title
                """,
                "params": {"section_id": section_id, "title": sec.title},
            })

            # `customer_mpn` IS DELIBERATELY NOT WRITTEN BELOW (Neo4j or RDF). It is the
            # customer's alias for the row's affected part: component IRIs are shared
            # across notices, so a wrongly written alias could never be withdrawn. It lives
            # on the row and the review item only.
            #
            # `ltb_date` IS SET, NEVER MERGED ON — AND THAT IS NOT COSMETIC.
            #
            # Neo4j refuses a MERGE whose relationship pattern carries a null
            # property, and a null LTB date is one of this corpus's commonest
            # extraction outcomes. Measured 2026-10-24 in the sandbox Dagster
            # event log: 10 of 39 retained build_knowledge_graph runs died here
            # with
            #   Neo.ClientError.Statement.SemanticError - Cannot merge the
            #   following relationship because of null property value for
            #   'ltb_date': (c)-[:REPLACED_BY {ltb_date: null}]->(alt)
            # spread over 5 documents, 2026-07-23 to 2026-10-02. Note what is
            # lost: this is ONE query, so the error takes the whole statement
            # with it - GOVERNED_BY and every SUBJECT_TO edge for the notice,
            # not merely the one replacement row that had no date. The guard
            # beside it tests `replacement_mpn`; nothing tested `ltb_date`.
            #
            # So the date is a PROPERTY OF the relationship, not part of its
            # identity: MERGE on the endpoints, then SET. This does change the
            # MERGE key - two rows naming the same (affected, replacement) pair
            # with different dates used to make two edges and now make one,
            # last-write-wins - which is the right reading of "A is replaced by
            # B", and a null SET removes the property rather than storing a
            # null. Sealed by
            # tests/test_plugin_graph_queries.py::test_a_null_ltb_date_is_not_merged_into_the_replaced_by_pattern
            edge_cypher = f"""
            MERGE (p:{config.graph_node_label}:{self.domain_label} {{id: $section_id}})
            MERGE (n:SustainmentNotice:{self.domain_label} {{id: $notice_id}})
            SET n.pub_date = $pub_date, n.mfr = $mfr, n.mfr_parent = $mfr_parent,
                n.type = $doc_type,
                n.revision = $revision, n.doc_level_ltb_date = $doc_level_ltb_date,
                n.needs_review = $needs_review
            MERGE (p)-[:GOVERNED_BY]->(n)

            WITH n
            UNWIND $impacted_parts AS part
            MERGE (c:Component:{self.domain_label} {{mpn: part.affected_mpn}})
            MERGE (c)-[:SUBJECT_TO]->(n)

            WITH n, c, part
            FOREACH (r IN CASE WHEN part.replacement_mpn IS NOT NULL AND part.replacement_mpn <> "" THEN [1] ELSE [] END |
                MERGE (alt:Component:{self.domain_label} {{mpn: part.replacement_mpn}})
                MERGE (c)-[rep:REPLACED_BY]->(alt)
                SET rep.ltb_date = part.ltb_date
            )
            """
            parts_params = [
                {"affected_mpn": p.affected_mpn, "replacement_mpn": p.replacement_mpn,
                 "ltb_date": p.ltb_date}
                for p in notice.impacted_parts
            ]
            cypher_queries.append({
                "query": edge_cypher,
                "params": {
                    "section_id": section_id, "notice_id": notice_graph_key,
                    "pub_date": notice.pub_date, "mfr": notice.mfr,
                    # "" not None: the graph stores the brand-vs-owner pair as two
                    # properties, and a Cypher null would DROP the property entirely,
                    # making "no parent printed" and "never extracted" the same absence.
                    "mfr_parent": notice.mfr_parent or "",
                    "doc_type": notice.doc_type, "revision": notice.revision or "",
                    "doc_level_ltb_date": notice.doc_level_ltb_date or "",
                    "needs_review": aug.needs_review, "impacted_parts": parts_params,
                },
            })

            # invincible-agent ADR-0041 — persist the provenance block onto the SAME per-document
            # node the queries above already MERGE (n:SustainmentNotice), never a
            # new node type and never keyed on a component/figure subject — those
            # IRIs/ids are shared across notices (see AGENTS.md), so a
            # subject-keyed provenance write would be destructive to unrelated
            # notices. Absent `provenance`, nothing here runs: emits exactly what
            # was emitted before this parameter existed.
            if provenance:
                cypher_queries.append({
                    "query": f"""
                    MERGE (n:SustainmentNotice:{self.domain_label} {{id: $notice_id}})
                    SET n.provenance_obtained_via = $obtained_via,
                        n.provenance_authoritative_source = $authoritative_source,
                        n.provenance_as_of = $as_of,
                        n.provenance_ingested_at = $ingested_at,
                        n.provenance_ingest_run = $ingest_run,
                        n.provenance_standing = $standing,
                        n.provenance_derived_from = $derived_from,
                        n.provenance_ingest_id = $ingest_id
                    """,
                    "params": {
                        "notice_id": notice_graph_key,
                        "obtained_via": provenance.get("obtained_via", ""),
                        "authoritative_source": provenance.get("authoritative_source", ""),
                        "as_of": provenance.get("as_of", ""),
                        "ingested_at": provenance.get("ingested_at", ""),
                        "ingest_run": provenance.get("ingest_run", ""),
                        "standing": provenance.get("standing", ""),
                        # "" not None, same reasoning as mfr_parent/revision above:
                        # a Cypher null DROPS the property, collapsing "optional
                        # field genuinely absent" into "property never set".
                        "derived_from": provenance.get("derived_from", ""),
                        "ingest_id": provenance.get("ingest_id", ""),
                    },
                })

            # --- JENA SPARQL/RDF ---
            # The IRI keys on notice_graph_key, the SAME canonical slug the two
            # Neo4j MERGE sites use and the same one review.json / the workflow id
            # carry. safe_mpn below still keeps '#' reel codes, '/' and ',' verbatim
            # as provenance join keys -- it is NOT regex-stripped -- but it now
            # percent-encodes the characters an IRIREF forbids. A bare space->_
            # replace left OCR ditto quotes and wrapped-cell newlines in the IRI,
            # which 400s the whole INSERT DATA; see safe_iri_ref_component.
            safe_notice_id = safe_iri_ref_component(notice_graph_key)
            if str(notice.doc_type).upper() == "PDN":
                notice_class = "pcn:ProductDiscontinuationNotice"
            else:
                notice_class = "pcn:ProcessChangeNotification"

            # Scope instance data to the domain's INSTANCE graph, NOT the vocabulary graph.
            # Two reasons, one invariant: (1) an unscoped INSERT DATA lands in Jena's DEFAULT
            # graph where the mesh can't see it (the graph-name/semantic-domain seam); (2) the
            # vocabulary graph <http://internal/{DOMAIN}> is MANIFEST-reproducible and gets
            # DROP-first wiped on every prime re-ingest — runtime INSTANCE data is NOT
            # reproducible, so it must live in a graph prime never touches. Producers with
            # different reproducibility must not share a graph (AGENTS.md). domain_label ==
            # 'SUSTAINMENT' -> instances land in <http://internal/SUSTAINMENT_INSTANCES>, which
            # the pcn resolveInstance provider queries and clear_ontology_graphs never drops.
            graph_uri = f"http://internal/{self.domain_label}_INSTANCES"
            sparql = f"""
            PREFIX pcn: <http://internal/sustainment/pcn#>
            PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>

            INSERT DATA {{
              GRAPH <{graph_uri}> {{
                <http://internal/sustainment/doc/{safe_notice_id}> a {notice_class} .
            """
            for cat in notice.categories:
                safe_cat = safe_iri_local(str(cat))
                sparql += f"""
                <http://internal/sustainment/doc/{safe_notice_id}> pcn:hasChangeCategory pcn:{safe_cat} .
                """
            for part in notice.impacted_parts:
                safe_mpn = safe_iri_ref_component(part.affected_mpn)
                sparql += f"""
                <http://internal/components/{safe_mpn}> pcn:subjectToNotice <http://internal/sustainment/doc/{safe_notice_id}> .
                """
                if part.ltb_date:
                    sparql += f"""
                    <http://internal/components/{safe_mpn}> pcn:hasLastTimeBuyDate "{escape_sparql_string(part.ltb_date)}"^^xsd:date .
                    """
                if part.replacement_mpn:
                    safe_rep = safe_iri_ref_component(part.replacement_mpn)
                    sparql += f"""
                    <http://internal/components/{safe_mpn}> pcn:hasReplacement <http://internal/components/{safe_rep}> .
                    """
            # invincible-agent ADR-0041 — the two provenance fields the SDK maps onto PROV terms,
            # written into the SAME GRAPH <..._INSTANCES> block above (never the
            # default graph — invisible to the mesh resolver — and never the
            # vocabulary graph <http://internal/{DOMAIN}>, which prime DROPs on
            # every re-ingest and would wipe this runtime instance data).
            # PROV_DERIVED_FROM/PROV_GENERATED_AT come from iagent_mesh.provenance
            # (SDK v0.9.5+) rather than inventing pcn:* predicates for them, per
            # invincible-agent ADR-0035's "cherry-picked standard vocabulary" posture.
            if provenance:
                from iagent_mesh.provenance import PROV_DERIVED_FROM, PROV_GENERATED_AT

                ingested_at = provenance.get("ingested_at")
                if ingested_at:
                    sparql += f"""
                <http://internal/sustainment/doc/{safe_notice_id}> <{PROV_GENERATED_AT}> "{escape_sparql_string(ingested_at)}"^^xsd:dateTime .
                """
                derived_from = provenance.get("derived_from")
                if derived_from:
                    sparql += f"""
                <http://internal/sustainment/doc/{safe_notice_id}> <{PROV_DERIVED_FROM}> <{safe_iri_ref_component(derived_from)}> .
                """

            sparql += "  }\n}"  # close GRAPH, then INSERT DATA
            sparql_queries.append(sparql)

        return cypher_queries, sparql_queries
