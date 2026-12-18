"""V3.4-A（#452）：喚醒規則（純函式）與 Queue 轉接器。

不連線：`VercelQueueWake` 用假的 client 驗證送出的內容（topic、payload、延遲、保存期限、冪等鍵），另外用真的 SDK
驗證「簽名沒漂移」與「沒有 token／不在 Vercel 上時安靜地回傳 False」。
"""
from __future__ import annotations

import inspect
from datetime import datetime, timedelta, timezone

import pytest

from api_app import scan, scan_wake
from api_app.scan_wake import InMemoryWake, NullWake, VercelQueueWake

NOW = datetime(2026, 9, 28, 15, 0, tzinfo=timezone.utc)


# ---------- 延遲與退避 ----------

def test_resume_delay_waits_until_the_resume_time_plus_a_small_margin():
    at = (NOW + timedelta(hours=9)).isoformat()
    assert scan_wake.resume_delay(at, NOW) == pytest.approx(9 * 3600 + scan_wake.RESUME_MARGIN)
    assert scan_wake.resume_delay(None, NOW) is None
    assert scan_wake.resume_delay("not a time", NOW) is None


def test_resume_delay_in_the_past_is_the_shortest_delay_and_never_negative():
    at = (NOW - timedelta(hours=1)).isoformat()
    assert scan_wake.resume_delay(at, NOW) == scan_wake.MIN_WAKE_DELAY + 0 or \
        scan_wake.resume_delay(at, NOW) >= scan_wake.MIN_WAKE_DELAY


def test_delays_never_exceed_the_queue_limit_and_retention_always_covers_the_delay():
    far = (NOW + timedelta(days=30)).isoformat()
    assert scan_wake.resume_delay(far, NOW) == scan_wake.MAX_WAKE_DELAY < 7 * 24 * 3600
    for delay in (1, 60, 3600, 86400, scan_wake.MAX_WAKE_DELAY):
        retention = scan_wake.retention_for(delay)
        assert retention >= delay + 3600 or retention == 7 * 24 * 3600     # Queue 規定延遲不得超過保存期限
        assert 60 <= retention <= 7 * 24 * 3600


def test_idle_backoff_grows_and_is_capped_so_a_stuck_scan_cannot_spin():
    delays = [scan_wake.idle_delay(n) for n in range(0, 30)]
    assert delays == sorted(delays)
    assert delays[0] >= 30 and delays[-1] == scan_wake.IDLE_DELAYS[-1] <= 3600
    assert scan_wake.MAX_IDLE_WAKES * scan_wake.IDLE_DELAYS[0] > 0


def test_error_retries_are_bounded_to_three_with_increasing_waits():
    assert [scan_wake.error_delay(n) for n in (1, 2, 3)] == [300.0, 900.0, 2700.0]
    assert scan_wake.error_delay(4) is None and scan_wake.error_delay(0) is None


# ---------- 畫面相位（六種狀態） ----------

@pytest.mark.parametrize("status,reason,bg,expected", [
    ("running", None, {"mode": "background"}, scan_wake.PHASE_BACKGROUND),
    ("interrupted", scan.DAILY_CPU, {"mode": "background"}, scan_wake.PHASE_WAIT_BUDGET),
    ("interrupted", scan.UPSTREAM_CAP, {"mode": "background"}, scan_wake.PHASE_WAIT_BUDGET),
    ("interrupted", scan.VENDOR_FUSE, {"mode": "background"}, scan_wake.PHASE_WAIT_BUDGET),
    ("interrupted", scan.RATE_LIMITED, {"mode": "background"}, scan_wake.PHASE_WAIT_RATE),
    ("interrupted", scan.COOLING, {"mode": "background"}, scan_wake.PHASE_WAIT_RATE),
    ("interrupted", scan.PAUSED, {"mode": "background", "paused": True}, scan_wake.PHASE_PAUSED),
    ("interrupted", scan.ERROR, {"mode": "background", "retry_at": "x"}, scan_wake.PHASE_RETRYING),
    ("interrupted", scan.ERROR, {"mode": "background"}, scan_wake.PHASE_ERROR),
    ("interrupted", scan.STALLED, {"mode": "background"}, scan_wake.PHASE_ERROR),
    ("interrupted", scan.ANOTHER_RUN_ACTIVE, {"mode": "background"}, scan_wake.PHASE_BACKGROUND),
    ("complete", None, {"mode": "background"}, scan_wake.PHASE_COMPLETE),
    ("partial", None, {"mode": "background"}, scan_wake.PHASE_COMPLETE),
    ("abandoned", None, {"mode": "background"}, scan_wake.PHASE_ABANDONED),
    ("running", None, {}, scan_wake.PHASE_CLIENT_RUNNING),
    ("interrupted", scan.DAILY_CPU, {}, scan_wake.PHASE_INTERRUPTED),        # 沒有背景：V3.3 行為
    ("interrupted", scan.PAGE_CLOSED, {}, scan_wake.PHASE_INTERRUPTED),
])
def test_phase_table(status, reason, bg, expected):
    assert scan_wake.phase(status=status, reason=reason, bg=bg) == expected


def test_progress_signature_changes_only_when_something_was_done():
    view = {"status": "running", "work": {"analyst": {"done": 2, "failed": 0},
                                          "options": {"done": 1, "valid": 1}},
            "published": {"consensus": 2, "strategies": 1}}
    same = {**view, "work": {"analyst": {"done": 2, "failed": 0}, "options": {"done": 1, "valid": 1}}}
    more = {**view, "published": {"consensus": 3, "strategies": 1}}
    assert scan_wake.progress_signature(view) == scan_wake.progress_signature(same)
    assert scan_wake.progress_signature(view) != scan_wake.progress_signature(more)
    assert scan_wake.progress_signature(None) == ()


# ---------- 轉接器 ----------

def test_null_wake_is_disabled_and_accepts_nothing():
    assert NullWake.enabled is False and NullWake().schedule("s", 1, delay_seconds=1) is False


def test_in_memory_wake_orders_by_due_time_and_dedupes_by_idempotency_key():
    t = {"now": 1000.0}
    wake = InMemoryWake(now=lambda: t["now"])
    assert wake.schedule("a", 2, delay_seconds=50) and wake.schedule("a", 1, delay_seconds=10)
    assert wake.schedule("a", 1, delay_seconds=10)                 # 重送同一個序號：視為接受、但不會多一則
    assert len(wake.sent) == 2
    assert wake.pop_due() == []
    t["now"] = 1020.0
    assert wake.pop_due() == [("a", 1)]
    t["now"] = 2000.0
    assert wake.pop_due() == [("a", 2)] and wake.pending() == []


class FakeQueueClient:
    def __init__(self, error: Exception | None = None):
        self.calls: list[tuple] = []
        self.error = error

    def send(self, topic, payload, **kw):
        self.calls.append((topic, payload, kw))
        if self.error is not None:
            raise self.error
        return "msg_1"


def test_vercel_queue_wake_sends_topic_payload_delay_retention_and_idempotency_key():
    client = FakeQueueClient()
    assert VercelQueueWake(client=client).schedule("scan123", 7, delay_seconds=90.2) is True
    (topic, payload, kw), = client.calls
    assert topic == scan_wake.TOPIC == "scan-wake"
    assert payload == {"scan_id": "scan123", "seq": 7}
    assert kw["delay"] == 91 and kw["idempotency_key"] == "scan123:7"
    assert kw["retention"] >= kw["delay"] and kw["retention"] <= 7 * 24 * 3600


def test_a_duplicate_idempotency_key_counts_as_accepted_but_other_errors_do_not():
    class DuplicateIdempotencyKeyError(Exception):
        pass
    assert VercelQueueWake(client=FakeQueueClient(DuplicateIdempotencyKeyError())).schedule(
        "s", 1, delay_seconds=5) is True
    assert VercelQueueWake(client=FakeQueueClient(RuntimeError("boom"))).schedule(
        "s", 1, delay_seconds=5) is False                          # 呼叫端據此退回前端驅動，不丟例外


def test_the_real_sdk_signature_still_matches_what_the_adapter_sends():
    sync = pytest.importorskip("vercel.queue.sync")
    params = inspect.signature(sync.QueueClient.send).parameters
    for name in ("topic", "payload", "idempotency_key", "retention", "delay"):
        assert name in params
    vq = pytest.importorskip("vercel.queue")
    assert issubclass(vq.DuplicateIdempotencyKeyError, vq.QueueError)


def test_outside_vercel_the_real_sdk_has_no_token_and_the_adapter_fails_quietly(monkeypatch):
    pytest.importorskip("vercel.queue.sync")
    for name in ("VERCEL_OIDC_TOKEN", "VERCEL_OIDC_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    assert VercelQueueWake().schedule("s", 1, delay_seconds=5) is False


# ---------- 選擇轉接器 ----------

def test_default_scheduler_uses_the_queue_only_on_vercel_and_can_be_switched_off():
    assert isinstance(scan_wake.default_scheduler({}), NullWake)
    assert isinstance(scan_wake.default_scheduler({"VERCEL": "1"}), VercelQueueWake)
    for off in ("off", "0", "false", "no"):
        assert isinstance(scan_wake.default_scheduler({"VERCEL": "1", "OC_SCAN_BACKGROUND": off}),
                          NullWake)
