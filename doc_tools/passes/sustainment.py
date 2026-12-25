"""Sustainment rule passes: ``sustainment.categories``, ``sustainment.text_layer``
and ``sustainment.parts_normalize``.

``categories`` is the failed-header category recovery; ``text_layer`` is the
text-layer health assessment, the first rung of the sustainment ladder;
``parts_normalize`` is the dequote, dedup, LTB-reconcile and replacement
clean-up of the parts list. Each wraps existing utilities and copies none of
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
