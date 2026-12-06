"""統一狀態目錄（V3.1-T9／#428；#423 的「有效完成」旗標測試併在檔尾）：代碼、分組、有效完成旗標、文案，以及與前端的契約。"""
import json
from pathlib import Path

import pytest

from api_app import opportunity_analysis as oa
from api_app import opportunity_search, scan, status_catalogue
from api_app.status_catalogue import BY_CODE, CATALOGUE, GROUPS, STATUSES, valid_completion


def test_the_contract_file_is_what_the_backend_generates():
    expected = json.loads(Path("contracts/status_catalogue.json").read_text(encoding="utf-8"))
    assert status_catalogue.as_json() == expected, (
        "請跑 scripts/gen_status_catalogue.py 重產 contracts/status_catalogue.json")


def test_codes_and_labels_are_unique_and_every_group_is_used():
    assert len({s.code for s in STATUSES}) == len(STATUSES)
    assert len({s.label for s in STATUSES}) == len(STATUSES)
    assert {s.group for s in STATUSES} == set(GROUPS)
    assert all(s.label.strip() for s in STATUSES)


def test_valid_completion_flags_follow_the_ticket():
    invalid = {"pending", "queued", "timed_out", "quote_insufficient", "failed", "unavailable",
               "needs_reanalysis", "partial"}   # partial：#434 部分完成，可看、不排名
    valid = {"done", "no_candidates", "expiry_insufficient", "no_profitable_strategy",
             "direction_unclear"}
    assert {c for c, ok in CATALOGUE.items() if not ok} == invalid
    assert {c for c, ok in CATALOGUE.items() if ok} == valid
    assert valid_completion("done") is True and valid_completion("timed_out") is False


def test_an_unknown_code_is_an_error_not_a_silent_default():
    with pytest.raises(KeyError):
        valid_completion("brand_new_state")


def test_every_code_the_backend_can_emit_is_in_the_catalogue():
    emitted = {
        # 記錄／畫面狀態
        oa.STATUS_DONE, oa.STATUS_QUEUED, oa.STATUS_PENDING, oa.STATUS_FAILED,
        oa.STATUS_NEEDS_REANALYSIS, oa.STATUS_QUOTE_INSUFFICIENT, oa.STATUS_NO_CANDIDATES,
        oa.STATUS_UNAVAILABLE,
        # 沒有最佳策略的獨立原因
        *opportunity_search.FAMILY_STATUSES,
        # 掃描的結果狀態
        scan.TIMED_OUT,
    }
    assert emitted <= set(BY_CODE), emitted - set(BY_CODE)


def test_family_status_labels_come_from_the_catalogue():
    for code, text in opportunity_search.FAMILY_STATUS_LABELS.items():
        assert text == BY_CODE[code].label, code


def test_scan_banner_and_status_names_have_catalogue_entries():
    for kind in ("complete", "partial", "incomplete"):
        assert f"publish_{kind}" in BY_CODE
    for state in (scan.RUNNING, scan.INTERRUPTED, scan.ABANDONED):
        assert f"scan_{state}" in BY_CODE


# ---------- #423 的原有測試（保留）：哪些狀態算「有效完成」 ----------

@pytest.mark.parametrize("code", ["done", "no_candidates", "expiry_insufficient",
                                  "no_profitable_strategy", "direction_unclear"])
def test_clear_results_obtained_with_valid_quotes_count(code):
    assert status_catalogue.valid_completion(code) is True


@pytest.mark.parametrize("code", ["pending", "queued", "timed_out", "quote_insufficient",
                                  "failed", "unavailable", "needs_reanalysis"])
def test_everything_else_does_not_count(code):
    assert status_catalogue.valid_completion(code) is False


def test_every_display_status_and_family_status_is_in_the_catalogue():
    for name in dir(oa):
        if name.startswith("STATUS_"):
            assert getattr(oa, name) in status_catalogue.CATALOGUE, name
    for code in opportunity_search.FAMILY_STATUSES:
        assert code in status_catalogue.CATALOGUE, code


def test_the_two_lists_partition_the_catalogue():
    sc = status_catalogue
    assert set(sc.VALID_COMPLETION) | set(sc.NOT_VALID_COMPLETION) == set(sc.CATALOGUE)
    assert not set(sc.VALID_COMPLETION) & set(sc.NOT_VALID_COMPLETION)
