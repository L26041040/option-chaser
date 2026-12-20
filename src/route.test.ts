import { describe, expect, it } from "vitest";

import {
  detailHash,
  isOpportunityHash,
  isPrivacyHash,
  isSettingsHash,
  isTrashHash,
  opportunityHash,
  opportunitySettingsHash,
  opportunitySettingsRequested,
  privacyHash,
  scenarioIdFromHash,
  settingsHash,
  trashHash,
} from "./route";

describe("路由", () => {
  it("詳細頁的 hash 認得出自己的劇本", () => {
    expect(scenarioIdFromHash(detailHash("abc123"))).toBe("abc123");
  });

  it("劇本庫是預設畫面", () => {
    expect(scenarioIdFromHash("")).toBeNull();
    expect(scenarioIdFromHash("#/")).toBeNull();
  });

  it("認不得的 hash 回劇本庫，不是停在空白畫面", () => {
    expect(scenarioIdFromHash("#/nope/x")).toBeNull();
  });

  it("id 進出網址都經過編碼，特殊字元不會把路徑切壞", () => {
    const weird = "a/b c";
    expect(detailHash(weird)).not.toContain(" ");
    expect(scenarioIdFromHash(detailHash(weird))).toBe(weird);
  });
});

describe("垃圾桶畫面路由（TR6／#91）", () => {
  it("垃圾桶的 hash 認得出自己", () => {
    expect(isTrashHash(trashHash())).toBe(true);
  });

  it("劇本庫與詳細頁的 hash 都不是垃圾桶", () => {
    expect(isTrashHash("")).toBe(false);
    expect(isTrashHash("#/")).toBe(false);
    expect(isTrashHash(detailHash("abc123"))).toBe(false);
  });

  it("垃圾桶 hash 底下 scenarioIdFromHash 仍是 null（不會被誤判成詳細頁）", () => {
    expect(scenarioIdFromHash(trashHash())).toBeNull();
  });
});

describe("設定畫面路由（Settings／#124）", () => {
  it("設定的 hash 認得出自己", () => {
    expect(isSettingsHash(settingsHash())).toBe(true);
  });

  it("劇本庫、詳細頁、垃圾桶的 hash 都不是設定", () => {
    expect(isSettingsHash("")).toBe(false);
    expect(isSettingsHash("#/")).toBe(false);
    expect(isSettingsHash(detailHash("abc123"))).toBe(false);
    expect(isSettingsHash(trashHash())).toBe(false);
  });

  it("設定 hash 不會被誤判成垃圾桶或詳細頁", () => {
    expect(isTrashHash(settingsHash())).toBe(false);
    expect(scenarioIdFromHash(settingsHash())).toBeNull();
  });
});

describe("隱私頁路由（PB-12／#302，Anonymous Public Beta）", () => {
  it("隱私頁的 hash 認得出自己", () => {
    expect(isPrivacyHash(privacyHash())).toBe(true);
  });

  it("劇本庫、詳細頁、垃圾桶、設定的 hash 都不是隱私頁", () => {
    expect(isPrivacyHash("")).toBe(false);
    expect(isPrivacyHash("#/")).toBe(false);
    expect(isPrivacyHash(detailHash("abc123"))).toBe(false);
    expect(isPrivacyHash(trashHash())).toBe(false);
    expect(isPrivacyHash(settingsHash())).toBe(false);
  });

  it("隱私頁 hash 不會被誤判成其他任何一個既有畫面", () => {
    expect(isTrashHash(privacyHash())).toBe(false);
    expect(isSettingsHash(privacyHash())).toBe(false);
    expect(scenarioIdFromHash(privacyHash())).toBeNull();
  });
});

describe("機會搜尋路由（OS-05／#394）", () => {
  it("機會搜尋頁的 hash 認得出自己，也不會被誤判成其他畫面", () => {
    expect(opportunityHash()).toBe("#/opportunity");
    expect(isOpportunityHash(opportunityHash())).toBe(true);
    expect(isSettingsHash(opportunityHash())).toBe(false);
    expect(isTrashHash(opportunityHash())).toBe(false);
    expect(scenarioIdFromHash(opportunityHash())).toBeNull();
  });

  it("其他畫面的 hash 都不是機會搜尋頁", () => {
    for (const h of ["", "#/", detailHash("x"), trashHash(), settingsHash(), privacyHash()]) {
      expect(isOpportunityHash(h)).toBe(false);
    }
  });

  it("舊設定連結 #/settings/opportunity（UX-02／#475，D3）：是分析師頁、不是設定頁，並要求展開掃描設定", () => {
    expect(opportunitySettingsHash()).toBe("#/settings/opportunity");
    expect(isOpportunityHash(opportunitySettingsHash())).toBe(true);
    expect(isSettingsHash(opportunitySettingsHash())).toBe(false);
    expect(opportunitySettingsRequested(opportunitySettingsHash())).toBe(true);
    expect(opportunitySettingsRequested(opportunityHash())).toBe(false);
    expect(opportunitySettingsRequested(settingsHash())).toBe(false);
  });
});
