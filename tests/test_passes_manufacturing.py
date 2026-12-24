"""``manufacturing.*`` text rule passes: behaviour, anomalies, and the loader contract.

All values are synthetic. Several tests pin spike behaviour that may look odd
(noted in each); a change to it is a deliberate change, not a refactor.
"""
from __future__ import annotations

import re

import pytest

from doc_tools.passes import manufacturing as mfg
from doc_tools.passes.dispatch import PassContext, run_pass
from doc_tools.utils import kind_files, pass_names

NBSP = " "
NB_HYPHEN = "‑"
EN_DASH = "–"


# --------------------------------------------------------------------------- #
# standards
# --------------------------------------------------------------------------- #
def test_standards_spelling_variants_collapse_to_one_canonical_value():
    for text in ("J STD 001", "JSTD001", "J-STD 001", "j-std-001", "J-STD-001"):
        assert mfg.standards(text).values == ("J-STD-001",), text


@pytest.mark.parametrize("text, canonical", [
    ("MIL PRF 81733", "MIL-PRF-81733"), ("MIL DTL 5541F", "MIL-DTL-5541F"),
    ("MIL STD 1234", "MIL-STD-1234"), ("J STD 001", "J-STD-001"),
    ("IPC A610", "IPC-A610"), ("ISO 9001:2015", "ISO-9001:2015"),
    ("ASTM B117", "ASTM-B117"), ("AMS 2750", "AMS-2750"),
    ("STD 1234", "STD-1234"), ("SPEC 12345", "SPEC-12345"),
    ("MP 123456", "MP-123456"),
])
def test_standards_every_default_family_matches_its_own_example(text, canonical):
    assert mfg.standards(text).values == (canonical,)


def test_standards_mil_prf_with_spaces_normalises_and_upper_cases_suffix():
    assert mfg.standards("per MIL PRF 81733a").values == ("MIL-PRF-81733A",)


def test_standards_unicode_dashes_and_spaces_are_folded_before_matching():
    text = f"MIL{NB_HYPHEN}STD{NB_HYPHEN}1234 and ISO{NBSP}9001 and AMS{EN_DASH}2750"
    assert mfg.standards(text).values == ("MIL-STD-1234", "ISO-9001", "AMS-2750")


def test_standards_widest_span_wins_over_the_generic_std_family():
    # 'STD-1234' inside 'MIL-STD-1234' must not count as a second standard.
    assert mfg.standards("MIL-STD-1234").values == ("MIL-STD-1234",)
    assert mfg.standards("J STD 001").values == ("J-STD-001",)


def test_standards_repeats_are_reported_once():
    text = "ISO 9001, then ISO-9001 and iso9001"
    assert mfg.standards(text).values == ("ISO-9001",)


def test_standards_order_is_family_order_then_text_order_not_first_seen():
    text = "AMS 2750 first, then ISO 9001, then ISO 14001"
    assert mfg.standards(text).values == ("ISO-9001", "ISO-14001", "AMS-2750")


def test_standards_prefix_without_number_is_an_anomaly_not_a_silent_drop():
    result = mfg.standards("Inspect to IPC for the board")
    assert result.values == ()
    assert result.anomalies == (
        {"kind": "standard_near_miss",
         "detail": "prefix 'IPC' not followed by a number"},)


def test_standards_ipc_with_inner_hyphen_matches_nothing_and_is_reported():
    # Spike behaviour: 'IPC-A-610' does not fit the IPC family, and the near-miss
    # rule reports it. Pinned so a fix is a decision.
    result = mfg.standards("IPC-A-610")
    assert result.values == ()
    assert [a["kind"] for a in result.anomalies] == ["standard_near_miss"]


def test_standards_trailing_hyphen_on_the_number_is_stripped():
    assert mfg.standards("per ASTM 81733- see").values == ("ASTM-81733",)


def test_standards_near_miss_detail_names_the_prefix_as_written_upper_cased():
    # Anomaly text only: no value changes. The inner space is kept.
    for text in ("J STD only", "j std only"):
        assert mfg.standards(text).anomalies == (
            {"kind": "standard_near_miss",
             "detail": "prefix 'J STD' not followed by a number"},), text
    # A no-break space inside the prefix folds to a plain one first (rev-a
    # P17). Written as an escape: a literal U+00A0 is lost in a copy.
    assert mfg.standards("J\u00a0STD only").anomalies == (
        {"kind": "standard_near_miss",
         "detail": "prefix 'J STD' not followed by a number"},)


def test_standards_well_formed_token_has_no_anomaly():
    assert mfg.standards("ISO 9001").anomalies == ()


def test_standards_too_short_number_does_not_match():
    assert mfg.standards("AMS 12 and ISO 90").values == ()


def test_standards_hardware_callouts_are_not_standards():
    assert mfg.standards("NAS1100E3-5 MS21042-3 AN960-10").values == ()


def test_standards_empty_and_none_text_give_nothing():
    assert mfg.standards("") == mfg.RuleResult()
    assert mfg.standards(None) == mfg.RuleResult()


# --------------------------------------------------------------------------- #
# part_numbers
# --------------------------------------------------------------------------- #
def test_part_numbers_spelling_variants_collapse_to_one_canonical_value():
    for text in ("PN 000123", "pn-000123", f"PN{NB_HYPHEN}000123",
                 f"PN{NBSP}000123"):
        assert mfg.part_numbers(text).values == ("PN-000123",), text


def test_part_numbers_no_separator_is_kept_as_printed():
    # Spike behaviour: a separator is normalised, never inserted.
    assert mfg.part_numbers("PN000123").values == ("PN000123",)


def test_part_numbers_doubled_hyphen_collapses_to_one():
    assert mfg.part_numbers("NAS1352--3").values == ("NAS1352-3",)


def test_part_numbers_assembly_whitespace_becomes_one_hyphen():
    assert mfg.part_numbers("ASSY   45678A").values == ("ASSY-45678A",)


def test_part_numbers_order_is_pattern_order_then_text_order_and_deduplicated():
    text = "NAS1100E3-5, PART-0042, pn 7001, PN-7001, ADH-55X, part-0042"
    assert mfg.part_numbers(text).values == (
        "PN-7001", "PART-0042", "ADH-55X", "NAS1100E3-5")


def test_part_numbers_aerospace_hardware_is_a_part_number():
    got = mfg.part_numbers("MS21042-3 and AN960-10 and NAS1100E3-5").values
    assert got == ("NAS1100E3-5", "MS21042-3", "AN960-10")


def test_part_numbers_bare_numbers_and_short_tokens_do_not_match():
    assert mfg.part_numbers("find 1001, qty 12, PN-12, PART-12, PN").values == ()


def test_part_numbers_report_no_anomalies_by_design():
    assert mfg.part_numbers("PN-12 PN-000123").anomalies == ()


def test_part_numbers_empty_and_none_text_give_nothing():
    assert mfg.part_numbers("") == mfg.RuleResult()
    assert mfg.part_numbers(None) == mfg.RuleResult()


# --------------------------------------------------------------------------- #
# duration_minutes
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text, minutes", [
    ("cure for 10 minutes", 10), ("30 min", 30), ("1 MINUTE", 1),
    ("wait 2 hours", 120), ("1 hr", 60), ("3 hrs", 180), ("1.5 hours", 90),
    ("1 day", 1440), ("2 days", 2880),
])
def test_duration_units_convert_to_minutes(text, minutes):
    assert mfg.duration_minutes(text).values == (minutes,)


def test_duration_only_the_first_duration_is_reported():
    assert mfg.duration_minutes("5 min, then 2 hours").values == (5,)


def test_duration_fractional_minutes_truncate_toward_zero():
    # Spike behaviour: int(), not round().
    assert mfg.duration_minutes("1.9 min").values == (1,)
    assert mfg.duration_minutes("0.5 min").values == (0,)


def test_duration_requires_a_number_and_a_known_unit():
    for text in ("10 meters", "minutes", "a few minutes", "10 mins1"):
        assert mfg.duration_minutes(text).values == (), text


def test_duration_empty_and_none_text_give_nothing():
    assert mfg.duration_minutes("") == mfg.RuleResult()
    assert mfg.duration_minutes(None) == mfg.RuleResult()


# --------------------------------------------------------------------------- #
# hazards
# --------------------------------------------------------------------------- #
def test_hazard_class_spelling_variants_give_one_canonical_value():
    for text in ("Class 1.1D", "class1.1d", "CLASS 1.1D"):
        r = mfg.hazards(text)
        assert r.first == "Class 1.1D", text
        assert r.classes == ("Class 1.1D",), text


def test_hazard_bare_division_needs_its_letter():
    assert mfg.hazards("stored as 1.3C").classes == ("Class 1.3C",)
    r = mfg.hazards("dimension 1.3 mm, version 1.4")
    assert (r.first, r.classes) == (None, ())


def test_hazard_all_is_pattern_order_then_text_order_and_deduplicated():
    r = mfg.hazards("Class 1.3C and 1.1D and 1.3C and Class 1.4G")
    assert r.classes == ("Class 1.3C", "Class 1.4G", "Class 1.1D")


def test_hazard_first_prefers_a_class_over_a_lexicon_term():
    assert mfg.hazards("ESD area. Class 1.4").first == "Class 1.4"


def test_hazard_first_falls_back_to_the_lexicon_in_lexicon_order():
    r = mfg.hazards("FOD and ESD precautions")
    assert (r.first, r.classes) == ("ESD", ())


def test_hazard_lexicon_is_whole_word_only():
    assert mfg.hazards("explosives and statics").first is None


def test_hazard_lexicon_is_a_parameter():
    assert mfg.hazards("a widget here", lexicon=("widget",)).first == "WIDGET"
    assert mfg.hazards("ESD here", lexicon=()).first is None


def test_hazard_without_a_claim_does_not_corroborate():
    assert mfg.hazards("Class 1.1D").corroboration is None


@pytest.mark.parametrize("claimed, text, verdict", [
    ("1.1D", "Class 1.1D explosive", "exact"),
    ("Class 1.1D", "Class 1.1D explosive", "exact"),
    ("1.1D", "Class 1.1\nD", "exact"),
    ("1.1D", "range 1.1 -1.3", "base_only"),
    (f"1.1D", f"range 1.1{EN_DASH}1.3", "base_only"),
    ("1.1", "range 1.1 -1.3", "exact"),
    ("1.1D", "nothing printed", "absent"),
    ("1.1D", "version 11.15", "absent"),
    ("banana", "Class 1.1D", "absent"),
    ("", "Class 1.1D", "absent"),
])
def test_hazard_corroboration_verdicts(claimed, text, verdict):
    assert mfg.hazards(text, claimed=claimed).corroboration == verdict


def test_hazard_empty_and_none_text():
    assert mfg.hazards("") == mfg.HazardResult()
    assert mfg.hazards(None) == mfg.HazardResult()
    assert mfg.hazards("", claimed="1.1D").corroboration == "absent"


# --------------------------------------------------------------------------- #
# terms
# --------------------------------------------------------------------------- #
def test_terms_are_reported_as_listed_whatever_the_text_case():
    assert mfg.terms("Apply LOCTITE and Rtv").values == ("loctite", "rtv")


def test_terms_order_is_gazetteer_order_and_each_term_once():
    r = mfg.terms("sealant, sealant, then epoxy")
    assert r.values == ("epoxy", "sealant")


def test_terms_overlapping_entries_are_both_reported():
    assert mfg.terms("isopropyl alcohol wipe").values == (
        "isopropyl alcohol", "alcohol")


def test_terms_match_whole_words_only():
    assert mfg.terms("epoxys, ripas, loctites").values == ()


def test_terms_gazetteer_is_a_parameter():
    assert mfg.terms("a widget", gazetteer=("widget", "gizmo")).values == ("widget",)
    assert mfg.terms("epoxy", gazetteer=()).values == ()


def test_terms_empty_and_none_text_give_nothing():
    assert mfg.terms("") == mfg.RuleResult()
    assert mfg.terms(None) == mfg.RuleResult()


# --------------------------------------------------------------------------- #
# defaults and the loader contract
# --------------------------------------------------------------------------- #
def test_every_default_pattern_compiles():
    for canonical, pattern in mfg.STANDARD_FAMILIES:
        assert canonical
        assert re.compile(pattern, re.I).groups >= 1, canonical
    for pattern in (mfg.STANDARD_NEAR_MISS, mfg.DURATION_PATTERN,
                    *mfg.PART_NUMBER_PATTERNS, *mfg.HAZARD_PATTERNS):
        re.compile(pattern, re.I)
    for pattern in mfg.HAZARD_PATTERNS:
        assert re.compile(pattern, re.I).groups == 1


def test_every_duration_unit_the_pattern_accepts_has_a_factor():
    for unit in ("min", "mins", "minute", "minutes", "hr", "hrs", "hour",
                 "hours", "day", "days"):
        assert mfg.duration_minutes(f"1 {unit}").values, unit


def test_the_standard_families_are_the_public_industry_set():
    assert [c for c, _ in mfg.STANDARD_FAMILIES] == [
        "MIL-PRF", "MIL-STD", "MIL-DTL", "J-STD", "IPC", "ISO", "ASTM", "AMS",
        "STD", "SPEC", "MP"]


@pytest.mark.parametrize("name, tunables", [
    ("standards", {}), ("part_numbers", {}), ("duration_minutes", {}),
    ("hazards", {"claimed": None, "lexicon": None}),
    ("terms", {"gazetteer": None}),
])
def test_pass_parameters_are_readable_by_the_kind_file_loader(name, tunables):
    read = kind_files.python_pass_parameters(f"manufacturing.{name}")
    assert read is not None
    assert "text" in read and "text" in pass_names.VOCABULARY
    assert read["text"] is kind_files._NO_DEFAULT
    assert {k: v for k, v in read.items() if k != "text"} == tunables


def test_the_dispatcher_runs_a_pass_with_text_and_a_kind_file_parameter():
    ctx = PassContext(text="Use a widget and epoxy")
    out = run_pass("manufacturing.terms", ctx, params={"gazetteer": ["widget"]})
    assert out.status == "ok"
    assert out.value.values == ("widget",)
    assert run_pass("manufacturing.standards", PassContext(text="ISO 9001")
                    ).value.values == ("ISO-9001",)
