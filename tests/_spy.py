"""V3.1-T0（#430）：請求與引擎呼叫計數 spy——#423、#425、#428、#429 共用。

回答一個問題：**某個動作之後，到底打了幾次上游、跑了幾次引擎？** 而且可以依代號
分組，證明「只有該項目有請求、其他項目 0」。

三種計數：

- `chain`：選擇權鏈抓取（`create_app(fetch=...)` 那個接縫；Yahoo／Cboe／yfinance
  在上面一層，對產品而言都是「抓一次這個代號的鏈」）；
- `analyst`：分析師資料抓取（包住 `analyst_source.fetch`）；
- `engine`：引擎分析（包住 `service.run_with_snapshot`，依標的代號分組）。

用法::

    spy = Spy(snapshot)                       # 鏈抓取用這份快照
    app = create_app(fetch=spy.fetch, analyst_source=spy.analyst(source), ...)
    spy.install_engine(monkeypatch)           # 引擎呼叫計數
    with spy.window() as w:
        client.get("/api/scenarios")          # 一個「唯讀」動作
    assert w.total == 0                       # 0 上游、0 引擎
    # 之後：w.chain / w.analyst / w.engine 是 `Counter[symbol]`，w.upstream 是前兩者合計

`window()` 只數視窗內發生的呼叫，不必在每個測試手動算差值。
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field


@dataclass
class Counts:
    chain: Counter = field(default_factory=Counter)
    analyst: Counter = field(default_factory=Counter)
    engine: Counter = field(default_factory=Counter)

    @property
    def upstream(self) -> int:
        """上游請求總數（選擇權鏈＋分析師資料）。"""
        return sum(self.chain.values()) + sum(self.analyst.values())

    @property
    def total(self) -> int:
        """上游請求＋引擎呼叫。唯讀動作的驗收：`== 0`。"""
        return self.upstream + sum(self.engine.values())

    def symbols(self) -> set[str]:
        """這個視窗裡碰到任何上游或引擎的代號集合。"""
        return set(self.chain) | set(self.analyst) | set(self.engine)


class Spy:
    def __init__(self, snapshot=None, *, fetch_fn=None):
        """`snapshot`：鏈抓取回傳這份（固定快照）；`fetch_fn(symbol)`：自訂回傳，
        兩者擇一。都沒給時 `fetch` 會丟 `AssertionError`（用來證明「根本不該抓」）。"""
        self._snapshot = snapshot
        self._fetch_fn = fetch_fn
        self.counts = Counts()

    # ---- 鏈抓取 ----

    def fetch(self, symbol):
        self.counts.chain[symbol] += 1
        if self._fetch_fn is not None:
            return self._fetch_fn(symbol)
        if self._snapshot is None:
            raise AssertionError(f"不該抓選擇權鏈：{symbol}")
        return self._snapshot

    # ---- 分析師資料 ----

    def analyst(self, source):
        """回傳一個包住 `source` 的來源：`fetch(symbol, today)` 照常委派、同時計數。"""
        spy = self

        class _Wrapped:
            name = getattr(source, "name", "spy")
            is_fixture = getattr(source, "is_fixture", False)

            def fetch(self, symbol, today):
                spy.counts.analyst[symbol] += 1
                return source.fetch(symbol, today)

            def __getattr__(self, item):
                return getattr(source, item)

        return _Wrapped()

    # ---- 引擎 ----

    def install_engine(self, monkeypatch):
        import option_chaser.service as service
        real = service.run_with_snapshot
        counts = self.counts

        def counting(request, snap, *args, **kwargs):
            # 依「分析的代號」分組（請求上的 symbol）；快照的代號可能是 fixture 的固定值。
            counts.engine[getattr(request, "symbol", None) or snap.symbol] += 1
            return real(request, snap, *args, **kwargs)

        monkeypatch.setattr(service, "run_with_snapshot", counting)

    # ---- 視窗 ----

    @contextmanager
    def window(self):
        before = Counts(Counter(self.counts.chain), Counter(self.counts.analyst),
                        Counter(self.counts.engine))
        out = Counts()
        try:
            yield out
        finally:
            out.chain = self.counts.chain - before.chain
            out.analyst = self.counts.analyst - before.analyst
            out.engine = self.counts.engine - before.engine

    def reset(self):
        self.counts = Counts()
