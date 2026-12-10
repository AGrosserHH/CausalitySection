# Changelog

## 0.2.0-prototype.1 — 2026-11-30

This version also contains the dated entries below, back to `0.1.0-prototype.1`.

- Fix the Graph Copilot's data check. The AI-draft route checked proposed edges against the upload
  as loaded, where categories and yes/no values are text. Such columns counted as unobserved, so the
  coverage check rejected every edge that touched one and the edge was shown as a conflict: on the
  Churn sample, all edges into `Churn`. The verifier now encodes text columns itself, the way the
  estimators do, and measures coverage on the data as supplied, counting blank cells as missing.
  Copilot confidence, status and recommended action change for data with text columns. The
  Causality Agent's coverage figures now reflect real missing values instead of always being 100%.
- LLM assistance works with any endpoint that speaks the OpenAI chat-completions protocol, set with
  `OPENAI_BASE_URL`. A model server on the same machine (Ollama, LM Studio) needs no key and keeps
  reviewed requests off the internet. The privacy panel and the review dialog name the destination
  and its address; credentials embedded in a URL are never shown. `store=false` is sent to the
  OpenAI API only. Replies with text or a code fence around the JSON are accepted.
  `OPENAI_TIMEOUT_SECONDS` raises the 30-second limit for slow local models.
- **Breaking:** `OPENAI_MODEL` no longer defaults to `gpt-4o-mini`. LLM assistance is unavailable
  until a model is named; installations that set only `OPENAI_API_KEY` must add `OPENAI_MODEL`.
- One-command start with Docker: `docker compose up --build`, then `http://localhost:8080`. The
  backend runs behind gunicorn as a non-root user, the built frontend behind nginx, published on
  `127.0.0.1` only. Data lives in a volume, a secret key is generated on first start, and a second
  container removes expired sessions hourly. `AITIOLIN_DATA_DIR` sets where the database, uploads
  and logs are kept. CI builds the images, starts the stack and smoke-tests it.

## Time-series windows, safer defaults and documentation fixes — 2026-11-15

- Fix time-series windows. Rows were sorted by entity and then cut by position, so with more than
  one entity a "window" held some entities' whole history instead of a period of time, and its start
  and end dates were wrong. Windows are now consecutive periods shared by all entities, each with about
  the same number of distinct timestamps. Lags are taken over each entity's full history, so a window
  keeps the earlier source values its first targets depend on. Results for multi-entity data change.
  The response reports the number of windows formed, the number requested, and a diagnostic when
  there are fewer distinct timestamps than requested windows.
- `DJANGO_DEBUG` now defaults to off. With debug off, the backend refuses to start until a
  `DJANGO_SECRET_KEY` is set. `.env.example` still turns debug on for local development; existing
  local `.env` files without `DJANGO_DEBUG=True` need that line added.
- Fix stale `CausalGUI/` paths, hard-coded local paths and the claim that `.env` already exists in
  the READMEs.
- Remove `website/`. The aitiolin.io pages, including the former technical methods page, are kept
  outside this repository; the README links to the published methods guide instead.

## Upgrade safety, draft prereleases and scheduled cleanup — 2026-09-22

- Migration `0010_workspace_models` now carries rows over from the tables of the former `p0` app
  before dropping them, so an installation that ran the 15–17 September version keeps its sessions,
  ownership links, tracked files and run records. Fresh installations are unaffected. A migration
  test covers the copy.
- Restore the draft-prerelease job that was lost when `.github/` was untracked: a tag matching
  `VERSION` builds a source archive and creates a draft prerelease after the checks pass.
- Add `scripts/schedule_purge_sessions.ps1`, which registers the hourly `purge_sessions` Task
  Scheduler job on Windows.

## Consolidation — 2026-09-17

Structure only; no behaviour change. All five comparison estimators and the legacy estimator return
bit-identical results on the Churn sample before and after.

- Merge the separate `p0` and `p1` Django apps into `causal_app` as `causal_app/workspace/` (sessions,
  privacy, exports) and `causal_app/analysis/` (reviewed comparisons). Frontend code moves to
  `src/workspace/` and `src/analysis/`; components become `WorkspacePanel`, `PrivacyReview`, `AnalysisPanel`.
- Routes move to `/api/workspace/…` and `/api/analysis/…`. Commands become `purge_sessions` and
  `recover_locks`. Settings become `WORKSPACE_*`; the old `P0_*` environment names are still read.
- Recreate the workspace tables under `causal_app` (migration `0010_workspace_models`), which also drops
  the old `p0_*` tables. They only ever held 24-hour session data. Run `python manage.py migrate`.
- Keep the identifiers stored inside exported bundles (`aitiolin.run.v1`, `aitiolin.p1.v1`, the `p1` key,
  `p1_estimate`) so existing exports stay restorable.
- Remove the one-off `scripts/integrate_p1_sources.py`, `p0-source.json` and the installer sections of the docs.

## P1 integration — 2026-09-17

P1 module version: `0.1.0-p1.1`. The existing application version is unchanged;
this is a source integration, not a published release or deployment.

- Add the collapsed Reviewed comparison panel without replacing the existing canvas or agent workflow.
- Make treatment/control values, binary outcome events, target populations, adjustment,
  nominal reference categories, interactions and missing-data handling explicit.
- Add regression and logistic standardized contrasts, propensity weighting and matching,
  plus a separately labelled descriptive comparison. Report appropriate uncertainty
  or an explicit unavailable state, with overlap, balance and effective-sample diagnostics.
- Record named P1 runs in the existing private P0 workspace/export infrastructure.
- Validate P1 JSON/ZIP bundles and restore into a new owned graph after raw/cleaned
  data-hash verification; never import executable code or treat old estimates as new runs.
- Add synthetic randomized-campaign and poor-overlap teaching datasets, methods documentation,
  real-estimator API tests and the read-only P1 backend/frontend CI workflow.
- Wire P1 routes and include its source in the analysis fingerprint.
- Remove silent legacy estimator substitution and unadjusted difference-in-means fallback.
- Correct the delivered numerical test's malformed list-comprehension bracket before integration.

P1 supports independent observations only. Matching intervals, clustered/panel inference,
IV/front-door extensions and heterogeneous-effect models are not added. P1 settings do
not silently change the legacy estimator/agent/robustness configuration.

## 0.1.0-prototype.1 — 2026-09-15

- Add allowlisted Churn and World Bank sample loading, fixed educational DAG presets and a short guide.
- Record immutable analysis-stage snapshots with dataset hashes, cleaning history, configuration,
  seed information, installed versions and evidence. Export JSON/ZIP without raw CSV rows.
- Add anonymous, tab-scoped bearer sessions and graph ownership checks to all existing API routes.
- Add one-use approval for the exact LLM payload; omit statistical profiles from model prompts.
- Make model assistance local/heuristic by default until reviewed provider requests are enabled.
- Add server-data deletion, expiry and a scheduled cleanup command. Disable public media URLs.
- Show refutations, estimator differences and a sensitivity curve before the optional composite score.
- Add backend integration tests, dependency-free helper tests, frontend tests and GitHub CI.
- Add a version source of truth, draft prerelease workflow and targeted terminology checks.
- Verify sample integrity over LF-normalised bytes so Windows checkouts can load the guided examples.
- Name the analysis seed in its validation error; the client omits a cleared seed instead of sending
  an empty header. Stop re-issuing identical identification queries from the estimate flow.
- Fail clearly (410) when a tracked dataset file is missing; purge every expired session in one pass;
  take the process-wide RNG lock only for analysis routes; cap unexpired sessions with
  `P0_MAX_ACTIVE_WORKSPACES`.

This is a prototype patch, not a security certification, causal-method validation or production release.
