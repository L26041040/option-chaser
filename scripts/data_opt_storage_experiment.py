"""DATA-OPTIMIZATION-001：儲存效率的有界限本機實驗（只連 127.0.0.1 的本機 Postgres，建立／刪除自己的暫存表）。

三個問題，各自用「仿 Production 熵值」的合成資料回答（Production 唯讀量測給了真實的文字大小與 pglz 壓縮比，
合成資料的 pglz 比例先和 Production 對照，對得上才拿來看 lz4／去重／精度的相對差）：
1. TOAST 壓縮法：pglz（現行）vs lz4 的儲存大小與整表讀取時間。
2. 內容去重：共識明細的 60 個月序列在相鄰版本間 89.9% 完全相同（Production 實測）——
   「每個版本存一整份」vs「序列存一次、版本只存雜湊引用」的總大小。
3. 數值表示：Decimal 以 28 位有效數字的字串保存（例：0.1524888492518488306568039072）——
   改成 12 位有效數字時文字／儲存各小多少（**只量測，不建議改：會改變保存的數值，屬金融語意，需 Owner 裁決**）。

用法：PYTHONPATH=. .venv/bin/python scripts/data_opt_storage_experiment.py [out.json]
"""
from __future__ import annotations

import json
import random
import statistics
import sys
import time
from datetime import date, timedelta
from decimal import Decimal, getcontext

import psycopg
from psycopg.types.json import Jsonb

DSN = "postgresql://postgres@127.0.0.1:55432/ocdataopt"
assert "127.0.0.1" in DSN
getcontext().prec = 28
random.seed(20261221)
FIRMS = ["Argus Research", "B of A Securities", "Barclays", "Bernstein", "BMO Capital", "Cantor Fitzgerald",
         "Citigroup", "Deutsche Bank", "Evercore ISI Group", "Goldman Sachs", "JP Morgan", "Jefferies",
         "Keybanc", "Mizuho", "Morgan Stanley", "Needham", "Oppenheimer", "Piper Sandler", "Raymond James",
         "RBC Capital", "Rosenblatt", "Stifel", "Truist Securities", "UBS", "Wedbush", "Wells Fargo"]
SYMBOLS, VERSIONS = 120, 5
SAME_SERIES = 0.899          # Production：相鄰版本整條序列相同的比例


def dec(x: float) -> str:
    return str(Decimal(x) / Decimal(1))      # 28 位有效數字，與 Production 的字串形狀相同


def month_ends(n: int) -> list[str]:
    d, out = date(2026, 11, 30), []
    for _ in range(n):
        out.append(d.isoformat())
        d = d.replace(day=1) - timedelta(days=1)
    return out[::-1]


def series_for(base: float) -> list[dict]:
    out = []
    for on in month_ends(60):
        mean = base * random.uniform(0.7, 1.3)
        stdev = mean * random.uniform(0.04, 0.2)
        out.append({"on": on, "mean": dec(mean), "stdev": dec(stdev), "reason": None, "qualified": True,
                    "dispersion": dec(stdev / mean), "n_analysts": random.randint(5, 40)})
    return out


def effective(base: float) -> list[dict]:
    out = []
    for firm in random.sample(FIRMS, 15):
        t = round(base * random.uniform(0.8, 1.3))
        out.append({"firm": firm, "action": random.choice(["Raises", "Maintains", "Lowers"]),
                    "analyst_key": firm.lower(), "prior_target": f"{t - 5}.0",
                    "published_on": (date(2026, 12, 1) - timedelta(days=random.randint(1, 360))).isoformat(),
                    "target_price": f"{t}.0", "adjusted_price": f"{t}.0"})
    return out


def docs() -> list[tuple[str, int, dict]]:
    rows = []
    for s in range(SYMBOLS):
        base = random.uniform(20, 900)
        series = series_for(base)
        for v in range(VERSIONS):
            if v and random.random() > SAME_SERIES:
                series = [dict(p) for p in series]
                series[-1]["dispersion"] = dec(float(series[-1]["dispersion"]) * random.uniform(0.95, 1.05))
            rows.append((f"S{s:03d}", v, {"series": series, "effective": effective(base)}))
    return rows


def rounded(doc: dict, sig: int) -> dict:
    def r(x):
        return format(Decimal(x), f".{sig}g") if isinstance(x, str) and x[:1].isdigit() and "-" not in x else x
    return {"series": [{k: (r(v) if k in ("mean", "stdev", "dispersion") else v) for k, v in p.items()}
                       for p in doc["series"]], "effective": doc["effective"]}


def size_and_read(conn, table: str, compression: str, rows) -> dict:
    conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.execute(f"CREATE TABLE {table} (symbol text, v int, detail jsonb COMPRESSION {compression})")
    with conn.cursor() as cur:
        cur.executemany(f"INSERT INTO {table} VALUES (%s, %s, %s)", [(s, v, Jsonb(d)) for s, v, d in rows])
    conn.execute(f"VACUUM ANALYZE {table}")
    total = conn.execute(f"SELECT pg_total_relation_size('{table}')").fetchone()[0]
    stored, text = conn.execute(f"SELECT sum(pg_column_size(detail)), sum(octet_length(detail::text)) FROM {table}").fetchone()
    times = []
    for _ in range(5):
        t = time.perf_counter()
        conn.execute(f"SELECT detail FROM {table}").fetchall()
        times.append((time.perf_counter() - t) * 1000)
    conn.execute(f"DROP TABLE {table}")
    return {"rows": len(rows), "table_bytes": total, "stored_bytes": int(stored), "text_bytes": int(text),
            "text_over_stored": round(int(text) / int(stored), 2), "read_all_ms_median": round(statistics.median(times), 1)}


def main(out: str | None) -> None:
    rows = docs()
    report = {"symbols": SYMBOLS, "versions_per_symbol": VERSIONS, "same_series_ratio": SAME_SERIES}
    with psycopg.connect(DSN, autocommit=True) as conn:
        report["server_version"] = conn.execute("SHOW server_version").fetchone()[0]
        report["pglz"] = size_and_read(conn, "dataopt_exp_pglz", "pglz", rows)
        try:
            report["lz4"] = size_and_read(conn, "dataopt_exp_lz4", "lz4", rows)
        except psycopg.Error as e:          # 本機 Postgres 沒編 lz4 時照實記錄
            report["lz4"] = {"error": str(e).splitlines()[0]}
        # 內容去重：序列存一次（以雜湊為鍵），版本只存 effective＋序列雜湊
        import hashlib
        uniq, refs = {}, []
        for s, v, d in rows:
            h = hashlib.sha256(json.dumps(d["series"], sort_keys=True).encode()).hexdigest()
            uniq.setdefault(h, d["series"])
            refs.append((s, v, {"series_ref": h, "effective": d["effective"]}))
        series_rows = [(h[:12], 0, {"series": sr}) for h, sr in uniq.items()]
        a = size_and_read(conn, "dataopt_exp_series", "pglz", series_rows)
        b = size_and_read(conn, "dataopt_exp_refs", "pglz", refs)
        report["dedupe"] = {"unique_series": len(uniq), "versions": len(rows), "series_table": a, "version_table": b,
                            "total_table_bytes": a["table_bytes"] + b["table_bytes"],
                            "vs_baseline_table_bytes": report["pglz"]["table_bytes"]}
        report["precision12"] = size_and_read(conn, "dataopt_exp_p12", "pglz", [(s, v, rounded(d, 12)) for s, v, d in rows])
    print(json.dumps(report, indent=1, ensure_ascii=False))
    if out:
        open(out, "w").write(json.dumps(report, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
