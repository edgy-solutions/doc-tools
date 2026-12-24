"""``sustainment.categories`` -- the failed-header category recovery, as a rule pass.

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
