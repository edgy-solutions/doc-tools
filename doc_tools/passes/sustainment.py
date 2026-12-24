"""Sustainment rule passes: ``sustainment.categories``, ``sustainment.text_layer``,
``sustainment.parts_normalize``, ``sustainment.review_items`` and
``sustainment.identity``.

``categories`` is the failed-header category recovery; ``text_layer`` is the
text-layer health assessment, the first rung of the sustainment ladder;
``parts_normalize`` is the dequote, dedup, LTB-reconcile and replacement
clean-up of the parts list; ``review_items`` builds the review items and the count
cross-check; ``identity`` is the level-2 notice identity. Each wraps existing utilities and copies none of
their rules.

``sustainment.categories`` -- the failed-header category recovery, as a rule pass.

Carved out of the sustainment plugin's failed-header arm (step 7 of the
declared-passes plan, slice 1). The matching is unchanged: this wraps
``sustainment_header_trust.category_signals`` and does not copy its term table.

It runs ONLY when the header pass failed. The caller (the plugin) decides that;
a declared ``when`` condition is a later slice. A header that returned an empty
list made a judgment the prompt asks it to make, and a keyword walk is not a
better judge of it.

``values`` is a tuple of ``(category, term)`` pairs in ``CATEGORY_ORDER``
order, the first matching term per category. The source (``"text"`` or
``"no-text-evidence"``) and the category list are PROJECTIONS of ``values``
(``category_source``, ``category_list``), so they cannot disagree with each
other or with the reason text built from the pairs.
"""
from __future__ import annotations

from doc_tools.passes.manufacturing import RuleResult
from doc_tools.utils import notice_identity
from doc_tools.utils import sustainment_header_trust as header_trust
from doc_tools.utils import sustainment_merge
from doc_tools.utils import text_layer_health


def categories(text: str) -> RuleResult:
    """Every change category the text supports, with the term that matched."""
    return RuleResult(values=tuple(header_trust.category_signals(text).items()),
                      anomalies=())


def category_list(result: RuleResult) -> list:
    """The categories, in ``CATEGORY_ORDER`` order."""
    return [category for category, _term in result.values]


def category_source(result: RuleResult) -> str:
    """``"text"`` when any category is supported, else ``"no-text-evidence"``."""
    return "text" if result.values else "no-text-evidence"


def text_layer(elements) -> RuleResult:
    """The text-layer health pass: the first rung of the sustainment ladder
    (text layer, then vision, then transcription).

    A later slice declares ``when`` conditions that read it. It wraps
    ``text_layer_health.assess_elements`` and copies no threshold or rule.
    ``values`` is the assessment's own ``(key, value)`` pairs in its own order.
    ``anomalies`` is always empty: a degraded verdict is a value, not an anomaly,
    and the reviewer-facing reason stays in the plugin.
    """
    return RuleResult(values=tuple(text_layer_health.assess_elements(elements).items()),
                      anomalies=())


def assessment(result: RuleResult) -> dict:
    """The assessment dict ``text_layer_health.assess_elements`` returns."""
    return dict(result.values)


def parts_normalize(parts, doc_level_ltb_date=None) -> RuleResult:
    """Dequote, dedup, reconcile LTB and clean replacements on the parts list.

    Wraps ``sustainment_merge`` (``dequote_parts``, ``dedup_parts`` with a
    counts dict, ``reconcile_ltb``, ``clean_replacements``), in that order.
    It mutates its input like the utilities it wraps; no behaviour change in
    this slice. Neither parameter is in the document vocabulary, so the
    dispatcher binds them through ``inputs``.
    """
    n_dequoted = sustainment_merge.dequote_parts(parts)
    counts: dict = {}
    result = sustainment_merge.clean_replacements(
        sustainment_merge.reconcile_ltb(
            sustainment_merge.dedup_parts(parts, counts=counts), doc_level_ltb_date))
    return RuleResult(values=(("parts", tuple(result)),
                              ("dequoted", n_dequoted),
                              ("collapsed_duplicate", counts.get("duplicate", 0)),
                              ("collapsed_no_mpn", counts.get("no_mpn", 0))),
                      anomalies=())


def normalized_parts(result: RuleResult) -> list:
    """The normalized parts, as a list."""
    return list(dict(result.values)["parts"])


def normalize_stats(result: RuleResult) -> dict:
    """The plugin's stats keys for the NONZERO counts only, in its order."""
    v = dict(result.values)
    out = {}
    for key, name in (("parts_dequoted", "dequoted"),
                      ("parts_collapsed_duplicate", "collapsed_duplicate"),
                      ("parts_collapsed_no_mpn", "collapsed_no_mpn")):
        if v[name]:
            out[key] = v[name]
    return out


def review_items(header, parts, index, ocr_text_norm) -> RuleResult:
    """The review items and the informational count cross-check.

    Wraps ``sustainment_merge.build_review_items`` and then
    ``sustainment_merge.validate_count``, in that order, and copies no rule.
    The count note is informational: it never sets review (the plugin's comment
    says why). ``anomalies`` stays empty in this slice; which of these belong in
    anomalies is for the ``when`` slice. None of the four parameters is in the
    document vocabulary, so the dispatcher binds them through ``inputs``.
    """
    items, item_reasons = sustainment_merge.build_review_items(
        header, parts, index, ocr_text_norm)
    cnt = sustainment_merge.validate_count(header, len(parts))
    return RuleResult(values=(("items", tuple(items)),
                              ("reasons", tuple(item_reasons)),
                              ("count_note", cnt)),
                      anomalies=())


def review_item_list(result: RuleResult) -> list:
    """The review items, in order, as a list."""
    return list(dict(result.values)["items"])


def count_note(result: RuleResult):
    """The informational count note, or None."""
    return dict(result.values)["count_note"]


def review_reasons(result: RuleResult) -> list:
    """The item reasons, then the count note if truthy: what the plugin appends."""
    out = list(dict(result.values)["reasons"])
    note = count_note(result)
    if note:
        out.append(note)
    return out


def identity(header) -> RuleResult:
    """The level-2 notice identity: the claim rule, then ``build_identity``.

    Wraps ``notice_identity.build_identity`` and the plugin's claim rule (the
    header's ``doc_id`` counts only when ``doc_id_origin`` is truthy, else the
    claim is None) and copies no rule. A missing key is a value (``key`` None
    with a note), never an anomaly, so ``anomalies`` is always empty. ``header``
    is not in the document vocabulary, so the dispatcher binds it through
    ``inputs``. The comment in the plugin explains why it runs after the header
    refusal.
    """
    claim = header.get("doc_id") if header.get("doc_id_origin") else None
    record = notice_identity.build_identity(
        header.get("mfr"), claim, header.get("revision"))
    return RuleResult(values=(("doc_id_claim", claim), ("identity", record)),
                      anomalies=())


def identity_record(result: RuleResult) -> dict:
    """The identity record ``build_identity`` returned."""
    return dict(result.values)["identity"]


def header_survivors(identity_arms, doc_id_arm) -> RuleResult:
    """After a failed header pass: which identity fields the text layer still has.

    ``from_text`` are the fields whose arm origin is ``"document"`` (the text
    layer's own reading); ``absent`` are those whose origin is None. Both are
    sorted tuples. ``doc_id_arm`` overrides any ``doc_id`` key in
    ``identity_arms``; neither input is mutated. Absent means absent and never
    a filename: ``doc_id_extracted`` was set to None on the failed pass, so
    nothing here can present the pipeline key as an extracted value.
    ``anomalies`` is always empty.
    """
    arms = dict(identity_arms)
    arms["doc_id"] = doc_id_arm
    from_text = tuple(sorted(f for f, a in arms.items()
                             if a.get("origin") == "document"))
    absent = tuple(sorted(f for f, a in arms.items() if a.get("origin") is None))
    return RuleResult(values=(("from_text", from_text), ("absent", absent)),
                      anomalies=())


def survivor_reasons(result: RuleResult) -> list:
    """The trust reasons the plugin appends: from-text first, then absent."""
    values = dict(result.values)
    out = []
    if values["from_text"]:
        out.append(
            "the header pass failed, but these identity fields are the text "
            "layer's own reading and are not affected by it: "
            + ", ".join(values["from_text"])
        )
    if values["absent"]:
        out.append(
            "the header pass failed and the text layer yields no value for: "
            + ", ".join(values["absent"]) + " — absent, not defaulted"
        )
    return out


def survivors_need_review(result: RuleResult) -> bool:
    """True when any identity field is absent from the text layer."""
    return bool(dict(result.values)["absent"])
