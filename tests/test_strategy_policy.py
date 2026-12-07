"""全域策略政策（V3.1-T1／#421）：純函式層。

政策本身的規則（預設、鎖定、交集、保留已存的停用值）在這裡驗；各產品入口
是否真的遵守，由 `test_strategy_policy_api.py` 驗。
"""
import pytest

from api_app import strategy_policy as sp
from option_chaser.models import FAMILIES, FAMILY_SUBTYPES


def test_default_is_single_leg_and_vertical_spread_only():
    assert sp.DEFAULT_ENABLED == ("single-leg", "vertical-spread")
    assert sp.effective(None) == sp.DEFAULT_ENABLED


def test_butterfly_is_locked_and_never_effective_even_if_stored():
    assert "butterfly" in sp.LOCKED
    assert sp.effective(["single-leg", "vertical-spread", "butterfly"]) == (
        "single-leg", "vertical-spread")


def test_effective_is_in_canonical_order_and_ignores_unknown_values():
    assert sp.effective(["vertical-spread", "nonsense", "single-leg"]) == (
        "single-leg", "vertical-spread")


def test_empty_or_garbage_stored_value_falls_back_to_default():
    assert sp.effective([]) == sp.DEFAULT_ENABLED
    assert sp.effective("single-leg") == sp.DEFAULT_ENABLED
    assert sp.effective({"a": 1}) == sp.DEFAULT_ENABLED


def test_validate_accepts_a_subset_of_the_unlocked_families():
    assert sp.validate(["vertical-spread"]) == ("vertical-spread",)
    assert sp.validate(["vertical-spread", "single-leg"]) == (
        "single-leg", "vertical-spread")


@pytest.mark.parametrize("bad", [[], ["butterfly"], ["single-leg", "butterfly"],
                                 ["nope"], "single-leg", None])
def test_validate_refuses_empty_locked_unknown_and_non_lists(bad):
    with pytest.raises(sp.PolicyError):
        sp.validate(bad)


def test_catalog_lists_every_family_with_label_subtypes_and_lock_state():
    cat = {c["id"]: c for c in sp.catalog()}
    assert tuple(cat) == FAMILIES
    for fam in FAMILIES:
        assert tuple(cat[fam]["subtypes"]) == FAMILY_SUBTYPES[fam]
        assert cat[fam]["label"]
    assert cat["butterfly"]["locked"] is True and cat["butterfly"]["locked_reason"]
    assert cat["single-leg"]["locked"] is False


def test_filter_subtypes_drops_every_disabled_family_subtype():
    enabled = sp.effective(None)
    got = sp.filter_subtypes(("long-call", "call-fly", "bull-call-spread", "put-fly"),
                             enabled)
    assert got == ("long-call", "bull-call-spread")


def test_split_scenario_families_separates_active_and_disabled():
    enabled = sp.effective(None)
    assert sp.split_families(("single-leg", "butterfly"), enabled) == (
        ("single-leg",), ("butterfly",))
    # legacy subtype strings are normalised to their family first
    assert sp.split_families(("bull-call-spread", "call-fly"), enabled) == (
        ("vertical-spread",), ("butterfly",))


def test_merge_edit_keeps_stored_disabled_families_and_applies_requested():
    enabled = sp.effective(None)
    merged = sp.merge_edit(requested=("single-leg",),
                           stored=("vertical-spread", "butterfly"), enabled=enabled)
    assert merged == ("single-leg", "butterfly")   # butterfly preserved, spread replaced


def test_merge_edit_refuses_newly_requesting_a_disabled_family():
    enabled = sp.effective(None)
    with pytest.raises(sp.PolicyError):
        sp.merge_edit(requested=("single-leg", "butterfly"),
                      stored=("single-leg",), enabled=enabled)


def test_merge_edit_allows_a_disabled_family_that_is_already_stored():
    enabled = sp.effective(None)
    assert sp.merge_edit(requested=("single-leg", "butterfly"),
                         stored=("single-leg", "butterfly"), enabled=enabled) == (
        "single-leg", "butterfly")


def test_personal_selection_is_intersected_with_the_global_set():
    enabled = sp.effective(None)
    assert sp.personal_selection(["single-leg", "butterfly"], enabled) == ("single-leg",)
    # nothing left after intersection → everything enabled (documented fallback)
    assert sp.personal_selection(["butterfly"], enabled) == enabled
    assert sp.personal_selection(None, enabled) == enabled
