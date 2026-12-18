# aitiolin

Full-stack causal graph builder with:

- Django REST API (`causalproject/`)
- Vue 3 + Vite frontend (`causal-frontend/`)

Features: interactive graph canvas, AI-assisted edge drafting (the OpenAI API or any compatible endpoint, including a model running on your own machine), statistical edge verification, identification analysis (admissibility checklist, backdoor paths, adjustment sets), robustness dashboard (estimator comparison, refutations, sensitivity), time-series causal analysis, and an optional **Causality Agent** that profiles the uploaded data, proposes a reviewable cleaning plan, and suggests a causal model (edges, treatment/outcome candidates, estimator).

This is the canonical setup and operations runbook for the app. For repository-level overview, see `../README.md`.

## Quick Start with Docker

With [Docker Desktop](https://www.docker.com/products/docker-desktop/) (or Docker Engine with the
Compose plugin) installed, one command builds and starts everything. Run it in this folder:

```bash
docker compose up --build
```

Then open `http://localhost:8080` and choose **Try a sample**. No Python, Node.js or LLM key is
needed. The first build downloads the scientific Python packages and takes several minutes; later
starts take seconds. Stop with `Ctrl+C`, or `docker compose down` from another terminal.

- **Local only.** The app is published on `127.0.0.1`, so other computers on your network cannot
  reach it. This setup is for trying the prototype on your own machine, not for hosting it.
- **Your data.** The database, uploads and logs live in the Docker volume `aitiolin-data` and survive
  restarts. `docker compose down --volumes` deletes them. Expired sessions are removed hourly by the
  `purge` container, so no scheduler is needed.
- **Secret key.** A random key is generated on first start and stored in that volume as
  `secret_key`; the backend reads it from there whenever `DJANGO_SECRET_KEY` is not set.
- **Settings.** Optional values go in a file named `.env` next to `compose.yaml` (git-ignored):

  ```
  AITIOLIN_PORT=8080
  # LLM assistance through a model server on this computer, for example Ollama:
  OPENAI_BASE_URL=http://host.docker.internal:11434/v1
  OPENAI_MODEL=<a model that server has loaded>
  OPENAI_TIMEOUT_SECONDS=120
  ```

  Inside a container, `localhost` is the container itself; `host.docker.internal` is your computer.
  For the OpenAI API, set `OPENAI_API_KEY` and `OPENAI_MODEL` instead. See [LLM endpoint](#llm-endpoint).

The images are built from `docker/backend.Dockerfile` (Django behind gunicorn) and
`docker/frontend.Dockerfile` (the built frontend behind nginx, which also proxies `/api`). The
manual setup below is for development.

## Prerequisites

For the manual setup:

- Python 3.11+ (3.11 is what the Docker image and CI use; the pinned versions in `constraints.txt` need at least 3.11)
- Node.js 20+ (LTS recommended)

## Backend Setup (Django)

```bash
cd causalproject
..\..\.venv\Scripts\Activate.ps1
pip install -r requirements.txt -c constraints.txt
copy .env.example .env
# optional: edit .env to enable LLM assistance (see "LLM endpoint" below)
python manage.py migrate
python manage.py runserver 127.0.0.1:8000
```

If you prefer an isolated backend-only environment, create and activate `causalproject/.venv` instead.

`requirements.txt` lists what the backend needs; `constraints.txt` pins the exact version of every
package, including the numerical libraries `requirements.txt` leaves open. The Docker image, CI and
this local install all use it, so the same analysis gives the same numbers everywhere. Installing
without `-c constraints.txt` works, but may pick versions that were not tested. The header of
`constraints.txt` says how to regenerate it after changing `requirements.txt`.

Backend runs at `http://127.0.0.1:8000`.

### Environment Variables

Configured in `causalproject/.env`:

- `DJANGO_SECRET_KEY` - required whenever debug is off; the backend refuses to start without it. If the variable is unset, a file named `secret_key` in the data folder (`AITIOLIN_DATA_DIR`) is used instead; the Docker image generates one there
- `DJANGO_DEBUG` (default: off) - `.env.example` turns it on for local development
- `DJANGO_ALLOWED_HOSTS`
- `DJANGO_CORS_ALLOWED_ORIGINS`
- `DJANGO_CSRF_TRUSTED_ORIGINS`
- `OPENAI_MODEL` (optional) - the model to ask; LLM assistance is unavailable until this is set. There is no built-in default
- `OPENAI_API_KEY` (optional) - required for the OpenAI API only
- `OPENAI_BASE_URL` (optional, default: `https://api.openai.com/v1`) - any OpenAI-compatible endpoint
- `OPENAI_TIMEOUT_SECONDS` (optional, default: `30`, range 5-600) - raise it for slow local models
- `WORKSPACE_RETENTION_HOURS` (optional, default: `24`) - workspace access lifetime
- `WORKSPACE_MAX_UPLOAD_BYTES` (optional, default: `10485760`) - per-upload size cap
- `WORKSPACE_MAX_GRAPHS` (optional, default: `10`) - graphs per workspace
- `WORKSPACE_MAX_ACTIVE` (optional, default: `500`) - cap on unexpired sessions server-wide
- `AITIOLIN_DATA_DIR` (optional, default: `causalproject/`) - where the database, `media/` and `logs/` are kept; the Docker image sets it to the `/data` volume

### LLM endpoint

LLM assistance (Graph Copilot drafts and the agent's model suggestion) is optional and stays off
until it is both configured here and enabled in the app's privacy panel. Two ways to configure it:

- **OpenAI API:** set `OPENAI_API_KEY` and `OPENAI_MODEL`.
- **A model on your own machine:** run a server that speaks the OpenAI chat-completions protocol
  and point `OPENAI_BASE_URL` at it, for example `http://localhost:11434/v1` for
  [Ollama](https://ollama.com) or `http://localhost:1234/v1` for [LM Studio](https://lmstudio.ai).
  Set `OPENAI_MODEL` to a model that server has loaded. No key is needed, and reviewed requests
  do not leave your computer.

The privacy panel shows where requests would go, and the review dialog repeats the destination and
address before each one. A server on `localhost` is labelled as running on this machine; any other
host is shown by name, without a claim about who operates it. The `store=false` option is sent to
the OpenAI API only. Smaller local models propose weaker graphs and sometimes reply with text around
the JSON, which is tolerated; a reply without valid JSON is reported as an error.

## Frontend Setup (Vue)

```bash
cd causal-frontend
npm install
npm run dev
```

Frontend runs at `http://localhost:5173` and proxies `/api` to Django.

From the repository root, you can also run frontend commands through root scripts:

```bash
npm run dev
npm run lint
npm run test
npm run build
```

## Development Commands

### Backend

```bash
cd causalproject
python manage.py migrate
python manage.py test
```

### Frontend

```bash
cd causal-frontend
npm run lint
npm run test
npm run build
```

## API Endpoints

All routes below require an `X-Aitiolin-Session` bearer key and only reach graphs owned by
that session. See [Private prototype workspaces](#private-prototype-workspaces).

| Method | URL | Description |
|--------|-----|-------------|
| POST | `/api/upload_csv/` | Upload dataset CSV, create graph + variables |
| GET | `/api/graph_details/<id>/` | Return graph nodes, edges, positions |
| POST | `/api/save_graph/` | Persist nodes, edges, and node positions |
| POST | `/api/assess_query/` | Identification analysis: admissibility checklist, causal and non-causal paths, adjustment sets |
| POST | `/api/causal_inference/` | Run DoWhy causal estimation; `variable_coding` says how a text treatment or outcome was turned into numbers, `sample` which rows were left out |
| POST | `/api/robustness_dashboard/` | Estimator comparison (with agreement relative to the effect size), refutations, sensitivity, robustness score (null without a baseline estimate) |
| POST | `/api/what_if_analysis/` | Outcome mean if the treatment were set to `treatment_value`, from the estimated effect |
| POST | `/api/root_cause_analysis/` | Variables that differ most between the rows with an unusual outcome and the others; a descriptive ranking |
| POST | `/api/openai/suggest_edges/` | LLM edge suggestions from variable names only |
| POST | `/api/openai/draft_graph/` | LLM draft + statistical verification against uploaded dataset |
| POST | `/api/time_series_analysis/` | Rolling-window temporal causal analysis, edge stability |
| POST | `/api/agent/profile/` | Causality Agent: dataset profile (types, missingness, quality issues) |
| POST | `/api/agent/suggest_cleaning/` | Causality Agent: rule-based, reviewable cleaning plan |
| POST | `/api/agent/apply_cleaning/` | Causality Agent: apply accepted steps, persist a cleaned dataset copy |
| POST | `/api/agent/suggest_model/` | Causality Agent: suggested causal model (edges + roles + estimator), LLM-assisted when an [LLM endpoint](#llm-endpoint) is configured and enabled |
| POST | `/api/agent/estimate_plan/` | Causality Agent: re-evaluate identifiability + recommended estimator against the currently saved canvas graph |
| POST | `/api/agent/compare_models/` | Causality Agent: estimate the effect under competing DAG variants (canvas / minimal / confounder-stressed) and report a stability verdict (`stable` only when the estimates differ by at most 15% of the largest) |

`causal_inference`, `robustness_dashboard`, `what_if_analysis` and `agent/compare_models` answer a
question that the identification checks reject with HTTP 400, `"code": "query_rejected"` and the
`reasons`. With `"exploratory": true` in the request they calculate it, and the response contains
`exploratory: true` and `exploratory_reasons`. The flag has no effect on an accepted question.

## Private prototype workspaces

Since `0.1.0-prototype.1` the API is scoped to anonymous, per-tab workspaces. This changes how
every existing endpoint behaves, so read this before using the API directly.

- **Every `/api/` route requires an `X-Aitiolin-Session` bearer key.** Requests without one get
  `401`; requests for a graph owned by another session get `404`. The frontend creates and stores
  the key in that browser tab's `sessionStorage` automatically - it is not an account, and losing
  it loses access to that workspace until expiry or deletion. Duplicated tabs may copy the key and
  share the workspace.
- **Uploaded and generated files are no longer served from `/media/`.** That route now returns
  `404`, and `graph_image` in API responses points at the ownership-checked
  `/api/workspace/graphs/<id>/image/`. Do not configure a reverse proxy or CDN to serve `MEDIA_ROOT`.
- **LLM assistance is off by default.** Copilot routes return `403` unless the request carries
  `X-Aitiolin-LLM-Mode: review`, and then return `409` with a preview of the exact model, messages
  and settings. Nothing is transmitted until that payload is approved; approval is bound to one
  session, operation and payload hash, single-use, and expires after two minutes. Prompts carry
  variable names and supplied context only - dataset profiles and CSV rows are withheld.
- **Graphs created before this version have no owner** and are deliberately not adopted by the
  first visitor. They stay in the database but are unreachable through the protected API. Keep a
  backup and re-upload the datasets you still need.
- **Upgrading from the 15–17 September layout** (separate `p0`/`p1` apps): `python manage.py migrate`
  carries sessions, ownership links, tracked files and run records over into the new tables before
  dropping the old ones. Back up the database and `media/` first all the same.

### Workspace endpoints

| Method | URL | Description |
|--------|-----|-------------|
| GET/PATCH | `/api/workspace/session/` | Session info; shorten remaining retention |
| DELETE | `/api/workspace/session/data/` | Delete this session's graphs, uploads, cleaned copies, images, runs |
| GET | `/api/workspace/samples/` | List allowlisted guided samples |
| POST | `/api/workspace/samples/<id>/load/` | Load a sample into a new owned graph with a preset hypothesis DAG |
| GET | `/api/workspace/graphs/<id>/runs/` | Recorded analysis-stage snapshots for a graph |
| GET | `/api/workspace/graphs/<id>/image/` | Private graph image delivery |
| GET | `/api/workspace/runs/<run_id>/bundle/` | Export a run bundle; `?file_format=json` or `zip` (default) |

Bundles record dataset hashes, cleaning history, query, seed and dependency versions - not CSV
rows. Reproduction still needs the matching source data and environment; a seed alone is not a
reproducibility guarantee.

### Reviewed comparisons

`/api/analysis/…` adds explicit treatment/control comparisons with reviewed encoding, confidence
intervals where supported and overlap/balance diagnostics, recorded as workspace runs. Routes:
`schema/`, `estimate/`, `history/`, `compare/`, `checks/`, `bundles/preview/`, `bundles/restore/` and
`examples/<id>/load/`. Propensity matching shares a match equally between observations that are
tied for nearest, so the estimate cannot depend on the order of the rows, and it is refused when
no adjustment variable is selected, because then there is nothing to match on. The result lists
how many matches were ties and how many observations were used as matches. The two outcome
regressions are fitted on standardized adjustment variables, so a result does not depend on the
units of a variable: a timestamp in seconds gives the same estimate as the same time in days.
In a subgroup, a bootstrap sample or a random subset of the rows a category of an adjustment
variable can be missing; the regressions then fit those rows without it. The interval of the linear
regression (HC3) leaves out a row that is the only one of its category: a coefficient of its own
fits that row exactly, and HC3 is not defined for it.

**Was it the treatment? PN, PS and PNS.** For two treatment values and an outcome with two values
the result contains `probabilities_of_causation`:

| | Question | Among |
|---|---|---|
| PN, probability of necessity | Would the event have stayed away without the treatment? | treated observations with the event |
| PS, probability of sufficiency | Would the treatment have produced the event? | controls without the event |
| PNS, necessity and sufficiency | Does the event happen with the treatment and not without it? | all observations |

- *They are ranges.* Nobody is observed both with and without the treatment, so the data do not say
  whether the events under both are the same people. Example: 40 of 100 treated had the event and an
  estimated 10 of 100 would have had it anyway. At least 30 of the 40 needed the treatment (PN 75%),
  and up to all 40 if the treatment also prevented the event for some. These are the bounds of Tian
  and Pearl (2000).
- *Single values need an assumption.* If the treatment never prevents the event for anyone, the lower end
  is the value. Tick the box in the panel, or send `"monotonic_effect": true` in the specification.
  The data can contradict the assumption, and then no single values are given, but never confirm it.
- *Testing that assumption in subgroups.* Tick "Check in subgroups" for adjustment variables, or send
  `"subgroups": ["tenure"]`. The method of the comparison is fitted again in every category, or below
  and above the median of a number, up to 20 subgroups. Intervals are widened so that they hold for all
  of them together (Bonferroni). If one lies entirely below zero, the treatment prevents the event for
  somebody there, and no single values are given. It is not assessed where fewer than 10 events, or 10
  observations without the event, would be expected in the smaller group if the treatment changed
  nothing, and not for matching, which has no interval.
- *What the subgroup check can and cannot find.* In simulated data without any effect it found a contradiction
  in 1 to 4% of the datasets, depending on the method and on how few treated observations a subgroup has, and
  in 3 to 7% in the worst situation; exact intervals would allow 2.5% at most. Where the treatment prevented the event in 40%
  of the rows, it found a drop of 20 percentage points in about 80% of the datasets with 500 rows, and a
  drop of 10 points in a third of those with 1,000 rows and 90% of those with 3,000. Smaller drops
  mostly go unnoticed, and so does any that does not follow the selected variables. No
  contradiction is therefore no confirmation.
- *Where they come from.* The observed share with the event in both groups, and the share each group would
  have had under the other treatment, estimated by the method of the comparison (its ATT and ATC). They
  inherit the graph, the adjustment and every problem of overlap, and do not depend on the selected
  target population. For linear regression, which fits a yes/no outcome poorly, that share can lie
  outside 0–100%; the three are then unavailable instead of cut off.
- *How much the method matters.* The checks below list the ranges under every estimator. For churn
  (month-to-month against a two-year contract) PN starts at 61% with linear regression, 86% with
  logistic regression, 98% with matching and 99% with weighting.
- *The range is not a confidence interval.* It says which values fit the estimated shares, and more
  observations do not make it narrower. The bootstrap interval says how far its ends would move with
  another sample. Neither covers a wrong graph, a wrong method or an unobserved confounder.
- *Intervals* are percentile bootstraps with the model refitted, from the lower to the upper end of the range
  or around the single value; none for matching or above 10,000 observations. Samples in which the
  model puts a share outside 0–100% are rejected and counted. If more than a tenth is lost, there is none.
- *How good the intervals are.* Share of 1,000 simulated datasets in which the 95% interval contained the true range,
  where the method's own model is right:

  | Method | Rows | Event without / with treatment | PN | PS | PNS |
  |---|---|---|---|---|---|
  | Linear regression | 300 | 3% / 23% | 99% | 93% | 94% |
  | Linear regression | 300 | 57% / 97% | 95% | 100% | 95% |
  | Logistic regression | 300 | 2% / 20% | 98% | 94% | 93% |
  | Logistic regression | 1,000 | 2% / 20% | 95% | 94% | 93% |
  | Logistic regression | 300 | 80% / 98% | 94% | 98% | 93% |
  | Weighting | 300 | 2% / 20% | 90% | 94% | 93% |
  | Weighting | 1,000 | 2% / 20% | 92% | 93% | 93% |
  | Weighting | 300 | 80% / 98% | 93% | 89% | 93% |
  | Logistic regression | 300 | 98% / 80% | 94% | 100% | 92% |
  | Weighting | 300 | 98% / 80% | 87% | 100% | 92% |
  | Weighting | 1,000 | 98% / 80% | 91% | 100% | 93% |

  The two linear cases have an interval in 87% and 80% of the datasets, the two cases with 300 rows and
  98% / 80% in 98%, the others in all of them. In the last three rows the treatment
  lowers the share, so PS can be anything from 0 to 100% and its interval says the same. What a group would have had under
  the other treatment is learned from the other group, so PN rests on the outcomes of the controls and
  PS on those of the treated observations. If all of them have the same outcome, every bootstrap sample
  repeats the same share and there is no interval; with fewer than 20 of the rarer outcome a note says
  that the interval may be too narrow. Linear regression with adjustment variables is the exception: it
  draws one line through both groups, so its samples still differ, and it keeps the interval with that
  note. With 300 simulated rows that interval contained the true range in 110 of 112 datasets where 1% of
  the controls have the event, but only in 25 of 58 where 2.6% do and a sample without any is a rare
  accident. PNS has no interval if every control has the event or no treated
  observation has it, and gets the note with fewer than 20 controls without the event or fewer than 20
  treated observations with it. To repeat the simulation (it takes long), set
  `AITIOLIN_COVERAGE_DATASETS=1000` and run `python manage.py test causal_app.analysis.test_causation`.
- If the treatment lowers the share with the event, the lower ends are 0%. To ask what the treatment
  prevents, select the other outcome value as the event.

**Checks for a recorded comparison.** `checks/` takes the `run_id` of a recorded comparison and
nothing else. It repeats that comparison's own calculation on its own rows, so every check uses
the two treatment values, the coding, the target population and the adjustment variables of the
estimate it belongs to ("Run checks for this comparison" in the panel):

- *Other estimators*: the estimators that fit the comparison, on the same rows. Adjusted
  estimates that lie more than 15% of the largest one apart are flagged, unless the whole
  difference is smaller than one standard error of the estimate. The unadjusted difference is
  listed for scale and kept out of the verdict.
- *Shuffled treatment*: 100 runs with the treatment values shuffled between the rows. Flagged
  when the estimate does not stand out from what these runs return.
- *Added noise variable*: 20 runs with a variable of pure noise as one more adjustment variable.
  Flagged when the estimate moves by more than 15% of its size and by more than one standard
  error.
- *Random subsets*: 20 runs on a random 80% of the rows. Flagged when the direction changes.
- *Unobserved confounder*: the robustness value of Cinelli and Hazlett (2020) for the linear
  outcome regression on the same rows, with a table of how far the estimate could move. It is a
  number to judge, not a verdict, and says so when the comparison uses another model and when
  the regression fits the rows almost exactly.

A share alone says little about an estimate close to zero: 0.000001 against 0.000002 is 50%
apart. The two 15% rules therefore also require a difference of more than one standard error:
the one recorded with the comparison, or, where it recorded none (matching has no interval, and
an interval can be switched off), the classical standard error of the linear outcome regression
on the same rows. Both numbers are in the message. `compare/` applies the same rule to two
recorded runs, with the larger of their two recorded standard errors; without a recorded
standard error the share alone decides. One standard error is a judgement call, like the 15%.

The checks are refused when the saved data, the graph (its layout included) or the application
changed after the comparison was recorded, and when the recorded estimate does not come out
again; a descriptive difference has none. They are recorded under the comparison's analysis key,
so exporting the checks includes the comparison. The three repeated checks draw from the
comparison's seed and run for up to 10,000 observations. None of the checks can show that the
graph is right or that no unmeasured confounder exists. The robustness dashboard under Run
Inference is a separate analysis with its own variable coding and does not refer to a reviewed
comparison.

The specification format is defined by `validate_spec` in
`causalproject/causal_app/analysis/engine.py`; methods and limits are described in the
[methods guide on aitiolin.io](https://aitiolin.io/methods.html). Backend code lives in
`causalproject/causal_app/analysis/`; the workspace layer is `causalproject/causal_app/workspace/`.

### Retention and cleanup

Access expires 24 hours after creation by default. Expiry removes API access, but **physical
removal requires a scheduler** - arrange for this to run hourly in the backend virtualenv with its
working directory set to `causalproject`:

```sh
python manage.py purge_sessions
```

On Windows, create an hourly Task Scheduler job with program `.venv\Scripts\python.exe`
(from the repository root), arguments `manage.py purge_sessions` and start-in folder
`aitiolin\causalproject`.

If a worker crashed mid-write it can leave a reservation set. Stop **all** application workers
before recovering, never while a request can still write files:

```sh
python manage.py recover_locks --workers-stopped
python manage.py purge_sessions
```

With Docker, the `purge` container already runs the hourly cleanup. Other `manage.py` commands
run inside the backend container, for example `docker compose exec backend python manage.py
purge_sessions`. For the recovery, stop the workers first and run the commands in one-off
containers:

```sh
docker compose stop backend purge
docker compose run --rm backend manage recover_locks --workers-stopped
docker compose run --rm backend manage purge_sessions
docker compose up -d
```

Deletion covers owned server files and records. It does not remove downloaded bundles, host
logs and backups, provider-side records, or the bundled sample CSVs.

Any well-formed session token can open a workspace, so the server refuses new sessions with
`503 session_limit` once `WORKSPACE_MAX_ACTIVE` unexpired sessions exist. Expiry and the
purge free slots; existing sessions are unaffected.

### Release checks

`VERSION` is the version source of truth; keep `causal-frontend/package.json`, its lockfile and
`CHANGELOG.md` aligned. The workflow in `../.github/workflows/` checks exactly that, together with
terminology and tracked runtime files, alongside the backend and frontend test
suites and a Docker job that builds the images, starts the stack and loads a page and the sample
list. Pushing a tag that matches `VERSION`, for example `aitiolin-v0.2.0-prototype.1`, additionally
creates a **draft** prerelease carrying a source archive once those checks pass; nothing is
published until it is edited and published on GitHub.

## Example Datasets

- `../Churn.csv` (repository root) - the built-in telco churn example.
- `../examples/churn/` - a complete worked analysis of Churn.csv (does contract commitment causally reduce churn?), with a PDF report and walkthrough: an effect that *survives* adjustment, refutation and a real sensitivity analysis (about -14.5pp per contract tier after adjusting for tenure; the naive estimate overstates it by ~56%; robustness value 0.21).
- `../examples/worldbank/` - a country-year panel on health expenditure vs. child mortality (World Bank / Our World in Data), with a PDF report and walkthrough: the counterpart example where *functional form* decides the answer - linear-in-levels finds nothing, the log-log specification (enabled by the agent's log-transform cleaning step) finds an elasticity of about -0.44 that is stable across model variants. Both READMEs close with a section on which variables to collect for an improved world model.

## Notes

- Uploaded datasets and generated graph images are written under `causalproject/media/`,
  which is **not** publicly served; they are delivered only through ownership-checked routes.
- `python-dotenv` is used to load `.env`; it is listed in `requirements.txt`.
- The robustness dashboard runs three estimators by default (`linear_regression`, `propensity_score_matching`, `propensity_score_weighting`). `doubly_robust_estimator` is excluded by default due to memory usage in dev. The propensity methods compare two groups: for a treatment with any other number of values they are listed as not applicable, and Reviewed comparison is the place to compare two chosen categories.
- **Text treatments are coded as numbers.** A yes/no column becomes 0/1. A column with more categories is coded 0, 1, 2, … in alphabetical order, and Run Inference, the robustness dashboard and the agent then estimate the change per one step of that code. That assumes the categories are ordered and equally far apart. The result says so and lists the coding; on the Churn sample the two steps of `Contract` are in fact very different in size. Use Reviewed comparison to compare two specific categories.

## Causality Agent (optional)

The **Causality Agent** panel in the main view is an opt-in, staged assistant. Each stage waits for user approval:

1. **Profile data** - per-column types, missingness, cardinality, plus flagged issues (ID-like columns, constant columns, mixed numeric/text, duplicates, outliers, collinear pairs, datetime candidates).
2. **Suggest cleaning plan** - rule-based steps derived from the profile (`drop_column`, `drop_duplicate_rows`, `coerce_numeric`, `normalize_datetime`, `cap_outliers`, `log_transform` for strongly right-skewed positive variables such as money or population - proposed for review, applied in place so the variable keeps its name and effects read as elasticities - and `impute_missing`). Each step shows a rationale; recommended steps are pre-ticked, everything can be unticked. Applying writes a cleaned CSV to `media/datasets/cleaned/` - the raw upload is kept. Once a cleaned copy exists, all analysis endpoints automatically use it. Dropping a column also removes its variable (and any edges touching it) from the graph.
3. **Suggest causal model** - proposes edges (LLM-drafted when an LLM endpoint is configured and enabled, otherwise correlation heuristics with heuristic directions), verifies them statistically with the existing verifier stack, suggests treatment/outcome candidates, checks identifiability of the top pair (DoWhy), and recommends an estimator (propensity methods for binary treatments with confounders, weighting for large samples, regression otherwise). The non-rejected edges are drawn on the graph canvas immediately (status-colored), where they can be modified like any hand-drawn graph; "Review in Copilot" additionally opens per-edge evidence review and pre-fills treatment, outcome, and method in Controls.

The agent works without any LLM: profiling and cleaning are fully deterministic, and model suggestion falls back to statistical heuristics (marked as such in the panel).

Estimates always track the canvas: when the graph is edited (edges or nodes added/removed), the agent panel's identifiability check and estimator recommendation refresh automatically against the adapted graph (debounced, via `/api/agent/estimate_plan/`), and Graph Copilot drafts include the current canvas edges as LLM context. Run Inference, Identification, and the Robustness Dashboard persist the canvas graph before every run, so they always operate on the model as currently drawn.

## Current Interaction Flow

1. Upload CSV from the Dataset sidebar.
2. Drag variables onto the canvas as nodes.
3. Create directed edges by dragging from a node handle to another node (or right-drag as fallback).
4. Use **Graph Copilot** to ask the LLM for edge suggestions. Review each suggestion in the Copilot panel (accept / lock-accept / skip).
5. Use the **Identification** panel to check DAG validity, admissibility, backdoor paths, and minimal adjustment sets.
6. Choose treatment/outcome in Controls and click **Estimate Effect**.
7. Open the **Robustness Dashboard** to compare estimators, inspect refutations, and see the robustness score.
8. Use **Time Series** mode to run rolling-window stability analysis across temporal windows.

Important behavior:

- Uploading a CSV does **not** auto-add nodes/edges to the canvas. Columns must be separated by commas; a row with more values than the header has columns is refused.
- A result stays on screen when the data, graph, treatment, outcome or estimation method changes, and is then marked as outdated. The Robustness Dashboard, which draws random numbers, is also outdated by another analysis seed.
- Exports of the dashboard and of the what-if and root-cause results say what they answer (`context`: graph, treatment, outcome, method, seed, run) and whether the result was outdated when it was exported.
- A question with the badge `reject` is not calculated: the graph has no directed path from treatment to outcome, or the groups do not overlap. "Run anyway (exploratory)" in the agent panel, or "Allow exploratory calculations" in the Identification panel, allows it for this treatment, outcome, graph and dataset. Every such result is marked. A cyclic graph or an effect that is not identified cannot be overridden.
- The `Reset` button clears canvas and analysis results, while keeping the uploaded dataset/variables loaded.
- Node positions are persisted with the saved graph and restored on reload.
- Multi-select is supported with box selection, and the Canvas Details panel shows the current selection state.
- **Graph Copilot** requires a configured [LLM endpoint](#llm-endpoint) and a dataset-linked graph. It calls `draft_graph` when a graph exists, otherwise falls back to `suggest_edges`.
- The Copilot panel shows per-edge confidence, verifier breakdown (LLM prior, marginal and partial association, pair coverage, temporal precedence), and a recommended action (accept / review / reject).
- **How association is measured.** Two numbers: the absolute Pearson correlation. A number and a set of categories: the correlation ratio. Two sets of categories: Cramér's V. A yes/no column counts as a number. The partial check applies the same measure after controlling for up to four other variables, which it names. Categories enter as indicator columns, so no result depends on what a category is called or how the names sort. Text with more than 12 distinct values (an identifier, free text) is not assessed and is never used as a control.
- The Identification panel shows DAG cycle status, admissibility checklist, adjustment sets, IV/frontdoor candidates, and sample/variation diagnostics. Overlap is checked against the adjustment set: for a treatment with categories, a propensity model per category (weak when more than 10% of the observations lie outside the range both groups reach, or more than 1% are almost certain to be in one group); for a numeric treatment, whether at least 5% of its variance is left once the adjustment variables are known. The badge is `trust` only when that check passed, `caution` when overlap is weak or could not be assessed, or when more than 5% of the rows have no treatment or outcome and are left out. The panel sorts the paths between treatment and outcome into causal paths (which follow the arrows and carry the effect) and non-causal paths (backdoor paths and paths through a collider), and says which non-causal paths the adjustment set blocks. A collider keeps a path closed until it, or something it causes, is adjusted for. The verdict comes from d-separation over the whole graph; the lists show at most ten paths of up to six arrows each. "Minimal sets" is one smallest sufficient set, not every one.
- The Robustness Dashboard shows estimator comparison, refuter results (placebo treatment, dummy outcome, random common cause, data subsample), linear sensitivity sweep, and an overall robustness score. Each refuter states what it should find and whether it did: no effect for a shuffled treatment and for a random outcome, about the same estimate with an added random variable and on 80% of the rows, within one standard error or 15% of the estimate, whichever is larger. The score is the mean of how closely the estimators agree, the share of refuters that passed and the share of assumed confounder strengths at which the estimate keeps its sign; it is a summary, not a probability. The baseline is the first estimator that ran and returned a finite number. The sensitivity sweep belongs to a linear regression: curve, standard error and robustness value come from the one behind the baseline, which includes the interactions of the treatment with further causes of the outcome, as DoWhy does. For another baseline there is no sweep, the score leaves that share out, and the standard error of the regression serves only as a yardstick for the size of differences. Estimators that differ by more than 15% of the largest estimate and by more than one standard error are reported as disagreeing; the same limit applies when two Reviewed comparison runs of the same question are compared, and to the agent's `stable` verdict across competing graphs. The 15% is a judgement call, stated wherever it is applied.
- Root-cause analysis compares the rarer value of an outcome with two values with the other one, and the highest tenth of a numeric outcome with the rest (where most rows share the lowest value, the rows above it). `comparison` names both groups and their sizes. An outcome with one value, or with more than two unordered categories, is `unavailable`.
- Time Series mode requires a time column; an entity column is optional. It splits the time range into consecutive windows shared by all entities (each with about the same number of distinct timestamps), lags each entity's full history so a window keeps the earlier values it depends on (a lag is a distance in time: `time_step` states how long one is, and a missing period leaves a gap; only irregularly spaced times are lagged by rows), and returns per-edge lagged associations and stability scores across windows. These are lagged correlations, not causal tests. A window in which no entity has at least three lagged pairs is reported as not measurable and left out of strength and stability; it is not counted as an association of zero. An edge needs two measurable windows before it is classified, and is otherwise reported as `insufficient_evidence` with the number of windows that could be measured. A numeric time column is never read as a timestamp: whole numbers from 1800 to 2200 are calendar years, any other numeric column is an ordered time index shown as it is (`time_kind` in the response says which). Missing values are not filled in; a lagged pair counts only when both of its values were observed, and each window reports its number of observed pairs. The lag of an edge is the one most windows chose (`lag_counts` has the distribution, `best_lag_tied` the lags when several were chosen equally often). Strength is the size of the association whatever its sign, so an edge whose association is at least 0.2 in two or more windows but positive in one and negative in another is reported as `direction_unstable`, not as supported. `chance_p` is how often unrelated series would show an association this strong, corrected for the number of lags tried and for series that move slowly; it assumes that the entities are independent of each other. Above 0.05 an edge is `within_chance`. A variable with three or more unordered categories is `not_assessed`. Several rows for the same time need an entity column that tells them apart.

## VS Code Shell Quickstart

Use two integrated terminals, both opened at the repository root:

Terminal 1 (backend):

```powershell
Set-Location aitiolin\causalproject
..\..\.venv\Scripts\Activate.ps1
python manage.py migrate
python manage.py runserver 127.0.0.1:8000
```

Terminal 2 (frontend):

```powershell
Set-Location aitiolin\causal-frontend
npm run dev
```

Frontend: `http://localhost:5173`.
Backend: `http://127.0.0.1:8000`.

## Data Preprocessing (Backend)

Before analysis, the backend applies column-wise preprocessing:

- Boolean-like values (`true/false`, `yes/no`, `1/0`) are converted to numeric.
- Text columns that hold numbers are read as numbers, including decimal commas (`1.234,5`) and thousands separators (`1,234.5`); which of the two a column uses is decided for the whole column. Words such as `unknown` or `n/a` in such a column count as missing.
- Dates are converted to epoch seconds. Whether `03/04/2024` is April or March is decided for the whole column, from an entry that allows only one reading; dates with points are read day first. A column that mixes both orders is not read as dates.
- Remaining text/categorical columns are encoded to category codes in alphabetical order.
- What was decided or could not be read is reported with the result (`variable_coding`), as a warning where the column was ambiguous.
- Outcomes with two values other than 0 and 1 keep their values. The estimate is then on that scale.
- `inf/-inf` values count as missing. Rows without a treatment or an outcome are left out of every estimate and counted in `sample`; a filled-in treatment or outcome would pull the effect towards zero. The estimate then holds for all rows only if the missing values have nothing to do with the outcome, apart from what is adjusted for.
- Other missing numbers are filled with the column's median, missing categories and columns with two values with the most frequent value (`0.0` where a column has no value at all). How many were filled is reported with the result. Reviewed comparison fills nothing in.
- Time Series mode fills nothing in: it counts observations, and a filled-in value is not one.

This reduces failures from mixed column types and missing values during causal estimation.

## Troubleshooting

- `POST /api/openai/draft_graph/ 400`:
	- Confirm the [LLM endpoint](#llm-endpoint) is configured in `causalproject/.env` (`OPENAI_MODEL`, plus `OPENAI_API_KEY` or a local `OPENAI_BASE_URL`) and the backend was restarted after editing.
	- Confirm a CSV has been uploaded (the graph must have a linked data file).
	- Confirm at least two variables are present in the graph.
	- Check the response body: `{"error": "..."}` will identify the exact failure.
- `ECONNRESET` on `/api/robustness_dashboard/`:
	- The Django dev server process was killed by memory pressure. Reduce the number of requested estimators or lower `num_simulations` in `services.py`.
	- Avoid requesting `backdoor.doubly_robust_estimator` on large datasets.
- Cannot draw edges on the canvas:
	- Ensure at least two nodes are present on the canvas. Edge drawing only works between existing nodes.
	- Try the right-drag fallback: right-click and drag from source node to target node.
	- Clear selection state first (click empty canvas area), then retry edge drawing.
	- If a browser/context-menu still appears, keep the right mouse button held and drag before release.
	- Verify the frontend is running from latest code: `cd causal-frontend`, then `npm run lint && npm test && npm run dev`.
	- Hard refresh the browser tab (Ctrl+F5) after pulling updates.
- `POST /api/assess_query/ 404` while selecting variables:
	- Ensure edges are saved (the frontend now persists edges before assessment).
	- Confirm Django server is running and frontend proxy points to `127.0.0.1:8000`.
- `Found unknown categories ... during transform`:
	- Backend now falls back to safer estimation paths automatically.
- `exog contains inf or nans`:
	- Addressed by preprocessing/imputation; restart Django after pulling latest changes.
- `RuntimeWarning: divide by zero encountered in scalar divide` (statsmodels `linear_model.py`):
	- Harmless: statsmodels' condition-number check divides by a zero eigenvalue when the regression design matrix contains a constant or perfectly collinear column. The estimate is still computed.
	- The warning is suppressed around estimation calls in current code (restart Django after pulling). The underlying data issue is flagged by the Causality Agent profiler (`constant_column` / `collinear_pair`), and the cleaning plan proposes dropping one column of a collinear pair.
