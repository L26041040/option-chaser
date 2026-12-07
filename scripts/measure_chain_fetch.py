#!/usr/bin/env python
"""V3.1-T6（#426）：精簡（兩段式）選擇權鏈抓取的前後量測。

    PYTHONPATH=. .venv/bin/python scripts/measure_chain_fetch.py offline [--out FILE]
    PYTHONPATH=. .venv/bin/python scripts/measure_chain_fetch.py live    [--out FILE]

兩種模式：

- `offline`：假 transport（`tests/_yahoo_pages.py`），零網路。用研究量測（#164，
  `docs/research/evidence/opportunity-performance-correctness/measure-market-hours-2026-12-01.json`）
  裡 12 檔股票各自**真實的到期日數量**，生出同樣數量的合成鏈，各抓一次「完整」與「精簡」，
  數 Yahoo 選擇權頁面請求與抓取＋解析的程式 CPU。到期日是合成的（日期分佈只求貼近），所以
  這只回答「請求數／CPU」，**不回答**真實網路等待時間。
- `live`：**真實 Yahoo**，12 檔各抓一次精簡鏈（共約 70 個請求、間隔 0.1 秒＋每檔之間 1 秒），
  與研究量測當時（2026-12-01，盤中，完整抓取）的請求數與經過時間逐檔比較。只量一次——
  Yahoo 曾在 3 分鐘 149 個請求後限流（#164 F17），所以刻意控制規模、遇到 429 就停。
  沒有現場跑「修改前」：那 149 個請求會再度逼近限流，修改前的數字直接取自上述保存的量測。

輸出：逐檔表格（stdout）與 `--out` 指定的 JSON。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

from option_chaser.data import yahoo_analyst
from option_chaser.data.yahoo_options import YahooOptionsClient, needed_epochs
from option_chaser.models import RateLimitedError
from option_chaser.timeframe import TargetMonth, calendar_anchor

BASELINE = Path("docs/research/evidence/opportunity-performance-correctness/"
                "measure-market-hours-2026-12-01.json")
TARGET_MONTH = "2027-12"                      # 研究量測當時（2026-12-01）的目標月份＝今天＋12 個月
SYMBOL_ORDER = ["BAC", "BLK", "DUK", "CLX", "APO", "BALL", "CAH", "CFG", "COF", "CPT", "EG",
                "AMD"]


def _baseline() -> dict[str, dict]:
    rows = json.loads(BASELINE.read_text(encoding="utf-8"))["rows"]
    return {r["symbol"]: {"expiries_total": r["chain"]["expiries_total"],
                          "requests": r["yahoo_requests"],
                          "network_seconds": r["yahoo_network_seconds"],
                          "fetch_seconds": r["fetch_seconds"],
                          "fetch_cpu_seconds": r["fetch_cpu_seconds"]}
            for r in rows}


def _summary(rows: list[dict], *, key_before: str, key_after: str) -> dict:
    sample = [r for r in rows if r["symbol"] != "AMD"]           # 研究的「11 檔樣本」不含 AMD

    def avg(items, key):
        return round(sum(i[key] for i in items) / len(items), 3)

    out = {}
    for label, items in (("sample_11", sample), ("all_12", rows)):
        before, after = avg(items, key_before), avg(items, key_after)
        out[label] = {"avg_before": before, "avg_after": after,
                      "reduction_pct": round(100 * (1 - after / before), 1)}
    return out


def offline(out: Path | None) -> int:
    from tests._yahoo_pages import DAY, SyntheticYahoo, amd_shape_expiries
    base = _baseline()
    anchor = calendar_anchor(TargetMonth.from_key(TARGET_MONTH))
    now = lambda: datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)      # noqa: E731
    pool = amd_shape_expiries()
    rows = []
    for symbol in SYMBOL_ORDER:
        total = base[symbol]["expiries_total"]
        # 合成到期日：最近一個＋離錨點最近的 (total-1) 個（真實鏈的選中視窗幾乎都完整在鏈上）。
        rest = sorted(pool[1:], key=lambda d: abs((d - anchor).days))[:total - 1]
        expiries = sorted([pool[0]] + rest)
        result = {"symbol": symbol, "expiries_total": total}
        for mode in ("full", "lean"):
            transport = SyntheticYahoo(expiries)
            client = YahooOptionsClient(transport, min_interval=0)
            c0 = time.process_time()
            snap = client.fetch_chain(
                symbol, now=now, anchors=[anchor] if mode == "lean" else None)
            result[f"{mode}_requests"] = len(transport.option_calls)
            result[f"{mode}_cpu_seconds"] = round(time.process_time() - c0, 4)
            result[f"{mode}_contracts"] = len(snap.contracts)
        rows.append(result)
    report = {
        "mode": "offline", "note": "合成到期日（真實數量）；請求數與程式 CPU，不含網路等待。",
        "target_month": TARGET_MONTH, "rows": rows,
        "requests": _summary(rows, key_before="full_requests", key_after="lean_requests"),
        "cpu": _summary(rows, key_before="full_cpu_seconds", key_after="lean_cpu_seconds")}
    _emit(report, rows, ("full_requests", "lean_requests", "full_cpu_seconds",
                         "lean_cpu_seconds"), out)
    return 0


def live(out: Path | None) -> int:
    base = _baseline()
    anchor = calendar_anchor(TargetMonth.from_key(TARGET_MONTH))
    counter = {"n": 0}
    yahoo_analyst.REQUEST_OBSERVER = lambda url: counter.__setitem__("n", counter["n"] + 1)
    client = YahooOptionsClient()                 # 預設 0.1 秒頁面間隔
    rows = []
    stopped = None
    for index, symbol in enumerate(SYMBOL_ORDER):
        if index:
            time.sleep(1.0)                       # 每檔之間再等 1 秒（控制總請求速率）
        before = counter["n"]
        t0, c0 = time.monotonic(), time.process_time()
        try:
            snap = client.fetch_chain(symbol, anchors=[anchor])
        except RateLimitedError as e:
            stopped = f"{symbol}: 429（Retry-After={e.retry_after_seconds}）——量測中止"
            break
        except Exception as e:                    # noqa: BLE001 — 量測腳本，照實記錄
            rows.append({"symbol": symbol, "error": f"{type(e).__name__}: {e}"})
            continue
        rows.append({
            "symbol": symbol, "baseline_requests": base[symbol]["requests"],
            "lean_requests": counter["n"] - before,
            "baseline_seconds": base[symbol]["fetch_seconds"],
            "lean_seconds": round(time.monotonic() - t0, 3),
            "baseline_cpu_seconds": base[symbol]["fetch_cpu_seconds"],
            "lean_cpu_seconds": round(time.process_time() - c0, 3),
            "expiries_fetched": len({c.expiry for c in snap.contracts}),
            "contracts": len(snap.contracts), "source": snap.source})
    done = [r for r in rows if "error" not in r]
    report = {"mode": "live", "target_month": TARGET_MONTH,
              "measured_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "note": ("修改前（baseline_*）取自 2026-12-01 盤中保存的量測（完整抓取）；修改後"
                       "（lean_*）為現場一次精簡抓取。請求數含 cookie／crumb。"),
              "stopped": stopped, "rows": rows}
    if done:
        report["requests"] = _summary(done, key_before="baseline_requests",
                                      key_after="lean_requests")
        report["seconds"] = _summary(done, key_before="baseline_seconds",
                                     key_after="lean_seconds")
        report["cpu"] = _summary(done, key_before="baseline_cpu_seconds",
                                 key_after="lean_cpu_seconds")
    _emit(report, rows, ("baseline_requests", "lean_requests", "baseline_seconds",
                         "lean_seconds", "baseline_cpu_seconds", "lean_cpu_seconds"), out)
    return 1 if stopped else 0


def _emit(report: dict, rows: list[dict], columns: tuple[str, ...], out: Path | None) -> None:
    header = ["symbol", *columns]
    print("\t".join(header))
    for r in rows:
        print("\t".join(str(r.get(c, r.get("error", ""))) for c in header))
    for key in ("requests", "seconds", "cpu"):
        if key in report:
            print(key, json.dumps(report[key], ensure_ascii=False))
    if report.get("stopped"):
        print("STOPPED:", report["stopped"])
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode", choices=("offline", "live"))
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    return offline(args.out) if args.mode == "offline" else live(args.out)


if __name__ == "__main__":
    sys.exit(main())
