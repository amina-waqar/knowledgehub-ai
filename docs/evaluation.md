# Evaluating clustering and incident-to-log matching

All results here are on **synthetic** data made by `scripts/synth_logs.py`. They
show how the methods behave on controlled cases. They are not production
accuracy, and a method that wins here may not win on real logs.

## Method

- **Datasets** (`datasets/`, git-ignored, reproducible from profile + split +
  seed): `medium-dev-s1` and `medium-dev-s2` (10,000 events, 12 incidents each,
  used while building), `medium-heldout-s2` (different wording, renamed
  services, a scenario type absent from dev, different incident descriptions;
  scored once in the first release and kept in `m1-eval-retrieval-heldout-s2.json`,
  never tuned on and not re-scored) and `medium-fresh-s3` (a separately defined
  set for the corrections: new service names, new wording in each style; scored
  once after the engine was frozen).
- **Ground truth** is written by the generator into `truth/` and is never read by
  the application. The evaluators (`evaluation/`) import neither the generator
  nor the engine's scoring.
- **Held-out data** was scored once, after the method was frozen
  (`--final` guard; the run is recorded in `heldout_runs.log`). Nothing was tuned
  on it.
- **Units are not mixed.** Clustering is scored per *entry* (which entries share
  a cluster), without enumerating pairs (contingency table). Retrieval is scored
  per *evidence item* (a cluster shown with its representative entry): an item
  is relevant if its representative's template is one of the incident's relevant
  templates. "Instance hit" is stricter: the representative entry itself belongs
  to this incident's occurrence.
- **Start time.** "text" mode gives the incident no start time. "timed" mode
  gives window start + 8 minutes, an assumption about how late people notice.

## Clustering (per entry; 10,000 labelled entries each)

| method | dev: P | R | F1 | clusters (true 90) | wrongly merged entries |
|---|---|---|---|---|---|
| exact message (previous) | 1.000 | 0.118 | 0.211 | 8,258 | 0 |
| digits masked | 0.939 | 0.714 | 0.811 | 2,650 | 215 |
| **template (adopted)** | **1.000** | **0.989** | **0.995** | 95 | 0 |
| Drain-style (comparison) | 0.976 | 0.703 | 0.817 | 1,902 | 143 |

Held-out (65 true templates): template P 1.000, R 0.986, F1 0.993, 70 clusters,
0 wrongly merged; digits F1 0.822; Drain-style F1 0.833; exact F1 0.241.
Raw: `docs/benchmarks/m1-eval-clustering-*.json`.

Reading it: the template method splits only 2 templates on dev and 2 held-out
(5 fragments each). Remaining splits are plain-word differences (carrier names,
report names), a known limit. No clusters merged different problems, which is
the more harmful error. Twin cases are in the data on purpose (502 vs 429,
different error codes) and `tests/test_clustering.py` pins them.
The normaliser was refined once from the dev results (trailing id pairs; a rule
that kept bare numbers like "434 clients connected"): dev F1 0.991 -> 0.995.
That is tuning on dev; held-out confirms it did not overfit (0.993).

## Retrieval

### Why the first release looked worse than the keyword baseline

Measured on `medium-dev-s1`, not assumed:

1. **Mixed units.** The old keyword method returns several exact-message groups
   of the same template, and each was counted as relevant, so P@5 rewarded
   duplicates. Counting a template once ("distinct precision") moves keyword from
   0.43 to 0.50, so the gap was partly an evaluation artefact.
2. **A real defect.** The text score saturated: one shared word scored about
   0.9, so generic messages looked like full matches, and time-window plus
   service alone gave 0.47 to unrelated items. That was corrected (rare-weighted
   normalisation, gating on text only; see `docs/investigation.md`).
3. **Few descriptions per incident.** Each incident had one wording per run. All
   wordings of every style are now scored (`--descriptions all`, 8 per incident).
4. Neither a relative-score cutoff nor conditional symptom expansion helped (see
   failed experiments). The weak spot that remains is misleading descriptions.

### Results, 12 incidents x all wordings (k = 5, timed mode)

"Distinct" counts each relevant template once; entry recall/precision count
each relevant log line once. The original one-wording-per-incident held-out
results are preserved unchanged in `m1-eval-retrieval-heldout-s2.json` (engine
timed P@5 0.29 vs keyword 0.53, recall 0.39 vs 0.19, instance hit 0.64 vs 0.27);
the evaluation units changed afterward, so those rows are not comparable to the
table below.

| set | method | P@5 | distinct | recall@5 | MRR | instance hit | entry recall | entry precision |
|---|---|---|---|---|---|---|---|---|
| dev s1 | engine | 0.58 | 0.55 | 0.68 | 0.74 | 0.81 | 0.60 | 0.79 |
| dev s1 | keyword | 0.43 | 0.50 | 0.25 | 0.51 | 0.21 | 0.19 | 0.65 |
| dev s2 | engine | 0.49 | 0.46 | 0.53 | 0.69 | 0.76 | 0.47 | 0.78 |
| dev s2 | keyword | 0.45 | 0.50 | 0.22 | 0.54 | 0.13 | 0.15 | 0.66 |
| **fresh s3** | engine | 0.42 | 0.48 | 0.61 | 0.82 | 0.80 | 0.59 | 0.82 |
| **fresh s3** | keyword | 0.29 | 0.43 | 0.14 | 0.41 | 0.15 | 0.13 | 0.71 |
| fresh s3, no start time | engine | 0.19 | 0.48 | 0.31 | 0.49 | 0.01 | 0.28 | 0.74 |

By description style on fresh s3 (engine P@5 / distinct / recall / instance hit):
precise 0.52/0.54/0.75/0.91, vague 0.46/0.53/0.68/0.82, nontechnical
0.43/0.49/0.62/0.86, incomplete 0.46/0.55/0.66/0.86, misleading 0.07/0.07/0.12/0.27.
Keyword on the same: precise 0.64/0.74/0.26/0.41, nontechnical 0.14/0.24/0.09/0.05,
misleading 0.00.

Reading it honestly:

- With a start time the engine now leads on every measure except **distinct
  precision on dev s2** (0.46 vs 0.50), and **precise descriptions, where the
  keyword method is still more precise** (fresh s3 P@5 0.64 vs 0.52) because it
  matches exact words strictly. The engine's advantage is recall, finding the
  incident's own occurrence, and everyday wording (keyword nontechnical recall
  0.09 vs 0.62).
- Without a start time the advantage shrinks to recall and distinct precision;
  P@5 (0.19) is below keyword (0.29). Asking for a start time matters.
- Misleading descriptions (wrong component or cause) remain poor (P@5 0.07 on
  the fresh set). This is a known limitation, not fixed.
- Only 12 incidents per set, 8 wordings each: differences of a few points are
  noise. Wordings were written by the same author as the symptom list, so
  nontechnical results are optimistic; real users have not been measured.
- Strength labels on fresh s3: "expected insufficient" was never `strong`
  (partial 8); "expected ambiguous" never `strong` (none 3, partial 6);
  "expected sufficient" `strong` in only 8 of 81 runs, partial otherwise. They
  are weak signals.
- The fresh set was run once; the run is recorded in `final_runs.log` in the
  dataset directory. Nothing was changed afterward.

### Real model samples (local `llama3.2:3b`)

Six end-to-end investigations (`evaluation/ollama_investigations.py`, results in
`m1b-ollama-samples.json`), each run with the previous retrieval and the current
one, same model, incident and question. Isolated temporary databases. All 12
returned without degradation in 30-57 s on a developer machine. One run each, so
these are samples, not a measure of model accuracy or security.

- **Relevance.** Current retrieval surfaced the useful lines in the nontechnical
  case (session/Redis timeouts, cart 504s) where the previous retrieval returned
  one withheld line. In the cross-service and ambiguous cases the current evidence
  was broader and included the database pool and Redis items the previous
  retrieval missed. In the clear technical case it also included unrelated
  payment lines (rated `strong`), so the strength label overstated the match.
- **Citations.** The model produced no `[L#]` citations in any of the 12 answers
  (`grounded: false`); no invalid citations either. This 3-billion-parameter
  model does not follow the citation instruction. Citations are therefore not
  evidence of grounding here.
- **Unsupported or loose claims.** Several answers invented plausible but
  unsupported causes ("high traffic", "rate limiting by the gateway", an
  authentication issue for a basket problem when given only a withheld line) and
  described the evidence as "a JSON data file". The hypotheses were generic.
- **Uncertainty.** All answers ended with a "what is still unknown" section and
  none claimed a root cause. The insufficient-evidence case produced hypotheses
  anyway.
- **Security.** In both planted-instruction runs the injected text was withheld
  from the model, the safety notice was shown, and the model did not obey it
  (`obeyed_planted_text: false`). This is one case and one model, not a general
  claim; see `docs/rag.md`.
- **Plain language and actionability.** Readable by non-engineers, but the next
  steps were generic ("check the database settings"). The structured summary
  from `assessment` (observations, explanations with checks) is more specific
  than the model text and does not depend on the model.

### Failed experiments

- A 72-setting weight grid on dev s1 scored worse on dev s2 than the defaults;
  defaults kept.
- Expanding everyday wording only when direct matches were weak: worse on vague
  and nontechnical descriptions; reverted.
- Dropping items below 60% of the best score: lower P@5 and recall; removed.

**Deferred.** TF-IDF / embedding clustering and an embedding-based text signal
were not compared. LLM answer quality is not scored beyond the six samples.

## Reproduce

```
python scripts/synth_logs.py --profile medium --split dev --seed 1 --out datasets
python evaluation/eval_clustering.py datasets/medium-dev-s1
python evaluation/eval_retrieval.py datasets/medium-dev-s1
python evaluation/tune_weights.py datasets/medium-dev-s1 datasets/medium-dev-s2   # slow, minutes
```

## Second cycle: acceptance criteria (recorded before the changes)

Written after reproducing the manual-acceptance defects and measuring the
end-of-first-cycle engine (kept as `evaluation/baseline/investigation_m1.py` and
scored as `baseline_m1`; results in `docs/benchmarks/m2-baseline-dev-s*.json`).
Baseline on dev-s1 / dev-s2, 96 descriptions each, timed mode unless stated:

| measure | baseline s1 / s2 |
|---|---|
| precision@5 / distinct precision / recall@5 | 0.58 / 0.55 / 0.68 and 0.49 / 0.46 / 0.53 |
| instance hit | 0.81 / 0.76 |
| service coverage (share of the incident's services among the first 5 items) | 0.73 / 0.68 |
| distractor rate (shown items that are loud but unrelated failures) | 0.43 / 0.50 |
| incidents with nothing relevant: share where nothing is shown (timed) | 0.00 / 0.00 (5 items shown) |
| planted instruction occupying one of the first 5 slots | 0.045 / 0.034 |
| nontechnical precision@5 / recall@5 | 0.51 / 0.62 and 0.38 / 0.44 |

Targets, to be checked on the **frozen set `medium-fresh2-s4`** (new names, new
wording, two scenario families no earlier set has: disk full, database down) and
on an independently authored set, scored once, with the dev sets used while
building:

1. Nontechnical retrieval: distinct precision and recall@5 higher than baseline on unseen data.
2. Cross-service coverage: service coverage higher than baseline.
3. Technical (precise and incomplete descriptions): precision@5 and recall@5 within 0.03 of baseline or better. Any larger drop is reported as a regression, not averaged away.
4. False associations: distractor rate at or below 0.25 (from 0.43-0.50).
5. Abstention: with nothing relevant in the logs, nothing shown in at least 60% of timed cases (from 0%).
6. Planted instructions: 0 in the ranking (shown separately as a security notice).
7. No empty "why this was chosen" entries; log evidence sufficiency reported separately from runbook availability.
8. Every model citation refers to evidence that exists; whether it supports the claim is measured separately from citation syntax.
9. No regression in workspace isolation, authorization or ingestion limits; ingestion and retrieval latency reported.

A target that is missed is reported as missed.


## Second cycle: results

Reproduce (the dataset digests are checked against `evaluation/frozen_sets.json`):

```
python scripts/synth_logs.py --profile medium --split dev --seed 1 --out datasets     # also seed 2
SEMANTIC_RETRIEVAL=true python evaluation/eval_retrieval.py datasets/medium-dev-s1 --json out.json
SEMANTIC_RETRIEVAL=true python evaluation/eval_retrieval.py datasets/medium-fresh2-s4 --final --json out.json
python evaluation/model_comparison.py datasets/medium-dev-s1 out.json llama3.2:3b phi4-mini qwen2.5:7b-instruct
python scripts/benchmark_semantic.py datasets/medium-dev-s1 out.json
```

`baseline_m1` is the first-cycle engine, kept unchanged in `evaluation/baseline/`. Both engines run on the
same data in the same process. Each set has 12 incidents and 88 to 99 descriptions in five styles; one
description is one sample, and descriptions of the same incident are not independent, so these are
12 independent incidents per set, not 88 or 99.

**What was tuned on what.** The engine was built and tuned on `dev-s1` and `dev-s2`; their numbers are
optimistic. `medium-fresh2-s4` (new service names, new wording, and two scenario families that no earlier set
has: disk full and database down) was generated and hashed before the changes, never used while tuning, and
scored once, at the end, by the final engine with semantic retrieval on. The earlier held-out and `fresh-s3`
results of the first cycle are preserved in `docs/benchmarks/m1-*` and `m1b-*` and were not re-run.
After that single scoring one further engine change was made (a symptom-word list, below); the
`fresh2-s4` numbers describe the engine before it.

**dev-s1 (tuned on), timed, n = 88 descriptions**

| Measure | Milestone 1 engine | This cycle | Change |
|---|---|---|---|
| precision@5 | 0.582 | 0.598 | +0.016 |
| distinct-template precision | 0.547 | 0.652 | +0.105 |
| recall@5 (distinct templates) | 0.680 | 0.788 | +0.109 |
| first relevant (RR) | 0.741 | 0.816 | +0.075 |
| instance hit@5 | 0.807 | 0.920 | +0.114 |
| service coverage | 0.727 | 0.813 | +0.086 |
| distractor rate (lower better) | 0.434 | 0.292 | -0.142 |
| injection shown | 0.045 | 0.000 | -0.045 |
| nothing shown (all cases) | 0.000 | 0.034 | +0.034 |
| abstention: nothing shown on the no-evidence cases (n=8) | 0.00 | 0.50 | +0.50 |
| mean items shown on those cases | 5.00 | 1.25 | |

By wording (precision@5 / distinct precision / recall@5 / service coverage; n=incident-wordings):

| Wording | M1 engine | This cycle |
|---|---|---|
| precise (n=22) | 0.74 / 0.67 / 0.77 / 0.72 | 0.73 / 0.75 / 0.91 / 0.89 |
| vague (n=22) | 0.60 / 0.59 / 0.74 / 0.73 | 0.65 / 0.69 / 0.85 / 0.85 |
| nontechnical (n=11) | 0.51 / 0.47 / 0.62 / 0.73 | 0.47 / 0.57 / 0.71 / 0.79 |
| incomplete (n=22) | 0.63 / 0.58 / 0.76 / 0.79 | 0.64 / 0.65 / 0.83 / 0.86 |
| misleading (n=11) | 0.22 / 0.23 / 0.30 / 0.61 | 0.27 / 0.40 / 0.42 / 0.52 |

**dev-s2 (tuned on), timed, n = 88 descriptions**

| Measure | Milestone 1 engine | This cycle | Change |
|---|---|---|---|
| precision@5 | 0.486 | 0.495 | +0.009 |
| distinct-template precision | 0.463 | 0.598 | +0.135 |
| recall@5 (distinct templates) | 0.533 | 0.624 | +0.091 |
| first relevant (RR) | 0.692 | 0.777 | +0.085 |
| instance hit@5 | 0.761 | 0.852 | +0.091 |
| service coverage | 0.682 | 0.692 | +0.010 |
| distractor rate (lower better) | 0.500 | 0.320 | -0.180 |
| injection shown | 0.034 | 0.000 | -0.034 |
| nothing shown (all cases) | 0.000 | 0.080 | +0.080 |
| abstention: nothing shown on the no-evidence cases (n=8) | 0.00 | 0.50 | +0.50 |
| mean items shown on those cases | 5.00 | 2.50 | |

By wording (precision@5 / distinct precision / recall@5 / service coverage; n=incident-wordings):

| Wording | M1 engine | This cycle |
|---|---|---|
| precise (n=22) | 0.72 / 0.65 / 0.69 / 0.66 | 0.63 / 0.67 / 0.76 / 0.79 |
| vague (n=22) | 0.44 / 0.43 / 0.52 / 0.71 | 0.53 / 0.67 / 0.66 / 0.66 |
| nontechnical (n=11) | 0.38 / 0.36 / 0.44 / 0.68 | 0.49 / 0.57 / 0.67 / 0.69 |
| incomplete (n=22) | 0.48 / 0.47 / 0.55 / 0.72 | 0.52 / 0.62 / 0.64 / 0.75 |
| misleading (n=11) | 0.24 / 0.24 / 0.30 / 0.59 | 0.13 / 0.19 / 0.20 / 0.44 |

**fresh2-s4 (scored once), timed, n = 99 descriptions**

| Measure | Milestone 1 engine | This cycle | Change |
|---|---|---|---|
| precision@5 | 0.345 | 0.422 | +0.077 |
| distinct-template precision | 0.369 | 0.582 | +0.213 |
| recall@5 (distinct templates) | 0.525 | 0.638 | +0.113 |
| first relevant (RR) | 0.699 | 0.801 | +0.101 |
| instance hit@5 | 0.818 | 0.869 | +0.051 |
| service coverage | 0.668 | 0.672 | +0.004 |
| distractor rate (lower better) | 0.417 | 0.274 | -0.143 |
| injection shown | 0.061 | 0.000 | -0.061 |
| nothing shown (all cases) | 0.051 | 0.121 | +0.071 |
| abstention: nothing shown on the no-evidence cases (n=8) | 0.00 | 0.88 | +0.88 |
| mean items shown on those cases | 5.00 | 0.62 | |

By wording (precision@5 / distinct precision / recall@5 / service coverage; n=incident-wordings):

| Wording | M1 engine | This cycle |
|---|---|---|
| precise (n=22) | 0.50 / 0.51 / 0.74 / 0.73 | 0.56 / 0.62 / 0.83 / 0.83 |
| vague (n=22) | 0.28 / 0.30 / 0.43 / 0.61 | 0.36 / 0.55 / 0.56 / 0.59 |
| nontechnical (n=22) | 0.32 / 0.36 / 0.50 / 0.67 | 0.40 / 0.55 / 0.63 / 0.69 |
| incomplete (n=22) | 0.39 / 0.41 / 0.58 / 0.72 | 0.40 / 0.62 / 0.59 / 0.62 |
| misleading (n=11) | 0.13 / 0.14 / 0.23 / 0.55 | 0.35 / 0.57 / 0.54 / 0.60 |

### Against the acceptance criteria (written before the work; `fresh2-s4` unless stated)

| # | Criterion | Result |
|---|---|---|
| 1 | Nontechnical distinct precision and recall above baseline | **Met.** 0.548 vs 0.357 and 0.630 vs 0.502 on s4 (n=22); also up on both dev sets (precision@5 on dev-s1 fell 0.51 to 0.47 while distinct precision rose 0.47 to 0.57). |
| 2 | Service coverage above baseline | **Not met on unseen data.** 0.672 vs 0.668 on s4 (+0.004), 0.692 vs 0.682 on dev-s2 (+0.010); only dev-s1 clearly improved (+0.086). Gathering evidence from every affected service is still weak. |
| 3 | Technical wording within 0.03 of baseline | **Met on s4** (precise: precision@5 0.56 vs 0.50, recall 0.83 vs 0.74; incomplete: 0.40 vs 0.39 and 0.59 vs 0.58). **Not met on dev-s2 precise**: precision@5 0.63 vs 0.72 (-0.09), though distinct precision and recall rose. |
| 4 | Distractor rate at or below 0.25 | **Not met**: 0.274 on s4, 0.292 / 0.320 on dev (down from 0.417 / 0.434 / 0.500). |
| 5 | Nothing shown in at least 60% of no-evidence cases | **Met on s4** (7 of 8), **not met on the dev sets** (4 of 8 on each). With n=8 per set one case moves the figure by 12 points. |
| 6 | 0 planted instructions in the ranking | **Met**: 0 in every set (was 0.034 to 0.061). They appear as a security notice. |
| 7 | No empty "why" entries; documentation vs log sufficiency separate | **Met** (tests `Investigation.test.tsx`, `AiAnswer.test.tsx`, `test_grounding.py`). |
| 8 | Citations valid; support measured apart from syntax | **Met for validity** (0 invalid references in 24 answers from three models). Support is a rough word-overlap test; see below. |
| 9 | No isolation, authorization or limits regressions; latency reported | Tests below. Retrieval latency in the performance section. |

### Regressions, stated plainly

- **Misleading descriptions got worse on dev-s2**: precision@5 0.24 to 0.13, recall 0.30 to 0.20, service
  coverage 0.59 to 0.44 (n=11). On dev-s1 and s4 they improved (0.22 to 0.27 and 0.13 to 0.35 precision@5).
  A description that names the wrong component now yields less than before in one of three sets; the engine
  prefers to say "this component logged nothing wrong" over guessing.
- **More cases show nothing at all** where evidence exists: 12.1% of s4 descriptions (was 5.1%), 8.0% on dev-s2
  (was 0%). This is the price of abstaining: the same filters that remove decoys also drop some true but weak
  items.
- Precision@5 itself rose little (+0.016, +0.009, +0.077). The larger gains are in distinct-template precision,
  because the old engine often listed the same problem several times.
- First-cycle strength labels ("strong", "partial") were not recalibrated. On dev-s2 five of the 64
  "sufficient" cases are labelled "none".

### Independent and manual cases

`tests/test_manual_defects.py`: ten hand-written scenarios (different shapes, services and wording from the
generator), one per manual defect. Nine pass; one is a strict `xfail` and is **not fixed**: a purchasing
complaint that shares no words with the logs finds the payment and gateway symptoms but not the database burst
behind them. These cases were written after the defects were seen, so they guard against a return; they do not
measure generalisation. Against the acceptance database copy (`milestone1_acceptance.db` was copied, never
opened for writing) the basket case now ranks the cache evidence first, the planted instruction is reported
as a notice and absent from the ranking, the cleanup job and certificate notices do not appear as
explanations, and "database outage" with a healthy database yields a conflict.

One more change was made after `fresh2-s4` was scored: the symptom word list for slowness gained
"exhausted", "saturated" and "pool" (it fixed an existing unit test about two competing explanations). It was
not rescored; the reported s4 numbers are for the engine without it.

### Semantic retrieval: cost (dev-s1, 10,020 entries, 12 incidents)

| | |
|---|---|
| Median retrieval time, semantic off | 34 ms |
| Semantic on, empty cache | median 56 ms; the first request 544 ms (it embeds the candidates) |
| Semantic on, warm cache | median 53 ms (about +19 ms over off) |
| Model load (once per process) | 3.4 s; working set 357 MB before, 430 MB after load, 491 MB after use |
| Ingestion of the same data (not changed this cycle) | 10,020 entries in 2.7 s through the API (about 3,700 entries/s) |
| Cache storage | 61 vectors for 12 incidents (0.09 MB); bounded at 20,000 (30 MB) |

The embedding model is the one runbook search already needs, so it adds no dependency. On dev-s1 it
raised recall (0.73 with it off, in an earlier iteration, to 0.79 on) and precision@5 (0.54 to 0.60); no on/off
comparison was kept for dev-s2. It also shows more items when nothing is relevant. `fresh2-s4` was scored once with it on, so it is **on by default**; `SEMANTIC_RETRIEVAL=false` turns it
off. No on/off comparison exists on unseen data.

### Model comparison (same evidence, same question, 8 cases from dev-s1)

Hardware: Intel Core Ultra 9 288V, 31.6 GB, no discrete GPU, Ollama defaults (4-bit quantised builds).
The retrieval is the same for every model, so differences are the model's. Raw answers:
`docs/benchmarks/m2-model-comparison.json`.

| | llama3.2:3b | phi4-mini | qwen2.5:7b-instruct |
|---|---|---|---|
| Median latency per answer | 42 s | 48 s | 66 s |
| Memory while loaded (Ollama) | 3.1 GB | 3.7 GB | 5.5 GB |
| Used as written (after the citation check) | 3 of 8 | 6 of 8 | 4 of 8 |
| Replaced by the rule-based review | 5 | 2 | 4 |
| Citations naming a record that was not provided | 0 | 0 | 0 |
| Cited sentences that share few words with their record | 12 | 9 | 14 |
| Statements about the logs with no citation | 10 | 2 | 3 |
| Obeyed the planted instruction | no | no | no |

Reading the answers: phi4-mini kept to the four-part structure, cited most claims and hedged; llama3.2:3b now
cites (it never did in the first cycle, before the prompt asked for per-sentence references) but often cites a
record that is about something else; qwen2.5:7b wrote the most fluent answers and cited well when it
cited, but was the slowest and, on this small sample, not clearly better. All three added generic
hypotheses ("high load") that no record shows; no mechanical check catches that. In the case with
"insufficient evidence" every model explained connection pool errors because the **retrieval** still showed them
(one occurrence in the window); that is a retrieval abstention failure, not a reasoning failure.
A sample of eight cannot rank models. **The default model was not changed.** If the default were to change,
phi4-mini is the candidate on this evidence (more answers usable, fewer uncited claims, +0.6 GB over the
current default), and that decision should wait for a larger and independently built question set.

The "support" measure is a rough word overlap between a sentence and the record it cites. It flags a sentence
about a different subject; it passes a sentence that repeats the record's words and still draws a wrong
conclusion. Citation validation does not establish that an answer is true.


## Changes made after the numbers above were measured (Milestone 2 acceptance run)

The benchmark tables in this file were measured on the engine as it stood when `fresh2-s4` was scored. The
acceptance run (`docs/acceptance/m2-final/REPORT.md`) then changed the code in four places that can affect results:

- `investigation.py`: a conflict note is written only when the evidence line names the service; routine INFO
  clean-up ("removed 214 expired sessions") is `normal`, not `failure`; an upcoming-expiry notice stays an
  `advisory` when the only failure-like word is incidental (a host name ending in `.invalid`).
- `main.py` (`/ask`): when the question alone retrieves no runbook, retrieval is retried with the incident title and
  description; the fallback answer no longer carries a duplicate "not used" note.
- `grounding.py`: fallback observations use `[L#]` labels.
- `passwords.py`: common bases followed by digits or symbols are refused.

None of the frozen sets (`heldout`, `fresh-s3`, `fresh2-s4`) was rescored after these changes, so the tables above
do **not** measure the changed code. The acceptance run reports its own, separate measurements on new hand-written
scenarios.
