# Changelog

## Corrections to PN, PS and PNS and to the regressions — 2026-12-18

Not yet part of a tagged version. Found by reading the code of 2026-12-17 again, by trying it on
unusual data and by a second, independent review. The bundled churn sample gives the same numbers as
before.

- No bootstrap interval where every sample gives the same number. If every control had the event, PN and
  PNS were shown with an interval from 0% to 0%, and PS and PNS if no treated observation had it. The
  rule of 2026-12-17 covered only the opposite cases, 100% to 100%. In a simulation with 300 rows where
  98% of the controls had the event, 3% of the datasets got such an interval, and it cannot contain
  the true range.
- The note that an interval may be too narrow now also appears at this end of the scale, and for PNS. In
  that simulation the 95% interval of PN contained the true range in 87% of the datasets with weighting
  and in 94% with logistic regression; the README has the new rows. If no quantity keeps an interval,
  `interval.status` is `unavailable` with the reason.
- Subgroups of a numeric variable are labelled with as many decimals as it takes. A split at 0.00005
  read "up to 0" and "above 0", and the values 0.0000001 and 0.0000002 both read "= 0". A variable
  whose median is its lowest value now reads "= 0" and "above 0". The panel also keeps apart two
  rows that were recorded under the same label; it mixed them up when another run was shown.
- Linear and logistic regression no longer refuse a variable with large values as a rank-deficient design.
  This happened with Unix timestamps that span a few days, with timestamps in milliseconds and with
  doses of very large values. Both are now fitted on standardized columns, as the propensity model
  always was, so no result depends on the units of a variable. The check for an unobserved confounder
  does the same.
- With a timestamp, a very large amount, or a year together with an interaction, earlier estimates were
  off from the eighth significant digit, at worst from the fifth. A comparison recorded earlier with such
  a variable may therefore no longer be reproduced to nine digits. Its checks then ask you to run the
  comparison again. Other estimates agree with the earlier ones to nine digits or more.
- A category that is missing in part of the rows no longer stops the two regressions. It did so in three
  places. A subgroup without the reference category of another variable was not assessed. One or two
  rows in a category of their own left PN, PS and PNS without a bootstrap interval, because every
  sample without those rows counted as failed. And the check on random subsets of the rows gave no
  verdict. Such rows are now fitted without the missing category, as if they had been prepared on
  their own. No estimate changes; the bootstrap intervals of PN, PS and PNS can differ where a
  category has only a few rows, because samples that used to fail now count.
- Linear regression no longer gives a result for one order of the rows and an error for another. With a
  single row in a category, its standard error (HC3) divided 0 by 0, and rounding decided whether that
  failed: in 1 to 10 of 200 orders of the datasets tried, with the message that the regression failed
  or separated. That row is now left out of the sum, which gives the standard error of the fit without it.
  Other intervals of the linear regression are the same to 13 digits.
- Linear regression with adjustment variables keeps its bootstrap intervals where all of a group have
  the same outcome, as long as its samples differ. They do, because one line is drawn through both
  groups. The rule of 2026-12-17 removed the interval of PN if no control had the event, and that of
  PS if every treated observation had it, and said that the samples could not show the uncertainty. A
  note now says that the interval may be too narrow. In a simulation the interval of PN contained the
  true range in 110 of 112 datasets without a control that has the event where 1% of the controls
  have it, and in 25 of 58 where 2.6% do and none among 150 controls is a rare accident.
- The note on a subgroup with too few cases could contradict itself: "about 10 of them would be
  expected with the event ... At least 10 are needed." It now gives one decimal there: about 9.7.
- README: the table on how good the bootstrap intervals are was measured again with the final code, every
  row with 1,000 datasets. Entries moved by up to 2 points. The corrections are not the reason: on the
  same datasets the code of 2026-12-17 gives the same numbers in the rows that were compared (both
  linear rows, and the first 120 datasets of two others), apart from the intervals that the linear
  regression now keeps.
- README: without any effect, the subgroup check reports a contradiction in 1 to 4% of the datasets, not
  in 1 to 1.5% on average. A further simulation with seven subgroups and few treated observations gave
  0.8 to 2.4% for linear regression, 2.4 to 4.2% for logistic regression and 2.6 to 3.1% for weighting;
  exact intervals would allow 2.5%. The check itself is unchanged.

## Subgroup check for the assumption behind PN, PS and PNS — 2026-12-17

Not yet part of a tagged version. No existing number changes.

- Reviewed comparison can test the assumption that the treatment never prevents the event. Tick "Check in
  subgroups" for adjustment variables (`subgroups` in the specification). The effect is then
  estimated in every category, or in each half of a numeric variable. If the treatment lowers the
  share with the event in one of them by more than chance explains, the assumption is contradicted
  and no single values are given, even if the average effect is positive.
- The variables are selected before the run and recorded with it. Intervals are widened for the number
  of subgroups, and a subgroup with too few cases is not assessed.
- A check without a contradiction is not a confirmation, and the result says so.
- A bundle recorded with selected subgroups cannot be restored by an earlier version. Others can.

## Bootstrap intervals of PN, PS and PNS — 2026-12-17

Not yet part of a tagged version. The ranges themselves do not change. Intervals change only where
bootstrap samples gave an impossible share, or where a group has no case to learn from. The bundled
churn sample gives the same numbers as before.

- A bootstrap sample in which the model puts a share outside 0–100% is now rejected, as the estimate
  itself always was, instead of cut off and used. If more than a tenth is lost, there is no interval
  and the result says why. This concerns linear regression of rare or very common events.
- The result reports how many samples each of the three rests on
  (`successful_replicates_by_quantity`) and how many were rejected and why (`rejected_replicates`). The
  panel shows both.
- No interval for PN without a single control that has the event (PS: without a treated observation
  that does not). It was shown as 100% to 100%, however few observations there were. Below 20 such
  cases a note says that the interval may be too narrow. Both follow from a simulation of how often
  the intervals contain the truth; see the README.
- The explanation in the panel tells three uncertainties apart: the range, the bootstrap interval, and the
  sensitivity to graph, method and unobserved confounding, which neither of the two contains.
- Continuous integration uses the current major versions of the GitHub actions (Node 24). The formatting
  warnings of the Vue templates are gone.

## Probabilities of necessity and sufficiency — 2026-12-17

Not yet part of a tagged version. No existing number changes.

- Reviewed comparison shows PN, PS and PNS for two treatment values and an outcome with two values: in
  what share of the cases the event would have stayed away without the treatment, in what share of
  the others the treatment would have produced it, and for what share of all it makes the difference.
  Each comes with the question in the names of your variables, a bootstrap interval where the method
  allows one, and an explanation in the panel.
- They are ranges (the bounds of Tian and Pearl 2000), because nobody is observed both with and without
  the treatment. Single values are given only if you assume that the treatment never prevents the
  event for anyone (`monotonic_effect`), and not where the estimates contradict that.
- The checks of a comparison list the ranges under every estimator. In the churn sample PN starts at
  61% with linear regression and at 99% with weighting, so one number would not be a finding.
- A bundle recorded with the assumption cannot be restored by an earlier version. Others can.

## Fixes to estimates, sensitivity and rejected questions — 2026-12-17

Not yet part of a tagged version. Results change where the treatment or the outcome has missing
values, where the graph has further causes of the outcome (sensitivity curve and robustness value),
where matching or weighting is the baseline (no sensitivity curve, another score), and for the
root-cause ranking of rare outcomes. The bundled samples give the same numbers as before.
API clients: `causal_inference`, `robustness_dashboard`, `what_if_analysis` and
`agent/compare_models` answer a rejected question with HTTP 400 unless `exploratory` is true, and
`robustness_score` can be null.

- Fix effects pulled towards zero by missing values. A missing treatment or outcome was filled in with
  the median, so 0 and 1 could become 0, 0.5 and 1, and with 30% of the treatments missing an effect of
  2 came out as 1.5 with the badge `trust`. Such rows are now left out of every estimate, and each
  result says how many and why (`sample`). Above 5% the badge is at most `caution`. Filled values of
  other variables are counted and reported, and a column with two values is never given a third.
  (A bundle whose recorded cleaning filled an evenly split 0/1 column with 0.5 no longer restores.)
- Fix a baseline taken from a method that had not run. Matching named first for a treatment with three
  values became the baseline without an estimate, and the score was 0; in the other order it was 1.
  The baseline is now the first method that ran and returned a finite number. Without one there is
  no score.
- Fix a sensitivity analysis that mixed models. The curve started at the baseline estimate, while the
  standard error and the robustness value came from another regression, so the curve reached zero at
  0.28 where the robustness value said 0.40. All of them now come from the regression behind the
  baseline, which the result names (`model`). For matching and weighting the analysis is unavailable,
  says why, and is left out of the score.
- Fix root-cause scores that were all zero for an event in fewer than 10% of the rows, and for amounts
  that are mostly zero. The rarer of two values is compared with the other one. For an outcome with one
  value, or with categories without an order, the answer is `unavailable` with the reason.
- Fix estimates for questions the identification checks reject. Without a directed path from treatment to
  outcome, or without overlap, nothing is calculated. "Run anyway (exploratory)" calculates it for this
  one question; the result stays marked.
- Mark a result as outdated when another estimation method is chosen, and the robustness dashboard when
  the analysis seed changes.
- Exports of the dashboard and of the what-if and root-cause results contain the question, the graph, the
  settings, the run and whether the result was outdated (`context`).

## Fixes to reading, coding, time series and saving — 2026-12-17

Not yet part of a tagged version. Results change for two-valued outcomes not coded 0/1, for text
columns that hold numbers or dates, for time-series edges, for the robustness score and for the
root-cause ranking. A bundle whose recorded cleaning changed a column with decimal commas, thousands
separators, day-first dates or infinite values no longer restores: the same steps now give other
values, and the check of the cleaned file's hash refuses them.

Data and coding

- Fix a reversed sign in Run Inference. An outcome with two values other than 0 and 1 was recoded
  with the more common value as 0, so an outcome coded 1/2 with mostly 2 gave +0.20 where the
  robustness dashboard gave -0.20. Outcomes now keep their values everywhere, and the result says
  what a change of such an outcome means as a share.
- Fix columns shifted by a trailing comma. With one field more in the rows than in the header, every
  value was read under the name of the column before it. Empty surplus fields are ignored, a surplus
  value is refused with its line number, and spaces around column names are removed.
- Read numbers and dates in text columns one way everywhere (`reading.py`). "58,8" was read as a
  date, "1,5" became 15 in the cleaning step, dates such as 13.02.2024 and 03.02.2024 were read
  in two different orders within one column, and a number column with 25% "unknown" was coded
  alphabetically. Decimal commas, thousands separators and the order of day and month are now decided
  for the whole column; what was decided, what is ambiguous and what could not be read is reported
  with the result.
- Fix cleaning that answered with an error although it had been applied, so that trying again applied
  it twice. A missing value in the first rows was enough. The file, the plan and the answer now change
  together or not at all.
- Profile: infinite values no longer stop it and are reported. `amount_paid`, `bid` and `humid` are no
  longer taken for identifiers. Yes/no columns are filled with the most frequent answer, and no fill is
  suggested for dates; on text such as "Yes" or a date the suggested median did nothing.
- A cleaning step leaves a column alone that it does not fit. "Normalize datetime" emptied columns
  without dates, and the log transform emptied columns without numbers.

Graphs and queries

- Fix edges that disappeared when drawn during an automatic save: the answer about the saved graph was
  drawn over the canvas, and the next save made it permanent. Cleaning that drops a column no longer
  discards unsaved edges either.
- Fix a rejected save that deleted the edges of the stored graph.
- Refuse a query with the same variable as treatment and outcome, and every estimate on a graph with a
  cycle. Some endpoints answered 0.0, some failed with an internal error, some ignored the cycle.
- Identification now checks overlap. It only checked that the treatment varies, and gave "trust" and
  "overlap ok" to groups with nothing in common. Categories are compared with a propensity model; for a
  numeric treatment the check is how much it still varies once the adjustment variables are known. New
  fields `overlap_status` and `overlap_note`; `overlap_ok` is null where overlap was not assessed. A
  graph without a path from treatment to outcome is rejected with the reason.
- Results stay on screen but are marked as outdated once the data, graph, treatment or outcome they were
  calculated from has changed.
- The Copilot summary describes the remaining suggestions after one is accepted. It called all of them
  supported and recommended.

Time series

- Compare the strength of an edge with chance. The strongest of several lags is rarely small, so
  unrelated series were "supported" in up to 23% of cases. Edges and windows now report `chance_p`,
  corrected for the number of lags and for series that move slowly, and an edge above 0.05 is
  `within_chance`. In simulations unrelated series are supported in 2 to 7% of cases and unrelated trends in
  none; short series with a real effect are also more often left undecided.
- A lag is a distance in time, not a number of rows. A missing year used to turn the value of two years
  ago into last year's. The response states the step (`time_step`: "1 year", "1 business day"); where
  times are irregular a lag still counts rows, and says so.
- Categories with three or more levels are `not_assessed`: the strength depended on their names. Several
  rows per point in time without an entity column are refused, and rows without an entity are left out
  instead of forming one of their own.
- Restoring the graph after the preview of a window keeps the status shown on the edges.

Robustness and root cause

- The robustness score counted refuters that ran, not refuters that passed. Each refuter now has an
  expectation, a verdict and `passed`. The score is the mean of estimator agreement, refuters passed and
  the assumed confounder strengths at which the estimate keeps its sign, so it is lower than before. A new
  line states how many standard errors the estimate is from zero.
- The placebo treatment is the shuffled treatment. It was a standard normal variable, whose effect per unit
  cannot be compared with the estimate. The partial-R² check uses the strongest confounder, not the first
  in the alphabet.
- The dashboard's robustness value no longer drops to 0 for an almost exact fit, and neither the
  dashboard nor the comparison of competing graphs calls a gap of less than one standard error a
  disagreement.
- The root-cause ranking uses standard deviations. A weak cause in millimetres came before a strong one in
  metres. Categories no longer depend on their names, and the second list is called what it is: a
  comparison of the two halves of the file.

Packages

- Update the frontend packages with known vulnerabilities (15 reports, among them Vue, Vite,
  follow-redirects and ws). Four moderate ones remain in `js-beautify`, which only the tests use and for which
  there is no fixed release.

## Seven fixes: year columns, lags, missing values and estimates near zero — 2026-12-13

Not yet part of a tagged version. Results change for time-series edges, for columns with missing
categories and for checks of estimates near zero.

- Fix a conversion error that stopped every analysis of a file with one missing value in a text column.
  Missing categories and yes/no values are filled with the most frequent value; the median of category
  codes could fall between two categories.
- Time-series mode fills nothing in. A value filled with the median of all periods counted as observed.
  Each window reports its observed pairs (`pairs`).
- Fix numeric time columns. The year 2000 was shown as 1970-01-01T00:00:00.000002. Whole numbers from
  1800 to 2200 are calendar years, other numbers an ordered index (`time_kind`).
- Report the lag most windows chose instead of the average, which could name a lag no window had chosen.
  Lags chosen equally often are listed as a tie (`best_lag_tied`, `lag_counts`).
- An association that is clear in two windows but positive in one and negative in another is
  `direction_unstable`, not "supported".
- Fix the robustness value of a reviewed comparison for an almost exact fit: it reported 0% instead of
  100%. The check says when the regression fits the rows almost exactly.
- Checks of a reviewed comparison, and the comparison of two recorded runs, no longer flag differences
  smaller than one standard error. Near zero, 15% of the estimate is less than its own uncertainty.
  New fields: `standard_error` and `within_uncertainty`.

## Checks that refer to a reviewed comparison — 2026-12-11

Not yet part of a tagged version. Adds one endpoint and one kind of record; no existing result
changes.

- Reviewed comparison: "Run checks for this comparison" checks a recorded comparison on its own
  definition. The request names the run and nothing else, and the checks repeat that
  comparison's calculation on the same rows, treatment values, coding, target population and
  adjustment variables. Until now the only robustness checks were the dashboard under Run
  Inference, which codes variables its own way and could not refer to a reviewed comparison.
- Five checks: the other estimators that fit the comparison (flagged when the adjusted estimates
  lie more than 15% of the largest one apart), 100 runs with the treatment shuffled, 20 runs with
  an added noise variable, 20 runs on random 80% subsets, and the robustness value of Cinelli and
  Hazlett (2020) for the linear outcome regression. Each states what it found, what it flags and
  what it cannot show. On the Churn sample, month-to-month against two-year contracts, the
  estimators range from -25.9 to -37.6 percentage points, which is flagged; the other checks pass.
- `POST /api/analysis/checks/` with `run_id`. Refused with `stale_state` when the saved data, the
  graph or the application changed after the comparison was recorded, and with `not_reproduced`
  when the recorded estimate does not come out again. A descriptive difference has no checks.
- The checks are recorded as `p1_checks` under the comparison's analysis key. Exporting them
  includes the comparison, and the bundle still restores it.
- The engine has `point_estimate`, the calculation behind the number `analyze` reports. A test
  holds the two equal for every method and target population.
- Not included: benchmarks of the robustness value against observed variables, a placebo outcome,
  and the three repeated checks above 10,000 observations. The robustness dashboard is unchanged.

## Matching ties, label-independent edge checks and time-series evidence — 2026-12-11

Not yet part of a tagged version. Results change for propensity matching with tied scores, for
Copilot and agent checks that involve text categories, and for time-series edges.

- Fix propensity matching in Reviewed comparison. It picked one nearest neighbour, and among
  observations with the same propensity score the pick depended on the order of the rows. With no
  adjustment variable every score is equal: on the synthetic campaign the estimate was +53, +3 or
  -47 percentage points for three orderings of the same 1,500 rows. With one three-level variable it
  still ranged from -14 to +37. Tied observations now share the match equally, which makes the
  estimate independent of row order; untied data give the same estimate as before. Matching without
  an adjustment variable is refused. The result reports the number of distinct scores, the matches
  that were ties and the observations used as matches.
- Make the Graph Copilot's association checks independent of category names. Text categories were
  coded 0, 1, 2, … alphabetically and correlated as numbers, so renaming a category could change a
  score from 0.87 to 0.00 and the recommendation with it. The checks now use the Pearson
  correlation for numbers, the correlation ratio for categories against a number and Cramér's V for
  two sets of categories, with the same measures in the partial check and in the agent's LLM-free
  edge proposals. Identifier-like text is not assessed and no longer used as a control. Each check
  names its measure (`metric`) and the partial check its controls (`controls`).
- Time-series mode no longer counts a window without enough observations as an association of
  zero. Such windows are reported as not measurable and left out of strength and stability. An edge
  with fewer than two measurable windows is `insufficient_evidence`, with null strength or
  stability, instead of a stability of 1.0 next to "rejected". Edges report `valid_windows`. A
  measured association of exactly zero is kept as zero.
- Reviewed comparison form: a treatment interaction ticked under an outcome regression stayed
  active behind its disabled checkbox after switching to weighting or matching, and the request
  was rejected. Interactions are cleared on such a switch and never sent without a regression; a
  descriptive difference sends no adjustment; a method or target that no longer fits the variable
  types is reset.

## Path check, consistent results and Django 5.2 — 2026-12-11

Not yet part of a tagged version. Several outputs change; the numbers of the estimators do not.

- Fix the backdoor-path review. It treated every path between treatment and outcome as a backdoor
  path, including the direct causal edge, so it warned on practically every graph; and it counted a
  path as blocked whenever any node on it was adjusted for, although adjusting for a collider opens a
  path. Paths are now sorted into causal paths and non-causal paths, a collider blocks until it or a
  descendant is adjusted for, and the verdict comes from d-separation over the whole graph. Adjusting
  for a variable caused by the treatment is reported. Paths are written with their real arrows
  (`Contract <- tenure -> Churn`). "Minimal sets" now holds one smallest sufficient set. The panel's
  badge and reasons follow the corrected check. New response field: `causal_paths`.
- Say how a text treatment or outcome was turned into numbers (`variable_coding` on Run Inference
  and the robustness dashboard). A treatment with more than two categories is coded 0, 1, 2, … in
  alphabetical order and estimated per step, which assumes ordered, equally spaced categories; this
  now carries a warning and points to Reviewed comparison.
- Propensity estimators need a two-level treatment. For any other treatment the robustness dashboard
  lists them as not applicable, with the reason, without running them and reporting an error.
- Measure estimator agreement against the size of the effect. The fixed limit of 0.2 let estimates
  of 0.26 and 0.38 pass as agreeing; estimators more than 15% of the largest estimate apart are now
  reported as disagreeing. The composite robustness score uses the same relative spread, so it
  changes. Comparing two Reviewed comparison runs of the same question flags the same disagreement
  (`relative_difference`, `disagreement`).
- The agent calls competing graphs "stable" only when their estimates differ by at most 15% of the
  largest (was 35%). On the Churn sample, -0.155 against -0.231 is now "moderate".
- Report adjustment sets, instruments and front-door variables in sorted order, so the same graph
  gives the same output in every environment.
- Lay out sample graphs by causal order, placed so that no arrow runs behind a node. The Churn
  sample hid `gender -> Churn` behind the `Contract` node.
- Pin every package in `causalproject/constraints.txt`, used by the Docker image, CI and local
  installs. Before, only Django, pandas and DoWhy were pinned, and Docker and a local install ran
  different scipy, scikit-learn and statsmodels versions. Install with
  `pip install -r requirements.txt -c constraints.txt`. Python 3.11 or newer is required.
- Upgrade Django 5.1.4 to 5.2.20 (LTS) and Django REST framework 3.15.2 to 3.16.1. Django 5.1 has
  had no security fixes since December 2025. No migration is needed.
- Docker: `manage.py` commands run with `docker compose exec` failed because only the start-up
  script knew the generated secret key. The backend now reads the key file from the data folder
  when `DJANGO_SECRET_KEY` is unset, and `docker compose run --rm backend manage <command>` runs a
  one-off command. The README documents lock recovery with Docker.
- The browser tab is titled "aitiolin" instead of "Vite App".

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
