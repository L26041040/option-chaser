# Option Chaser

## 1. Operating rules

1. GitHub issues are the canonical task/spec source. If this file conflicts with the latest issue body, follow the issue.
2. Work ticket-by-ticket. For each completed ticket: implement → tests → `/code-review` → fix findings → commit → push → update/close the issue as appropriate.
3. Do not open a PR until the active ticket series is complete or the Owner explicitly asks.
4. Do not touch `#269 / SCALE-18` unless the Owner explicitly authorizes it.
5. Do not expose, request, log, copy, or test real plaintext passwords/secrets.
6. Do not take or paste screenshots unless the Owner explicitly asks. Browser verification is allowed when required by a ticket, but keep screenshot-heavy work to explicit visual-acceptance stages.
7. Session reports: Traditional Chinese with English technical terms kept in English. Put substantive report content in one complete code block. Number reports as `［回報#NNN］`.
   All times in reports use **Taiwan time (Asia/Taipei, UTC+8)**, written like `2026-09-27 22:09 (台灣)`; convert any UTC timestamp from tools/APIs before reporting.
8. Current report sequence: **198 used; next report is 199** (#138 = IDENTITY-RELIABILITY-IMPROVEMENT-001 construction, #139 = TOKEN-REPLAY-FIX-001, #140 = IDENTITY-RELIABILITY-RELEASE-001, #141 = CANONICAL-REDIRECT-FIX-001, #142 = PRODUCTION-TEST-DATA-CLEANUP-001, #143 = OPTIONS-SCANNER-DESIGN-ROAST-001, #144 = OPTIONS-SCANNER-REGRILL-002, #145 = SCANNER-DESIGN-WAYFINDER-003, #146 = OPPORTUNITY-SCANNER-SPEC-001, #147 = OPPORTUNITY-SCANNER-IMPLEMENT-001, #148 = SCANNER-PR-REVIEW-001, #149 = PREVIEW-DB-AUDIT-001, #150 = SCANNER-LIVE-DATA-DELIVERY-001 tickets, #151 = LIVE-TICKET-CORRECTION-001, #152 = LIVE-T1-EXECUTE-001, #153 = LIVE-COMPLETE-001, #154 = PRODUCTION-DELIVERY-001, #155 = SCANNER-V2-TICKETS-001, #156 = SCANNER-V2-BUILD-001, #157 = V2-AUTO-REFRESH-ROUTE-001, #158 = V2-AUTO-REFRESH-FINAL-ROUTE-002, #159 = OPPORTUNITY-PAGE-REDESIGN design-only, #160 = OPPORTUNITY-V3-TICKETS-001, #161 = V3-CONSTRUCTION-001, #162–#163 = V3-PRODUCTION-LIVE-ACCEPTANCE-001, #164 = PERFORMANCE-CORRECTNESS-WAYFINDER-001, #165 = PERFORMANCE-CORRECTNESS-TICKETING-001, #166 = V3.1-TICKETING-REVISION-002, #167 = V3.1-TICKETING-REVISION-003, #168 = V3.1-IMPLEMENTATION-001, #169 = DATA-CORRECTNESS-WAYFINDER-002, #170 = SHARED-CALCULATOR-CORRECTNESS-001 tickets, #171 = SHARED-CALCULATOR-IMPLEMENTATION-001, #172 = V3.1-FINAL-CLOSEOUT-001, #173 = V3.1-RELEASE-001, #174 = VERSION-DISPLAY-HOTFIX-001, #175 = OPPORTUNITY-UX-REDESIGN-001 design-only, #176 = V3.2-UX-PUBLISH-TICKETS-001, #177 = V3.2-BUILD-001, #178 = V3.2-RELEASE-001, #179 = V3.3-REFINEMENT-TICKETS-001, #180 = V3.3-BUILD-001, #181 = V3.3-RELEASE-001, #182 = V3.4-USABILITY-TICKETS-001, #183 = V3.4-IMPLEMENTATION-001, #184 = ANALYST-SOURCE-EXPANSION-RESEARCH-001, #185 = FINAL-ROADMAP-TICKETS-001, #186 = FINAL-ROADMAP-IMPLEMENTATION-001, #187 = FINAL-CLOSURE-IMPLEMENTATION-001, #188 = PRE-RELEASE-DB-AUDIT-001, #189 = PRE-RELEASE-DB-FIX-TICKETS-001, #190 = PRE-RELEASE-DB-FIX-IMPLEMENTATION-001, #191 = FINAL-RELEASE-001, #192 = RADAR-UX-TICKETS-001, #193 = ANALYST-UX-REVISION-001, #194 = ANALYST-MOBILE-DESIGN-002, #195 = ANALYST-MOBILE-DESIGN-003, #196 = ANALYST-UX-IMPLEMENTATION-001, #197 = UX-FINAL-RELEASE-001, #198 = V35-TICKETS-001).
9. **Do not append detailed ticket history to this file.** Keep this file short. After a ticket, update only the active checkpoint below in 1–2 lines. Detailed evidence belongs in GitHub issues, commits, and code review comments.
10. `CLAUDE_HISTORY.md` is the archived legacy project journal. **Do not read it by default.** Read it only when a specific historical question cannot be answered from the current issue/commit/docs.

## 2. Current active project — Seed Warm UI

**Status: complete, including SW-10/SW-11/SW-12 real-device acceptance
and final cleanup rounds.** SW-01–SW-09 (#331–#339, mother issue
**#330** SEED-WARM-SPEC-001), SW-10 (#340), SW-11 (#341), and SW-12
(#342, final cleanup: ⚠️/🚩 user-UI removed entirely, Spread net-cost
history feature fully retired — UI/API/write-path/tests, Heatmap/
Crossover explanation collapsed to one sentence + ⓘ, desktop normal
signal-dot removed) all implemented, tested, code-reviewed, and pushed
to `ui-redesign/seed-warm`. Full detail: closed issues #331-#342. Per
rule 3, **no PR opened** — waiting on Owner real-device acceptance
before cue to open one. Two open items still need Owner action outside
this repo (unchanged since SW-11): (1) from SW-10 #340, confirm
`SUPERUSER_PASSWORD`/`SUPERADMIN_PASSWORD` are scoped to the Preview
environment in Vercel's project settings (see `docs/deploy-vercel.md`),
not just Production; (2) from SW-11 #341, desktop `ScenarioList.tsx`'s
normal-state signal-dot has since also been removed in SW-12 #342, so
this item is now resolved.

ARCH-REVIEW-001 (#343) followed: a five-track architecture health check
of the finished branch. Three tracks returned "no material finding" and
were left alone; fixed only a stale-detail-cache bug after edit, an
archived-edit lifecycle gap, a `request_scope` Protocol leak, table-list
drift guards, and dead symbols/docs (commit `a039a85`). Its one open
item is closed: the Owner dropped the Production `narrow_history` table
(LEGACY-CLEANUP-003).

PR #344 (`ui-redesign/seed-warm` → master) is open; post-review fixes
pushed to it: AUTH-P1-FIX-001 (`8fdc1e3`) and SW-13 usage-summary
refresh (shared `src/usageSummaryStore.ts`). Do not merge without Owner.

DB-LIFECYCLE-AUDIT-001 (audit only): `docs/audits/db-lifecycle-audit-2026-09.md`. Its P1s are implemented by
CLAUDE-DB-HYGIENE-002/003 (PR #347, merged `68d8e30`). **Production rescue done 2026-09-28 (台灣)** by HYGIENE-008's temporary cold-start hook (PR #348, removed by the follow-up cleanup PR): target 18 scenarios / 14 active, NULL + solo = 0, retired tables dropped, all invariants pass. AUTH-07 data migration is therefore complete.

CLAUDE-SETTINGS-ROLE-IA-001: role-aware Settings — Normal sees only Delete / Disclaimer / Login (bottom); SU unchanged; SA gets an entry to the standalone Admin page `#/admin` (`src/AdminPage.tsx`, mounts existing `SuperUserAdmin`, redirects non-SA to `#/settings`).

CLAUDE-BETA-LAUNCH-FINAL-001: `#/admin` Beta Reset (type `Reset`) + select-all batch delete (protected refused); Normal feedback → SA inbox; SU manages its own credentials; `/clear` hook never strands archives on dead branches (recovers them instead).

CLAUDE-MOBILE-CARD-OVERLAP-001: mobile card strategy pill moved to its own `.compact-strategy-row` (no longer overlays Exp); tests freeze `ny_today()` via `tests/conftest.py` + `tests/_frozen_clock.py`.

CLAUDE-MOBILE-CARD-VERTICAL-ROWS-001: mobile card is one-row-per-item (main row → `.compact-price-row` → `.compact-target-time-row` → left-aligned `.compact-strategy-row` → Exp), normal font sizes; PR #353's `useFitText` auto-fit was removed.

OPTION-CHASER-UNIFIED-IDENTITY-001 (builds on IDENTITY-FIX-002's fixed 400 d owner cookie): one user per browser; role lives on `owners.role` (login upgrades, `POST /api/auth/reset-role` downgrades; role session/`__Host-oc_role` retired). Credential kept twice — HttpOnly cookie + `src/credentialStore.ts` (IndexedDB/localStorage, sent as `X-OC-Credential`) — each restores the other. **Merged PR #355 (`0b21c1f`), Production deployed 2026-10-25 04:52 (台灣)**; awaiting Owner real-device acceptance (SU/SA re-enter password once).

OPTION-CHASER-OWNER-CONSOLIDATION-001: **Production done 2026-10-25 06:59 (台灣)** via PR #356's temporary cold-start hook (removed by the cleanup): 9 owners → 1 (the sole Super User, role unchanged, now protected), all 20 scenarios + history on it, old browser identities deleted (not rebound). Restorable backup kept in schema `oc_backup_owner_consolidation_001`; `scripts/owner_consolidation.py --rollback --confirm` reverts. Do not rerun.

OPTION-CHASER-CROSS-DEVICE-ACCOUNT-001: one main account across devices (`api_app/main_account.py`, persisted full id in `main_account`, seeded once from prefix `Tcf2_BUR`); role lives on each device credential (`browser_identities.role`); SU/SA login binds a fresh rotated credential to the main account and absorbs the device's anonymous owner (`Storage.absorb_owner`, conflicts archived in `owner_merge_archive`); reset = log this device out; `DELETE /api/me` refuses the main account. Real 3-browser check: `scripts/cross_device_verify*.{py,mjs}`. **Merged PR #358 (`f1ac69f`), Production deployed 2026-10-25 17:30 (台灣)** (all 3 prod domains: same commit + DB fingerprint `2314bcc802f1`); awaiting Owner real-password 3-device acceptance.

OPTION-CHASER-NORMAL-IDENTITY-RELIABILITY-001 → OPTION-CHASER-IDENTITY-RELIABILITY-IMPROVEMENT-001: Wayfinder map **#359** (research #365/#366 closed; decisions #360 UI-notice half, #362 canonical host, #364 wording still open) → construction mother issue **#368** with IRI-01–IRI-07 done on `claude/context-mhpwv6` (`2d85b42`…`2bf1e00`): IndexedDB timeout fallback, per-tab cache invalidation, identity state header + `identity_tombstones` (sha256, 9 reasons, 400 d) + deterministic fresh credential on `unknown`, 30-day same-token cookie renewal (`OWNER_COOKIE_RENEW_AFTER_DAYS`), five `identity_*` metrics + digest section, main-account delete guards + canonical lock order + `docs/audits/identity-health-audit.sql`, real-browser+Postgres torture `scripts/identity_torture.mjs` (28/28). **TOKEN-REPLAY-FIX-001 (#376, `c47efb6`)**: revoked credentials are dead — `unknown` binds nothing (writes 409 + fresh random credential), `RevokedCredential` guard in storage, client retries once under the binding lock, late unknown echo never clobbers. Spec: `docs/wayfinder/normal-identity-reliability.md`. **Not deployed; no PR opened** (rule 3) — remaining risks (per-origin split across 3 prod hosts #362, FKs deferred, SU rotation lost-response) in 回報#138.

OPTION-CHASER-IDENTITY-RELIABILITY-RELEASE-001: **PR #377 merged to master (`8f430ca`)**, CI green; Vercel Production deployment event succeeded 2026-10-27 05:17 (台灣). #362 landed as cookie-conditional 307 alias→`option-chaser.vercel.app` (`vercel.json`; alias hosts that already hold `__Host-oc_owner` are NOT redirected). Production smoke by the agent was blocked in-session — Owner to check `/api/health` on the 3 hosts + redirect + `identity_tombstones` (see 回報#140). `deploy-smoke.yml` is red on every run (probes Vercel-Authentication-protected deployment URLs) — not a signal.

OPTION-CHASER-CANONICAL-REDIRECT-FIX-001: the edge `redirects` in `vercel.json` (cookie-only) is gone and must not return; #362 is now a frontend start-up gate (`src/canonicalHost.ts`) that redirects alias hosts only after IndexedDB+localStorage are read OK and the server says `X-OC-Owner-Identity: none`. Real-browser check `scripts/canonical_redirect_verify.mjs` (34/34) **requires `--no-proxy-server` + its canary** — the sandbox `HTTPS_PROXY` made an earlier run hit real Production (14 stray test owners/XYZ scenarios, 回報#141). **PRODUCTION-TEST-DATA-CLEANUP-001**: `scripts/cleanup_production_test_owners.py` (dry-run by default, single transaction, backup + verification file; Owner runs it with `DATABASE_URL` — the sandbox has no Production DB access). **Run status: see 回報#142.**

OPTION-CHASER-SCANNER-DESIGN-WAYFINDER-003 (supersedes ROAST-001/REGRILL-002; planning only, nothing built): Owner's plan = analyst consensus screens stocks + supplies the mean target (two independent gates: own-history dispersion percentile ≤ 20%, stdev/mean ≤ 10%, both Settings-adjustable); existing engine does the search/ranking. **Do not reintroduce** price bands, 27-bin models, probability models or an options-vs-stock gate. Docs: `docs/spec/options-scanner/` 01 design v2, 02 wayfinder research (code locations), 03 construction plan P0–P7 (draft); `docs/research/analyst-price-target-data-sources.md`. Wayfinder map **#379** (research #380 closed; decisions #381–#388 open). **OPPORTUNITY-SCANNER-SPEC-001: formal spec = issue #389** (supersedes 03-construction-plan's paid assumptions; budget locked **US$0**; free research `docs/research/free-analyst-price-target-sources.md`: only Yahoo `upgradeDowngradeHistory` has per-firm targets, ToS bans automated collection → blockers B1–B3 in #389 §12). **OPPORTUNITY-SCANNER-IMPLEMENT-001: built on `claude/context-mhpwv6` @ `9385144` (tickets #390–#395 closed; status comment on #389)** — everything except a real data source: only `FixtureAnalystSource` (flagged non-real), Production shows 「尚未設定分析師資料來源」, Yahoo NOT enabled; provisional params injectable via `create_app`. Real-browser check `scripts/opportunity_verify.mjs` (55/55, `--no-proxy-server` + canary; needs `PLAYWRIGHT_CHROMIUM_PATH`). **SCANNER-PR-REVIEW-001: PR #396 open (do not merge without Owner)**; percentile is now **midrank** (#389 comment); Preview not exercised by the agent. **PREVIEW-DB-AUDIT-001: isolation UNKNOWN** (Vercel MCP has no project access; no Neon tool; `/api/health` itself connects → runs DDL, so no safe probe) — Owner to compare Preview vs Production DB host in Vercel env vars (all 5 `factory._ENV_CANDIDATES`) before anyone opens Preview (回報#149). No Production deploy. **SCANNER-LIVE-DATA-DELIVERY-001**: Owner now requires real analyst data (Yahoo `upgradeDowngradeHistory`, US$0, personal use; supersedes "Yahoo NOT enabled"); tickets #397 T1 → (#398 T3 ∥ #399 T2) → #400 T4 (needs **#398+#399**) → #401 T5 → #402 T6 = **the only Owner-acceptance/delivery milestone** (50 stocks, real data, no fixture); #403 = 500-stock follow-up. #398 retry: success = no same-day refetch; failures retry (default 3×, 15 min cooldown, 429 honors Retry-After / 30 min), counted against daily cap. GitHub native blocked-by NOT set (no tool) — text only, Owner to set in UI (回報#151). **LIVE-COMPLETE-001 (回報#153): #397–#401 closed; split false-positive fix `345ea32` (weekly-close evidence) + code-review fixes `5f36676` on `claude/context-mhpwv6`.** #402 local real-data acceptance done (50/50 Yahoo, script `scripts/live402_acceptance.mjs`), report + Owner Preview checklist on #402; **#402 stays open until Owner Preview acceptance**. Cboe returns Cloudflare 403 from the sandbox → chains came from yfinance (not installed on Vercel: Preview search risk); biggest chains ~50–57 s vs 60 s maxDuration. **PRODUCTION-DELIVERY-001 (回報#154): PR #396 merged (`b67dda4`), Production deployed** (all 3 prod domains same commit + DB `2314bcc802f1`). Added stdlib Yahoo direct option-chain fallback (Cboe → Yahoo → yfinance-if-installed; prod verified source=yahoo, AAPL 2880 contracts) and `/api/health.opportunity`. Invisible button root cause = SU role is per-origin (Preview origin had no SU login). SU flows on Production still need Owner (agent has no password); `CRON_SECRET` is not set in Vercel, so all crons 401. #402 open for Owner. **SCANNER-V2-TICKETS-001 (回報#155): V2 tickets #404→#403, #405→(#406,#407)→#408→#409 (delivery); all await Owner+GPT approval — do not build; #405 old/new wording table is a draft pending sign-off.** **SCANNER-V2-BUILD-001 (回報#156): #403–#408 built on `claude/context-mhpwv6` (S&P 500 default universe, fair daily rotation + 32 weekday cron slots + global run lock, PR display, ⓘ help, stock-stage price/upside, per-share/per-contract results; save-as-scenario carries only the clicked row's family); #409 local 503-symbol real-data acceptance done, #409 stays open for Owner. Not merged/deployed; Production crons still 401 until Owner sets `CRON_SECRET`.** **V2-AUTO-REFRESH-ROUTE-001 (回報#157, research only — no tickets/code): recommends keeping Vercel, raising `maxDuration` 60→300 s (Hobby + Fluid) and cutting 32 cron slots to ~6; awaits Owner/GPT decision.** **FINAL-ROUTE-002 (回報#158, research only): PASS — `"fluid": true` + `maxDuration` 300 in `vercel.json`, cron budget ~240 s, `lease_seconds` > 300, 6 slots; agent can create `CRON_SECRET` via Vercel MCP (sensitive type) only with Owner authorization — not built, not set.** **Opportunity page redesign (回報#159, UI/UX design only — no tickets/code): leaderboard with separate 「我的關注」/「系統推薦」, results pre-computed (no search button); canvas `https://claude.ai/artifact/6GCYMghBkPrZQ7f5QZHvhF`; awaits Owner review.** **OPPORTUNITY-V3-TICKETS-001 (回報#160, tickets only): #410 cron/300 s, #411 watchlist, #412 background option analysis (needs #410+#411), #413 leaderboard API (needs #412), #414 new page UI (needs #411+#413), #415 delivery (needs all); all await Owner+GPT approval — do not build; no `ready-for-agent` label; page stays SU/SA-only unless Owner decides otherwise.** **V3-CONSTRUCTION-001 (回報#161): #410–#414 + maintenance #416 (scenario list: only first-add + manual refresh-all; site open/reload/login only read) built on `claude/context-mhpwv6` (`e926cc1`…`c4ea2f7`; #411/#413/#414/#416 closed, #410/#412 open), Preview READY; not merged/deployed. Background analysis `daily_cap=25` (half of free CPU) → picks refresh ~every 2 trading days — Owner decision pending; `CRON_SECRET` set (Production, sensitive) but only effective after a prod deploy; #415 open for Owner acceptance.** **V3-PRODUCTION-LIVE-ACCEPTANCE-001 (回報#163): V2+V3 merged and deployed to Production (PR #417 `06c1fa0`; log-only PRs #418/#419 → `45a4eb1`), `CRON_SECRET` live (cron no longer 401), health OK on 3 hosts, DB fingerprint unchanged. Real runs: analyst data 503/503 attempted over 3 slots; first background option analysis ran 2026-12-01 11:55 UTC (25 queued, 25 processed in 37.4 s; first 12 logged: 2 done, 10 no_candidates — long-dated baseline expiry illiquid on Yahoo, same as local repro; pre-market vs market-hours effect unverified). Leaderboard on Production needs Owner SU login (agent has no password). `daily_cap` still 25; #402/#409/#410/#412/#415 stay open. Hobby keeps only 1 h of runtime logs (read `cron-summary` within the hour).** **PERFORMANCE-CORRECTNESS-WAYFINDER-001 (回報#164, research only — no tickets/code): report `docs/research/opportunity-performance-correctness.md` + evidence dir. Root cause of the empty leaderboard = background analysis runs pre-market (UTC 11 slot) on Yahoo's zeroed quotes (same-day A/B: 9/11 no_candidates pre-market vs 0/11 in market hours); picks cost ~1.6 s CPU each (not 11.1), heavy chains ~55 s → replace the fixed 25 cap with a CPU budget and analyse in market-hours slots. Owner decisions pending (expiry-before-target-month, negative-return "best", broken-wing butterfly ranking, min upside, CPU budget, update time); proposed 7 construction tickets + 1 delivery — do not build until Owner+GPT approve.** **PERFORMANCE-CORRECTNESS-TICKETING-001 (回報#165, tickets only): Epic #420 (Opportunity V3.1) with #421 T1 global strategy policy + Butterfly disabled site-wide, #422 T5 `job_runs`, #423 T2 market-hours analysis, #424 T3 best-strategy eligibility, #425 T4 budgets replace `daily_cap`, #426 T6 lean chain fetch, #427 T7 engine efficiency, #428 T8 states/cache/regression, #429 T9 delivery (Owner closes); native sub-issues + blocked-by set; no `ready-for-agent` — do not build until Owner+GPT approve.** **V3.1-TICKETING-REVISION-002 (回報#166, tickets only): Owner cancelled ALL automatic market-data refresh (no consensus-refresh crons, no leaderboard polling) — rule: no analysis data → auto-fill once at add time; has data → manual refresh only; Opportunity = manual 「刷新全部」 scan (#425); new #430 T0 is the single rule source; #421–#429 revised, #410/#412/#415/#416 annotated (original text kept); analyst-fetch speed-up explicitly excluded (separate wayfinder after acceptance); do not build until Owner+GPT approve.** **V3.1-TICKETING-REVISION-003 (回報#167, tickets only): NO fixed analysis-count cap of any kind (25 and personal 5 both gone; list capacity 30/600 is not an analysis cap); manual scan is truly resumable (「繼續上次掃描」≠「刷新全部」, per-stock persisted progress in scan_runs/scan_items, no refetch of finished stocks, no auto-resume); CPU budget stays **daily 300 s program-measured** shared by scans/single/fill (not per scan; budget exhausted = interrupt, not publish); four distinct times (target-publish / quote / fetch / computed, 「報價時間未知」, failure never overwrites original times); analyst-update rate, option valid-analysis rate and overall status recorded separately (denominator never shrinks; incomplete analyst update ⇒ scan 「不完整」); #398/#402/#403/#409/#411/#414 annotated; do not build until Owner+GPT approve.**

OPPORTUNITY V3.1 IMPLEMENTATION (回報#168, Epic #420): #421–#428 + #430 built on `claude/context-mhpwv6` (manual full scan `docs/spec/options-scanner/manual-scan.md`, unified status catalogue `docs/spec/status-catalogue.md`, one shared daily 300 s program-measured CPU ledger, Butterfly off site-wide, no auto market-data refresh, no fixed analysis cap); **released as one bundle by V3.1-RELEASE-001 (回報#173) — #430 and #425 shipped together; #429 stays open for Owner** (plan: `docs/v3.1-production-acceptance-plan.md`).

DATA-CORRECTNESS-WAYFINDER-002 (回報#169, research only — no tickets/code): `docs/research/opportunity-data-correctness-and-source-evaluation.md` + evidence dir. Yield formula verified correct (19 real rows); root causes = Yahoo option quotes are not synchronized (frozen bid/ask on untraded strikes → impossible quotes the max-return ranking picks), Production still on V3, analyst mean covers only 28–81% of Yahoo's own consensus; B1 (mid-scan mixed versions, non-atomic publish) and B2 (timeout overwrites the previous result — shape introduced by #428) both reproduced. Recommendation: keep Yahoo + data-soundness fixes; **7 Owner decisions pending (report §14) — do not build.**

SHARED-CALCULATOR-CORRECTNESS-001 (回報#170, tickets only — no code): Epic #420 REVISION-005 → #431–#439 (V3.1-T10–T18: quote soundness in the shared calculator, 12-month fair comparison = one baseline expiry for opportunity (supersedes #424's expiry rule), save-as-scenario keeps original pick, timeout keeps old result, consensus-version + atomic publish, analyst raw events (needs Owner storage OK), first-level UI, verifiable yield, integration #439 → #429); spec `docs/spec/options-scanner/shared-calculator-correctness.md`; **await Owner+GPT approval — do not build; no `ready-for-agent`**.

SHARED-CALCULATOR-IMPLEMENTATION-001 (回報#171): #431–#435、#437、#438 built on `claude/context-mhpwv6` (`6351934`…`fc84406`; quote soundness in shared calculator, baseline-expiry-only opportunity, attempt settlement, versioned consensus + atomic publish, save-as keeps `scenarios.origin`, first-level UI + Trend Chart, verifiable yield); #436 external blocker (Yahoo storage permission); #439 local integration done, issues stay open; **released by V3.1-RELEASE-001 (回報#173); #429 stays open**; 12-chain replay `docs/research/evidence/v3.1-shared-calculator/replay-12-chains.json`.

V3.1-FINAL-CLOSEOUT-001 (回報#172): consensus versions moved to new tables (`consensus_versions`/`consensus_detail_versions`); V3-shaped `consensus_snapshots`/`consensus_details` untouched as a write-through compat mirror → migration is purely additive and rollback = Vercel rollback + pause crons (rehearsal `scripts/v31_migration_rehearsal.py`, 8 steps incl. V3 app on V3.1 data); no pointer = "尚未發布" (no latest fallback); scan freezes versions for the whole scope (`scan_runs.frozen_consensus`); older failures never overwrite newer results; consensus versions are no longer auto-pruned (**superseded by V3.5 #463, see `docs/spec/consensus-version-pruning.md`**). **Preview and Production share one Neon DB (not isolated)** — do not open the branch's Preview before splitting it. Released (see next line); #429 production items verified one by one in its comments.

V3.1-RELEASE-001 (回報#173): Owner authorized merge + Production deploy of V3.1 (#421–#435, #437–#439; **not #436**, which stays deferred). PR/merge SHA, deployment ids and the V3 rollback target (`dpl_5yPGSh98VqiE9udPdxzgvQEa1PYH` @ `45a4eb1`) are in the #429/#420 comments and git tag `v3.1.0`; no Preview DB was created and Preview was not used (Owner accepted the shared-DB state); consensus versions stayed un-pruned at that release (superseded by V3.5 #463); #429 stays open (24 h / Owner-login items not marked PASS).

VERSION-DISPLAY-HOTFIX-001 (回報#174): Settings bottom shows 版本 V3.1 / Commit / 發布時間 (Taiwan time). Commit = `/api/health` `backend.commit` (fallback: baked `VERCEL_GIT_COMMIT_SHA`); 發布時間 = build time baked by Vite `define` (`__BUILD_TIME__`, `src/version.ts`) — no hardcoding, no new table/package, no market-data request; shown only when the baked commit equals the health commit.

OPPORTUNITY-UX-REDESIGN-001 (回報#175, UI/UX design only — no tickets/code): Opportunity page re-laid-out (one row = stock / consensus / strategy; expansion order Trend Chart → firm table → best-strategy verification; other strategies + data quality collapsed; incremental per-stock publish states). Canvas `https://claude.ai/artifact/SH6XBiCeMbga6iqWyzqCgg`; handoff + component mapping + data contracts + 7 Owner decisions in `docs/spec/options-scanner/opportunity-ux-redesign.md`. **Awaits Owner review — do not build**; incremental publish would supersede #435's scan-level atomic publish.

V3.2-UX-PUBLISH-TICKETS-001 (回報#176, tickets + specs only — no code): Owner adopted the #175 design with 8 rulings. Epic **#442** → #443 (per-stock progressive publish: consensus and strategy each published per stock in its own transaction, no full-stage barrier, interrupts per work type, V3.1 open-scan conversion) → #444 (UX rebuild, blocked by #443) → bundled V3.2 release. Specs: `manual-scan.md` (V3.2, §12 superseded rules), `opportunity-ux-redesign.md` (rulings + placements), `status-catalogue.md`. **Awaits Owner authorization — do not build.**

V3.2-BUILD-001 (回報#177): #443 + #444 built on `claude/context-mhpwv6` (not merged/deployed, no Preview; Owner acceptance pending). Per-stock progressive publish (`running_v2`/`interrupted_v2` scan states, V3.1 open scans convert lazily, `docs/spec/options-scanner/manual-scan.md` §11 rollback-compat + `scripts/v32_rollback_rehearsal.py`), single-select strategy type, new row/expansion UI (`src/OpportunityDetail.tsx`, `src/opportunity.css`); screens in `docs/research/evidence/v3.2/screens/`.

V3.2-RELEASE-001 (回報#178): PR #445 merged to master (`69d9fa8`), Production deployed 2026-12-09 09:31 (台灣) (`dpl_9gHg6yswfkhmD7ABDvPxCpxufqDa`; 3 prod hosts same commit, DB fingerprint `2314bcc802f1` unchanged); Settings shows V3.2. Rollback target `dpl_7sUCqgoUjYGVmY4b5LZLoZL14buX` (`6e2620b`, V3.1). #442/#443/#444 stay open until Owner trial acceptance; V3.1 open scans convert only on Owner's manual continue/abandon. CI on PR #445: backend 3786 passed / 2 stale-parser failures (fixed in `6cd06ee`, not re-run); Playwright smoke already red on master since #441 (settings regions list lacks 「版本資訊」).

V3.3-REFINEMENT-TICKETS-001 (回報#179, tickets + specs only — no code): Epic **#446** → #447 A (resume after interrupt; root cause unconfirmed) → #448 B (strategy data mismatch investigation; no formula changes) → #449 C (opportunity page slim-down: Trend Chart on row, broker-first expansion, yield-verify UI removed, API contract kept) → bundled V3.3 release. Positioning fixed: opportunity page = consensus radar, scenario library = full calculator. Spec `docs/spec/options-scanner/v3.3-refinement.md` (5 Owner decisions §7). **Await Owner authorization — do not build.**

V3.3-BUILD-001 (回報#180): #447 (resume: cross-day refetch of finished analyst work + lock-busy limbo, proven on Production data; real-browser 2-round check `scripts/scan_resume_verify.mjs`) → #448 (strategy mismatch: Owner's screen mixed COF legs with GOOG numbers, storage consistent, original cause NOT found; stale-response/version guards + save-as 409) → #449 (row Trend Chart batched in the leaderboard `trends`, broker-first expansion, yield-verify UI removed) built on `claude/context-mhpwv6`; **released by V3.3-RELEASE-001 (回報#181)**: Owner authorized merge + Production deploy of #446–#449 (plus the version label V3.3 and a `published_snapshot_id` check in `OpportunityDetail`); PR/merge SHA, deployment id and rollback target are in the #446 comment; #446–#449 stay open until Owner trial acceptance.

V3.4-USABILITY-TICKETS-001 (回報#182, tickets + specs only — no code): Epic **#451** → #452 A (persistent background scan task: auto-resume of an Owner-started scan on quota/rate-limit recovery, nothing keeps running on the page; supersedes "leave page = stop" / "no server auto-continue" / "manual continue after quota reset"; mechanism NOT chosen — feasibility step inside the ticket, free tier only, Owner decides if infeasible) · #453 B (scenario-library edit/archive icons ≥44×44 CSS px) · #454 C (calc-parameter edit → one automatic single re-analysis, supersedes #430 "edit = no analysis"); independent, build order A→B→C then one V3.4 release. Spec `docs/spec/options-scanner/v3.4-usability.md` (§1 supersession table, §6 nine Owner decisions). **Await Owner authorization — do not build.**

V3.4-IMPLEMENTATION-001 (回報#183): #452 (Vercel Queues `scan-wake` topic → TS consumer `api/queues/scan-wake.ts` → `GET /api/cron/scan-wake`; Neon `scan_runs.v32.bg` is the only task truth; bounded 5/15/45 min error retry, 7-day stall; `OC_SCAN_BACKGROUND=off` kill switch; watchdog cron 2×/day never creates scans) + #453 (44×44 mobile hit areas) + #454 (`PATCH` returns `reanalysis`; latest-wins; 409 `superseded`) built on `claude/context-mhpwv6`; **not merged/deployed, no PR**; Queue delivery NOT VERIFIED on Vercel — see `docs/spec/options-scanner/v3.4-usability.md` §8. Tickets #451–#454 stay open for Owner acceptance; roll back only after pausing the scan.

ANALYST-SOURCE-EXPANSION-RESEARCH-001 (回報#184, research only — no code/tickets): `docs/research/analyst-source-expansion-research.md` (+ index `docs/research/README.md`, evidence `docs/research/evidence/analyst-source-expansion/`). **Keep Yahoo**: it matches 96.2% of an independent upstream's (Benzinga, offline HF dataset ≤2020-06) events; no free source adds material events or covers the current 60-month window; Yahoo's real gap = reconstructed 12-month brokers are only ~57% of its own consensus count (cause unverified). Most valuable "new source" = #436 self-archive (AMZN ~7 months before the ~1,000-row cap starts shrinking the 60-month series). Owner decisions pending: #436 retention authority, GOOG/GOOGL dual-class rule, "no coverage" (ERIE-type) classification, optional free Alpaca account for a second-round current-period check.

FINAL-ROADMAP-TICKETS-001 (回報#185, tickets + specs only — no code): Epics **#455** (A: #458 Alpaca check — needs Owner free account + env secrets; #459 Yahoo consensus-count gap) · **#456** (B: #436 = B1, updated; #460 firm normalization; #461 dual-class rule — Owner adopts first; #462 no-coverage state; #463 performance — blocked by #436/#460/#461/#462) · **#457** (C: #464 mobile expand arrow; #465 「歷史共識排名（PR）」 wording; #466 Trend Chart without threshold lines — design adoption first) → delivery **#467** (blocked by #460/#462/#464/#465/#466; others conditional). Roadmap `docs/spec/final-roadmap.md`. **Await Owner review — do not build.**

FINAL-ROADMAP-IMPLEMENTATION-001 (回報#186): #458 Alpaca (not adopted), #459, #436 (archive built, **flag OFF**, licence unconfirmed), #460 (+3 aliases), #462, #464, #465 done; #461 / #463 / #466 = findings or design drafts awaiting Owner adoption; **#467 release requires every important ticket done or explicitly deferred by Owner**. Report: `docs/research/final-roadmap-data-quality.md`, status table `docs/spec/final-roadmap.md` §6. Not merged/deployed, no PR.

FINAL-CLOSURE-IMPLEMENTATION-001 (回報#187): #461 R2 dual-class pooling (whitelist `api_app/dual_class.py`), #463 P4 version pruning (`api_app/consensus_prune.py`, **default dry-run**, spec `docs/spec/consensus-version-pruning.md`, supersedes "never prune"), #466 Trend Chart (no threshold lines, desktop `TrendPanel`, screenshots in `docs/research/evidence/final-closure/screens/`) built; #436 **deferred by Owner** (flag stays off); final rulings in `docs/spec/final-roadmap.md` §7; **#467 meets its integration conditions — awaits Owner authorization** (V3.4 + this round ship together; full CI/deploy at that stage). Not merged/deployed, no PR.

PRE-RELEASE-DB-AUDIT-001 (回報#188, research only — no code/schema/prod changes): `docs/research/pre-release-db-audit.md`. P0=0; P1: #463 pruned versions resurrect on cold start (legacy backfill) + V3 mirror `consensus_snapshots` unbounded → **keep `CONSENSUS_VERSION_PRUNE=dry_run`**; leaderboard 7.15 MB/load × reload every 10 s during scans (Neon free egress 5 GB/mo → outage risk). Fixes proposed, await Owner ruling (include in #467 or not).

PRE-RELEASE-DB-FIX-TICKETS-001 (回報#189, tickets + specs only — no code): Epic **#468** → DB-01 #469 (leaderboard duplicate reads) → DB-02 #470 (scan-time reload throttle, blocked by #469) · DB-03 #471 (prune resurrection + mirror growth) · DB-04 #472 (scan-record lifecycle); **#467 now blocked by #469–#472**; route `docs/spec/final-roadmap.md` §8. Await Owner adoption — do not build.

PRE-RELEASE-DB-FIX-IMPLEMENTATION-001 (回報#190): Epic #468 built on `claude/context-mhpwv6` (`85b81a1` #469 leaderboard 7.29→3.54 MB, `c6681e5` #470 60 s reload throttle, `739db04` #471 no resurrection + mirror keeps newest row/symbol, `605ea8d` #472 scan records 180 d; cleanup flags stay `dry_run`; issues open, no PR/merge/deploy). Report `docs/research/pre-release-db-fix.md`; #467 awaits Owner authorization — first Production dry-run report decides `delete`.

FINAL-RELEASE-001 (回報#191, #467): Owner authorized the bundled release of V3.4 + Epics #455–#457 + #468 (settings label V3.4). Plan, migration/env review, rollback target (V3.3 `dpl_A9E5wY5M5cEyYCLTE6Kvi4dzFkYe` @ `100f0c4`; pause the scan before rolling back) and the acceptance split: `docs/release/final-release-001.md`. PR/merge SHA, deployment ids and Production results are in the #467 comment and 回報#191; cleanup flags stay `dry_run`, `ANALYST_EVENT_ARCHIVE` OFF; **no issue closed until Owner final acceptance**.

ANALYST-UX-REVISION-001 (回報#193, tickets + spec + mockups only — no code; supersedes RADAR-UX-TICKETS-001/回報#192 「策略雷達」): page renamed 「分析師」/Analysts (user-visible only; internal `opportunity` ids kept), nav 劇本庫｜分析師｜設定 with the trash entry moved into the 劇本庫 page → **#474 UX-01**; header keeps only 「掃描設定」+「刷新全部」, all six settings incl. strategy type + sort in the collapsed panel → **#475 UX-02** (blocked by #474). Spec `docs/spec/options-scanner/analysts-ux.md` (D1–D4 final); Await Owner review + authorization — do not build.

ANALYST-MOBILE-DESIGN-002/003 (回報#194–#195, design + ticket/spec only — no code; folded into #475): Owner rejected #194's option B; mobile now uses **progressive disclosure (方案 C)** — collapsed card = rank/symbol/sort metric/PR + price→target/upside/dispersion + 64 px Trend Chart (measured 151 px, 5 full cards at 390×844 vs 359 px/2 today); watch, save-as-scenario, expiry, full strategy, costs, notes move into the expansion. Formally supersedes "collapsed card must not lose information" (#466 mobile, #449 C1 on mobile); desktop unchanged; Trend Chart x-axis `YYYY/MM` adaptive ticks. Mockups (15 boards): `https://claude.ai/artifact/YYptciNrHA1eu8KGy8jCsX`; spec `analysts-ux.md` §3. **Awaits Owner review — do not build.**

ANALYST-UX-IMPLEMENTATION-001 (回報#196): Owner adopted 方案 C; **#474 + #475 built on `claude/context-mhpwv6`** (rename 「分析師」, nav, 掃描設定 panel, mobile compact card measured 151 px / 5 full cards at 360·375·390, six-level PR text colours via `src/prColor.tsx`, mini Trend Chart `YYYY/MM` axis). Results + measurements: `analysts-ux.md` §7; screenshots `docs/research/evidence/analyst-ux/screens/`. **Not merged/deployed, issues stay open** — awaits Owner visual acceptance + release authorization.

UX-FINAL-RELEASE-001 (回報#197): Owner adopted 回報#196 and authorized release. Added **FIX-01 #476** (library `MobileTopBar` overflow for SU/SA: chip + refresh grouped, chip SU/SA below 430 px) and **FIX-02 #477** (smoke "持久登入" flake = test race against the app's deliberate post-login reload; `clickAndAwaitAccountSwitchReload`, no prod change). Release plan/rollback: `docs/release/ux-final-release-001.md`; PR/merge SHA, deployment id and results are in the #475/#476/#477 comments. Flags unchanged (`ANALYST_EVENT_ARCHIVE` off, prune/cleanup `dry_run`); **#474–#477 stay open until Owner real-device acceptance**. Released: PR #478 → master `6e52900`, Production `dpl_CdBm6N7bAKfLuXaKg3hie7jA2Y4U` (rollback target V3.4 `dpl_DTuTwKnyevt79Jv6iKeyupi96EeL`).

V35-TICKETS-001 (回報#198, tickets + specs only — no code): Epic **#479** → #480 V3.5-PERF-01 (extraction speed: stage A baseline → stage B after #481; reuses #463's baseline) · #481 V3.5-PERF-02 (「刷新全部」→「刷新行情」; price / option quotes / analyst data update separately; analyst data manual + optional low-frequency auto — supersedes #430 "no auto schedule" for analyst data only) · #482 V3.5-UX-01 (bottom collapse arrow) · #483 V3.5-UX-02 (library shows Call and Spread best returns side by side, sortable; design draft first) · #484 V3.5-FIX-01 (flaky deadline test, test-only). Page-load speed (~1 s) is deferred research, no ticket. Spec `docs/spec/options-scanner/v3.5-refresh-decoupling.md` (§1 supersession, §9 eleven Owner decisions). **Await Owner review — do not build.**

Public Beta security hardening: PR #346 (`security/public-beta-hardening`)
covers #345 A-1–A-4 and B-1–B-7 — merged.

## 3. Product semantics that must not drift during OG work

Visual work must not change:
- Scenario creation, ownership, archive/restore/delete semantics.
- The existing refresh triggers (as amended by Owner-approved maintenance #416: first add + manual refresh-all only; V3.4 / #451 — built, not deployed — adds background continuation of an Owner-started scan and one re-analysis after a calc-parameter edit).
- Candidate generation, valuation, ranking, family eligibility/selection behavior.
- The rule that headline/champion semantics stay fixed where the tickets specify it.
- Historical IV engine, gating, and its removal/non-rendering scope for unsupported strategy shapes.
- Normal / Super User / Super Admin permission matrix.
- quota, refresh throttle, global vendor fuse.
- credential handling.
- PB-03 migration semantics.
- Existing API contracts, except the two explicitly approved additive OG endpoints/fields in #323 and #324.

Logo policy:
- Real company/ETF logos only.
- Logo.dev ticker endpoint with `fallback=404`.
- If unavailable, show no logo.
- Never substitute initials, monograms, generic stock icons, favicon guesses, or AI-generated logos.

## 4. Separate unresolved AUTH checkpoint

AUTH-01–06 are already merged to master and deployed.

**AUTH-07 #314** data migration is **done** (2026-09-28, 台灣): the Owner's
production identity exists, its `owner_id` was identified, and the canonical
rescue (PB-03 solo migration + NULL-owner lineage) ran in Production via
HYGIENE-008 (dry-run reviewed → executed → post-run plan all zero). Do not
rerun it. The only remaining AUTH-07 item is Owner-only: real-password SU/SA
boundary checks.

## 5. Testing / verification

Frontend:
```bash
npm install
npm run typecheck
npm test
npm run build
PLAYWRIGHT_CHROMIUM_PATH=/opt/pw-browsers/chromium npm run e2e
```

Backend full suite requires the real Postgres test backend when backend code is touched:
```bash
OC_TEST_DATABASE_URL="postgresql://postgres@127.0.0.1:55432/octest" \
PYTHONPATH=. .venv/bin/python -m pytest
```

Environment bootstrap if needed:
```bash
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -e ".[api,yf]" pytest
```

If local Postgres is missing, use `scripts/dev_env.sh` first. Do not silently accept a test run that skipped the Postgres contract half when a backend ticket requires it.

## 6. Canonical references

Use the narrowest source needed; do not preload the project history.

- Active work/spec: latest GitHub issue body under #316 / child ticket.
- Visual truth: Seed Warm Direction A artifact (`https://claude.ai/artifact/TS2KZEjtYPkzGuYDTFd4HA`), superseding the retired Obsidian Gold artifact.
- Code truth: current branch + tests.
- Deployment instructions: `docs/deploy-vercel.md`.
- Older requirement history only if specifically needed: relevant `docs/` file or GitHub issue/commit.
- Legacy long journal: `CLAUDE_HISTORY.md` (read on demand only).

## 7. Session/context hygiene

- Do not read every OG issue up front; read only the current ticket and direct dependencies.
- Do not read `CLAUDE_HISTORY.md` during normal implementation.
- Do not paste full test logs or huge diffs back into context unless diagnosing a failure.
- Prefer targeted file reads/searches over dumping whole large files.
- If context starts degrading, finish the current coherent checkpoint, commit/push it, leave a concise issue checkpoint, and start a fresh session.
- `/clear` is not a substitute for keeping bootstrap context small; this file is intentionally kept compact for that reason.
