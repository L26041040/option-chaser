#!/usr/bin/env python
"""把 WAYFINDER-001 研究（2026-12-01 盤中）存下來的引擎輸入（pickle，不在 repo 裡）轉成可重現的精簡輸入：
每檔一個 JSON＝真實 Yahoo 選擇權鏈（只留六點規則選中的到期日）＋當時的分析師平均目標價與目標月份。

    PYTHONPATH=. .venv/bin/python docs/research/evidence/opportunity-data-correctness/build_inputs.py <pickle 目錄>
"""
from __future__ import annotations

import dataclasses
import json
import pickle
import sys
from pathlib import Path

from option_chaser.data.snapshot import snapshot_today
from option_chaser.timeframe import TargetMonth, calendar_anchor, select_expiries, tradable_expiries

OUT = Path(__file__).with_name("inputs")


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for path in sorted(Path(sys.argv[1]).glob("*.pkl")):
        inp = pickle.loads(path.read_bytes())
        req, snap = inp["request"], inp["snapshot"]
        today = snapshot_today(snap.fetched_at)
        anchor = calendar_anchor(TargetMonth.from_key(req.base_params.target_month))
        sel = select_expiries(tradable_expiries({c.expiry for c in snap.contracts}, today), anchor)
        keep = set(sel.expiries)
        all_expiries = sorted({c.expiry for c in snap.contracts})
        reduced = dataclasses.replace(snap, contracts=tuple(c for c in snap.contracts if c.expiry in keep))
        doc = {"symbol": snap.symbol, "target_price": req.base_params.target_price,
               "target_month": req.base_params.target_month, "anchor": anchor.isoformat(),
               "all_expiries": all_expiries, "selected_expiries": sorted(keep),
               "contracts_total": len(snap.contracts),
               "snapshot": dataclasses.asdict(reduced)}
        (OUT / f"{snap.symbol}.json").write_text(json.dumps(doc, separators=(",", ":")), encoding="utf-8")
        print(snap.symbol, snap.fetched_at, "spot", snap.spot, "contracts", len(snap.contracts), "→", len(reduced.contracts))


if __name__ == "__main__":
    main()
