/**
 * 設定頁（Settings／#124）：`Data / API` 兩列，各自「預設／自訂」二選一。
 *
 * 三條需求方裁示直接體現在這支元件的結構裡：
 *
 * 1. **自訂 ≠ 任意 API**——資料源是從後端白名單（`supported_providers`）
 *    來的下拉，不是一個可以填 URL 的輸入框。前端這份下拉只是方便，真正
 *    的防線在後端（`api_app/providers.py`）。
 * 2. **文案只寫「目前支援」**，不寫「推薦」、不做 vendor 比較、不寫未來
 *    規劃——這份清單描述的是系統現在有沒有那支 adapter，跟哪家比較好
 *    無關。有測試守門（`Settings.test.tsx`）。
 * 3. **一個 Provider 一把 credential**——`credentials` 以 provider 為 key，
 *    所以兩列選同一家時本來就是同一筆。第二列因此顯示「與 X 共用」而不是
 *    再要一次同樣的 token。
 *
 * 完整 token 只往一個方向走：使用者打字 → 送出。後端回來的永遠只有遮罩
 * 形式，這支元件也就沒有「把已存 token 顯示出來」的能力可言。
 */
import { useEffect, useState } from "react";

import {
  clearCredential,
  saveCredential,
  saveSettings,
  testCredential,
  type CredentialState,
  type SettingsView,
  type UsageChoice,
} from "./api";
import DeleteMyData from "./DeleteMyData";
import FeedbackForm from "./FeedbackForm";
import OpportunitySearchSettings, { OPPORTUNITY_SETTINGS_ID } from "./OpportunitySearchSettings";
import Diagnostics from "./Diagnostics";
import DisclaimerSection from "./DisclaimerSection";
import VersionInfo from "./VersionInfo";
import { getAuthStatusCached, getSettingsCached, setSettingsCache } from "./fetchCache";
import RoleLogin from "./RoleLogin";
import { adminHash, settingsSectionFromHash } from "./route";
import { roleAtLeast, type Role } from "./superuser";
import { useIsDesktop } from "./useIsDesktop";

/**
 * OG-11（#322）：桌面設定頁左側 subnav 的分頁鍵——內容跟手機版單欄
 * 堆疊逐字相同，只是桌面版把它們拆成「一次只顯示一塊」的分頁，不是
 * 重新設計每一塊各自的內容。
 *
 * CLAUDE-SETTINGS-ROLE-IA-001：原本的「管理後台」分頁移出 Settings，升格
 * 成獨立的管理中心頁（`AdminPage`，`#/admin`）；這份清單只剩個人與系統
 * 設定，Super Admin 另外多一個進入管理中心的入口。
 */
type SettingsSection =
  | "general" | "datasource" | "opportunity" | "diagnostics" | "delete" | "disclaimer";

const SECTION_LABELS: Record<SettingsSection, string> = {
  general: "一般",
  datasource: "資料來源",
  opportunity: "機會搜尋",
  diagnostics: "診斷",
  delete: "刪除我的資料",
  disclaimer: "免責聲明",
};

const SECTION_ORDER: SettingsSection[] =
  ["general", "datasource", "opportunity", "diagnostics", "delete", "disclaimer"];

/** 兩列的識別鍵——與後端 `api_app/providers.py` 的 `USAGES` 同名。 */
type UsageKey = "market_data" | "historical_iv";

const USAGE_TITLES: Record<UsageKey, string> = {
  market_data: "Market Data",
  historical_iv: "Historical IV",
};

const USAGE_ORDER: UsageKey[] = ["market_data", "historical_iv"];

/** 三態的顯示文字（#125）。「尚未驗證」不是第四種狀態，是「已設定但
 *  還沒測」——把它講清楚，好過讓使用者以為存了就等於通了。 */
const STATE_LABELS: Record<CredentialState, string> = {
  unset: "未設定",
  unverified: "尚未驗證",
  ok: "已連線",
  failed: "驗證失敗",
};

type Draft = Record<UsageKey, UsageChoice>;

function draftFrom(view: SettingsView): Draft {
  return {
    market_data: {
      mode: view.market_data.mode,
      provider: view.market_data.provider,
    },
    historical_iv: {
      mode: view.historical_iv.mode,
      provider: view.historical_iv.provider,
    },
  };
}

export default function Settings() {
  const [view, setView] = useState<SettingsView | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  // 使用者剛打的 token，依「資料用途」分開記——即使兩列指向同一個
  // Provider，兩個輸入框仍是各自的欄位；送出時走的才是同一把 credential。
  const [tokens, setTokens] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<UsageKey | null>(null);
  const [testing, setTesting] = useState<UsageKey | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<UsageKey | null>(null);
  // AUTH-06（#313）：軸二狀態——三層角色，決定要不要顯示自訂 provider
  // token 輸入（>= superadmin，AUTH-03 起 credential CRUD 收斂為
  // Super-Admin-only）與跨 owner 管理面板（== superadmin）。
  // CLAUDE-SETTINGS-ROLE-IA-001：`null`＝還不知道角色。三種角色的版面
  // 完全不同，先預設 `"normal"` 的話，Super User／Super Admin 每次進來都會
  // 先閃一下 Normal 版面再整個換掉。
  const [roleState, setRole] = useState<Role | null>(null);
  const role: Role = roleState ?? "normal";
  const isDesktop = useIsDesktop();
  // OG-11（#322）：桌面版 subnav 目前選中哪一塊——手機版不需要這個
  // state（單欄堆疊全部一次顯示），只在 `isDesktop` 分支使用。
  // OS-05（#394）：從機會搜尋頁「調整門檻」（`#/settings/opportunity`）
  // 進來時直接停在那一塊——桌面選中分頁，手機（單欄堆疊）載入後捲過去。
  const [linkedSection] = useState(() => settingsSectionFromHash(window.location.hash));
  const [activeSection, setActiveSection] =
    useState<SettingsSection>(linkedSection ?? "general");
  // 已經在設定頁時網址才改成帶區塊的 hash（例如另一個分頁、書籤或手動
  // 改網址）：元件不會重新掛載，所以要聽 hashchange 才會切到那一塊。
  // 沒帶區塊（`#/settings`）不動目前的分頁。
  useEffect(() => {
    function onHashChange() {
      const section = settingsSectionFromHash(window.location.hash);
      if (section === null) return;
      setActiveSection(section);
      if (!isDesktop) {
        document.getElementById(OPPORTUNITY_SETTINGS_ID)?.scrollIntoView({ block: "start" });
      }
    }
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, [isDesktop]);

  // 角色查詢跟 `RoleLogin` 共用同一份快取（只有第一個真的發請求）。
  // 查不到時當作 Normal——跟 `RoleLogin` 查詢失敗「維持現況」一致，
  // 現況就是還沒登入。之後的登入／登出由 `RoleLogin` 的 `onChange` 更新。
  useEffect(() => {
    let alive = true;
    const { promise, release } = getAuthStatusCached();
    promise
      .then((s) => alive && setRole((prev) => prev ?? s.role))
      .catch(() => alive && setRole((prev) => prev ?? "normal"));
    return () => {
      alive = false;
      release();
    };
  }, []);

  const opportunityReady = view !== null && roleAtLeast(roleState ?? "normal", "superuser");
  useEffect(() => {
    if (isDesktop || linkedSection !== "opportunity" || !opportunityReady) return;
    document.getElementById(OPPORTUNITY_SETTINGS_ID)?.scrollIntoView({ block: "start" });
  }, [isDesktop, linkedSection, opportunityReady]);

  // Normal User 的設定頁只有「刪除我的資料」「免責聲明」與底部登入——
  // Data / API、診斷、管理中心入口都只給登入後的角色，Normal 連掛載都
  // 不掛（也就不會看到任何「你沒有權限」的說明）。
  const privileged = roleAtLeast(role, "superuser");

  // T03（#187）：走快取——與 `IvHistory` 自己那次讀取共用同一份
  // settings 結果，不各自 mount 各抓一次。只在登入後的角色才需要讀：
  // Normal 的畫面上沒有任何東西用得到它。
  useEffect(() => {
    if (!privileged) return;
    let alive = true;
    const { promise, release } = getSettingsCached();
    promise
      .then((v) => {
        if (!alive) return;
        setView(v);
        setDraft(draftFrom(v));
      })
      .catch((e) => alive && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      alive = false;
      release();
    };
  }, [privileged]);

  function choose(usage: UsageKey, choice: UsageChoice) {
    setDraft((prev) => (prev ? { ...prev, [usage]: choice } : prev));
    // 改了選擇就把「已儲存」的提示收掉——留著會讓人以為剛改的那一下也
    // 已經存好了。
    setSaved(null);
  }

  /** 存這一列：模式一定送（後端一次收兩列，所以連同另一列的現況一起
   *  送出），該列有打 token 才連 credential 一起送。 */
  async function save(usage: UsageKey) {
    if (!draft) return;
    setBusy(usage);
    setError(null);
    try {
      let next = await saveSettings(draft);
      const typed = (tokens[usage] ?? "").trim();
      const provider = draft[usage].provider;
      if (typed && provider) {
        next = await saveCredential(provider, typed);
      }
      setView(next);
      setDraft(draftFrom(next));
      setSettingsCache(next);   // T03（#187）：這次拿到的就是最新狀態
      // 送出後就地清掉——完整 token 沒有留在畫面上的理由，留著只是多一份
      // 暴露面。
      setTokens((prev) => ({ ...prev, [usage]: "" }));
      setSaved(usage);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  /** 測試連線（#125）：驗證失敗不是例外，狀態就在回傳的 view 裡。 */
  async function test(usage: UsageKey) {
    const provider = draft?.[usage].provider;
    if (!provider) return;
    setTesting(usage);
    setError(null);
    try {
      const next = await testCredential(provider);
      setView(next);
      setSettingsCache(next);   // T03（#187）
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setTesting(null);
    }
  }

  async function clear(provider: string) {
    setError(null);
    try {
      const next = await clearCredential(provider);
      setView(next);
      setDraft(draftFrom(next));
      setSettingsCache(next);   // T03（#187）
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  // 「Data / API」這一塊的內容手機／桌面逐字相同，抽成一個變數只是
  // 避免兩個分支各自貼一份一模一樣的 JSX（純提取，不改變任何條件式
  // 或渲染結果——手機分支拿到的還是原本那份 `USAGE_ORDER.map(...)`）。
  // CLAUDE-BETA-LAUNCH-FINAL-001：只有 Super User／Super Admin 走得到這裡
  // （Normal 分支更早就 return 了），兩者都能管理**自己 owner** 的
  // credential（設定／測試／清除），所以這塊不再有任何權限說明分支。
  const datasourcePanel = (
    <>
      <h2 className="section-title">Data / API</h2>
      {!view || !draft ? (
        <p className="caption">載入中……</p>
      ) : (
        USAGE_ORDER.map((usage) => (
          <UsageSection
            key={usage}
            usage={usage}
            view={view}
            draft={draft}
            token={tokens[usage] ?? ""}
            busy={busy === usage}
            testing={testing === usage}
            justSaved={saved === usage}
            onChoose={(choice) => choose(usage, choice)}
            onToken={(v) => setTokens((prev) => ({ ...prev, [usage]: v }))}
            onSave={() => void save(usage)}
            onTest={() => void test(usage)}
            onClear={clear}
          />
        ))
      )}
    </>
  );

  // OS-02（#391）：機會搜尋區塊——同樣只有 Super User／Super Admin 走得到。
  // 它自己管草稿與存檔；存好後回來的 view 更新這裡與共用快取，但**不**
  // 重設 Data / API 的草稿（那邊還沒按儲存的修改不該被別塊的存檔蓋掉）。
  const opportunityPanel = !view ? (
    <p className="caption">載入中……</p>
  ) : (
    <OpportunitySearchSettings
      view={view}
      onSaved={(next) => {
        setView(next);
        setSettingsCache(next);
      }}
    />
  );

  const head = (
    <div className="settings-head">
      <a className="nav-back" href="#/">
        ‹ 劇本庫
      </a>
      <h1 className="toolbar-title">設定</h1>
    </div>
  );

  if (roleState === null) {
    return (
      <div className="screen settings-simple">
        {head}
        <p className="caption">載入中……</p>
      </div>
    );
  }

  // Normal User：這裡本來就只有這幾件需要設定的事——桌面／手機同一個
  // 單欄版面，不為了三塊內容硬撐一個左側 subnav。登入區放在最底下、
  // 視覺上收斂（`.settings-login-foot`），不搶主要內容。
  if (!privileged) {
    return (
      <div className="screen settings-simple">
        {head}
        <FeedbackForm />
        <DeleteMyData />
        <DisclaimerSection />
        <div className="settings-login-foot">
          <RoleLogin role={role} onChange={setRole} />
        </div>
        <VersionInfo />
      </div>
    );
  }

  // PB-10（#301）／AUTH-06（#313）：跨 owner 檢視／管理只給 Super Admin
  // ——現在是一個連到獨立管理中心的入口，Settings 本身不再掛載
  // `SuperUserAdmin`，也就不打任何 `/api/superuser/*` 請求。
  const adminEntry = roleAtLeast(role, "superadmin") && <AdminEntry />;

  return (
    <div className="screen">
      {head}

      {error && (
        <div className="notice error" role="alert">
          {error}
        </div>
      )}

      {isDesktop ? (
        <div className="settings-shell">
          <div className="settings-side">
            <nav className="settings-subnav" role="tablist" aria-label="設定">
              {SECTION_ORDER.map((key) => (
                <button
                  key={key}
                  role="tab"
                  aria-selected={activeSection === key}
                  className={activeSection === key ? "chip selected" : "chip"}
                  onClick={() => setActiveSection(key)}
                >
                  {SECTION_LABELS[key]}
                </button>
              ))}
            </nav>
            {adminEntry}
          </div>
          <div className="settings-panel">
            {activeSection === "general" && (
              <RoleLogin role={role} onChange={setRole} />
            )}
            {activeSection === "datasource" && datasourcePanel}
            {activeSection === "opportunity" && opportunityPanel}
            {activeSection === "diagnostics" && <Diagnostics />}
            {activeSection === "delete" && <DeleteMyData />}
            {activeSection === "disclaimer" && <DisclaimerSection />}
          </div>
        </div>
      ) : (
        <>
          <RoleLogin role={role} onChange={setRole} />

          {adminEntry}

          {datasourcePanel}

          {opportunityPanel}

          <Diagnostics />

          <DeleteMyData />

          <DisclaimerSection />
        </>
      )}

      <VersionInfo />
    </div>
  );
}

/** Super Admin 進入管理中心（`AdminPage`）的入口——明顯但不誇張的一張
 *  連結卡，取代原本塞在 Settings 分頁裡的完整管理面板。 */
function AdminEntry() {
  return (
    <a className="card settings-section settings-admin-entry" href={adminHash()}>
      <span className="settings-admin-eyebrow">Super Admin</span>
      <span className="settings-admin-title">
        進入管理中心<span aria-hidden="true"> →</span>
      </span>
    </a>
  );
}

function UsageSection({
  usage,
  view,
  draft,
  token,
  busy,
  testing,
  justSaved,
  onChoose,
  onToken,
  onSave,
  onTest,
  onClear,
}: {
  usage: UsageKey;
  view: SettingsView;
  draft: Draft;
  token: string;
  busy: boolean;
  testing: boolean;
  justSaved: boolean;
  onChoose: (choice: UsageChoice) => void;
  onToken: (value: string) => void;
  onSave: () => void;
  onTest: () => void;
  onClear: (provider: string) => void;
}) {
  const choice = draft[usage];
  const custom = choice.mode === "custom";
  const options = view.supported_providers;
  // 選自訂但還沒挑資料源時，就用清單第一家當預設選擇——目前只有一家，
  // 讓使用者為了一個沒有第二選項的下拉多點一下沒有意義。
  const provider = choice.provider ?? options[0]?.id ?? null;
  const cred = provider ? view.credentials[provider] : undefined;
  const configured = cred?.configured ?? false;
  const state: CredentialState = cred?.status ?? "unset";

  // credential 是 per-Provider 的一把，所以「誰負責輸入它」必須有唯一
  // 答案：**由上而下第一個使用該 Provider 的自訂列**負責，其餘列只說
  // 自己共用。這條規則同時解掉兩種情況——兩列都自訂時輸入框在 Market
  // Data（＝需求方草圖），只有 Historical IV 自訂時輸入框就出現在它那
  // 列，不會變成「要設 token 卻無處可設」。
  const ownerUsage = USAGE_ORDER.find(
    (u) =>
      draft[u].mode === "custom" &&
      (draft[u].provider ?? options[0]?.id ?? null) === provider,
  );
  const ownsCredential = ownerUsage === usage;
  const sharesFrom = ownsCredential ? null : ownerUsage;

  const radioName = `mode-${usage}`;

  return (
    <section className="card settings-section" aria-label={USAGE_TITLES[usage]}>
      <h3 className="settings-usage-title">{USAGE_TITLES[usage]}</h3>

      <label className="settings-choice">
        <input
          type="radio"
          name={radioName}
          checked={!custom}
          onChange={() => onChoose({ mode: "default", provider: null })}
        />
        <span>預設：{view[usage].default_label}</span>
      </label>

      <label className="settings-choice">
        <input
          type="radio"
          name={radioName}
          checked={custom}
          onChange={() => onChoose({ mode: "custom", provider })}
        />
        <span>自訂</span>
      </label>

      {/* #125：選了自訂卻沒真的用上自訂時，說出來。靜默退回會讓使用者
          以為分析用的是他挑的那家資料源，而其實不是。 */}
      {usage === "market_data" && view.market_data_effective.fallback && (
        <p className="notice settings-fallback" role="status">
          目前使用 {view.market_data_effective.source}：
          {view.market_data_effective.reason}
        </p>
      )}

      {custom && (
        <div className="settings-custom">
          {/* 需求方裁示的兩行文案，不多不少：不寫「推薦」、不比較 vendor、
              不寫未來規劃。 */}
          <p className="caption">
            目前支援：{options.map((p) => p.label).join("、")}
          </p>
          <p className="caption">需自行申請 API Token</p>

          <label className="settings-field">
            <span className="caption">資料源</span>
            <select
              className="settings-select"
              value={provider ?? ""}
              onChange={(e) => onChoose({ mode: "custom", provider: e.target.value })}
            >
              {options.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label}
                </option>
              ))}
            </select>
          </label>

          {sharesFrom ? (
            // 共用的那一列**完全不要求輸入**——不論設定過沒有。同一把
            // token 打兩次沒有意義，而「還沒設定所以再給你一個輸入框」
            // 正是需求方要收掉的那條路徑（#127）。
            <p className="caption settings-shared">與上方共用 credential</p>
          ) : (
            <label className="settings-field">
              <span className="caption">API Token</span>
              <input
                className="settings-input"
                type="password"
                autoComplete="off"
                value={token}
                placeholder={
                  configured ? "留白＝維持現有 token" : "貼上 API Token"
                }
                onChange={(e) => onToken(e.target.value)}
              />
            </label>
          )}

          <p className="caption settings-status">
            <span className={`settings-dot state-${state}`} aria-hidden="true" />
            {STATE_LABELS[state]}
            {configured && `　·　已儲存 ${cred?.masked}`}
          </p>

          {cred?.reason && (
            <p className="caption settings-reason">{cred.reason}</p>
          )}

          {/* credential 的操作（測試連線、清除）只屬於持有它的那一列——
              共用列重複一份，按下去做的是同一件事，只會讓人以為有兩把。
              「儲存」兩列都要有：模式選擇是各列自己的狀態，得存得起來。 */}
          <div className="settings-actions">
            {ownsCredential && (
              <button className="pbtn line sm" onClick={onTest}
                     disabled={testing || !configured}>
                {testing ? "測試中……" : "測試連線"}
              </button>
            )}
            <button className="pbtn sm" onClick={onSave} disabled={busy}>
              {busy ? "儲存中……" : "儲存"}
            </button>
            {ownsCredential && configured && provider && (
              <button
                className="text-button danger"
                onClick={() => onClear(provider)}
              >
                清除 token
              </button>
            )}
          </div>

          {justSaved && (
            <p className="caption" role="status">
              已儲存
            </p>
          )}
        </div>
      )}

      {!custom && justSaved && (
        <p className="caption" role="status">
          已儲存
        </p>
      )}

      {!custom && (
        <div className="settings-actions">
          <button className="pbtn sm" onClick={onSave} disabled={busy}>
            {busy ? "儲存中……" : "儲存"}
          </button>
        </div>
      )}
    </section>
  );
}
