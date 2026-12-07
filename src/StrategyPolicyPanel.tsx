import { useEffect, useState } from "react";

import { getStrategyPolicy, putStrategyPolicy, type StrategyPolicy } from "./api";
import { setStrategyPolicy } from "./strategyPolicy";

/**
 * 策略管理（V3.1-T1／#421，只在 Super Admin 的管理中心掛載）。
 *
 * 全站允許使用哪些策略類型。這**不是個人偏好**：個人選擇永遠是這裡允許集合的
 * 子集合。儲存只是存設定——不打任何上游、不重新分析；既有結果在讀取時依新政策
 * 過濾，資料不刪，切回來原樣還在。被鎖定的類型（Butterfly）不能打開：要先完成
 * 策略正確性驗收、再改程式才能解鎖。
 */
export default function StrategyPolicyPanel() {
  const [policy, setPolicy] = useState<StrategyPolicy | null>(null);
  const [draft, setDraft] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let alive = true;
    getStrategyPolicy()
      .then((p) => {
        if (!alive) return;
        // 回應形狀不對（例如代理或舊後端）就當載入失敗，不讓面板崩潰。
        if (!Array.isArray(p?.catalog) || !Array.isArray(p?.enabled)) {
          setError("策略政策讀取失敗");
          return;
        }
        setPolicy(p);
        setDraft(p.enabled);
      })
      .catch((e) => alive && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      alive = false;
    };
  }, []);

  if (policy === null) {
    return (
      <section className="card settings-section" aria-label="策略管理">
        <h3 className="settings-usage-title">策略管理</h3>
        {error ? <p className="notice error" role="alert">{error}</p>
               : <p className="caption">載入中……</p>}
      </section>
    );
  }

  const changed = draft.join() !== policy.enabled.join();

  function toggle(id: string) {
    setSaved(false);
    setDraft((prev) => {
      const next = prev.includes(id) ? prev.filter((f) => f !== id) : [...prev, id];
      // 保持正規順序，和後端存法一致。
      return policy!.catalog.map((c) => c.id).filter((f) => next.includes(f));
    });
  }

  async function save() {
    setBusy(true);
    setError(null);
    try {
      const next = await putStrategyPolicy(draft);
      setPolicy(next);
      setDraft(next.enabled);
      setStrategyPolicy(next);
      setSaved(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card settings-section" aria-label="策略管理">
      <h3 className="settings-usage-title">策略管理</h3>
      <p className="caption">
        全站可以使用哪些策略類型（不是個人偏好：每位使用者的選擇只能從這裡允許的類型中挑）。
        儲存只會更新設定，不會重新分析、也不會刪除任何資料。
      </p>
      <div role="group" aria-label="全站啟用的策略類型" className="family-options">
        {policy.catalog.map((c) => (
          <label key={c.id}
                 className={draft.includes(c.id) ? "family-option selected" : "family-option"}>
            <input
              type="checkbox"
              checked={draft.includes(c.id)}
              disabled={c.locked || busy}
              onChange={() => toggle(c.id)}
            />
            <span>{c.label}</span>
            {c.locked && (
              <span className="caption">
                {" "}停用（{c.locked_reason ?? "需先完成正確性驗收"}）
              </span>
            )}
          </label>
        ))}
      </div>
      {error && <p className="notice error" role="alert">{error}</p>}
      {saved && !changed && <p className="caption" role="status">已儲存。</p>}
      <button type="button" className="btn" disabled={!changed || busy || draft.length === 0}
              onClick={save}>
        儲存
      </button>
    </section>
  );
}
