# AXR: Reusing Intermediate Results for LLM Agents in PostgreSQL (artifact)

Source code, recorded workloads, raw results and analysis scripts for the paper "AXR: Reusing Intermediate Results for
LLM Agents in PostgreSQL" by Runguo Li (University of Illinois Urbana-Champaign).

Every experimental number in the paper is a LaTeX macro that a script generates from a file in this artifact.

**Where to get it.** The git repository holds the code, the question sets, the result summaries and the generated
numbers. The complete archive, which adds the recordings (`runs/agentdb*`) and the raw output of every replay
(`runs/axr_bench`, `runs/axr_tests`), is attached to the repository's release as `axr-artifact.tar.gz`.
`MANIFEST.tsv` in the archive lists every file with its size and SHA-256.

## Layout

| Path | Contents |
|---|---|
| `src/axr/` | AXR, a PostgreSQL 16 extension (C; the `Makefile` uses PGXS). `bench/`: replay, experiment drivers and analysis. `test/`: differential replay, write, two-phase commit and concurrency tests, random-query test (`randq.py`). |
| `pilot/agentdb/`, `src/cachesched/llm_client.py` | The recording agent: prompt, tool loop, LLM client. |
| `pilot/agentdb_tpch/`, `pilot/agentdb_tpcds/`, `pilot/agentdb_obf/` | Database builds, question generation, the renamed TPC-H schema (Shop) and the recording scripts. |
| `pilot/recall/`, `pilot/go_nogo/` | Benchmark-recall check (§3.2); DuckDB re-execution and sampling analyses (§3.3, §3.4). |
| `scripts/yokota/` | Batch jobs of the cluster experiments, including the pgpool-II configuration. |
| `data/datasets/` | Question sets. The renamed TPC-H questions are in `pilot/agentdb_obf/tasks_obf.json`. |
| `results/` | Summaries that the analysis scripts produce from `runs/`. |
| `paper/` | Generated numbers and figure data, and the scripts that generate them. |
| `runs/agentdb_*/` (archive) | The twelve recordings: every statement with its timing, the LLM latency of every step, final queries and grading. |
| `runs/axr_bench/` (archive) | One directory per replay run (per-statement time, result digest, AXR counters), and `<prefix>_runs.jsonl` with the load average before each run. |
| `runs/axr_tests/` (archive) | Sequential correctness replays, event logs, random-query tests. |

## Names

The files use the names of the development phase.

| Paper | Files | | Paper | Files |
|---|---|---|---|---|
| TPCH-4 / TPCH-16 | `N4` / `N16` | | PG | `C0` |
| Shop, -r2, -pro | `H4o`, `H4oR2`, `H4oPro` | | Stmt | `C1` |
| DS-A | `DS4` | | Stmt+Sh | `C1i` |
| DS-B, -r2, -pro | `DS4b`, `DS4bR2`, `DS4bPro` | | Exact, +Subset, +Params, +Admit | `C2`, `C3`, `C4`, `C5` |
| DS-C, -r2, -pro | `DS4c`, `DS4cR2`, `DS4cPro` | | AXR | `C6` |

`C7` is the size-capped, frequency-aware policy of §7.

## Where the paper's results come from

| Paper | Files | Script |
|---|---|---|
| Table 1 | `results/E9_extras.json` | `src/axr/bench/e9_extras.py` |
| §3.2 | `results/recall_*.json` | `pilot/recall/recall_check.py` |
| §3.3, §3.4 | `runs/go_nogo/`, `results/go_nogo_g1.json`, `results/go_nogo_g2.json`, `runs/agentdb_tpch/c3_summary.json` | `pilot/go_nogo/`, `pilot/agentdb_tpch/analyze_c3.py` |
| Figure 2 | `paper/figures/sources.dat` | `paper/tools/make_figdata.py` |
| Table 2, Figure 3, §6.2 | `results/E9_summary.json` (N4, N16), `E9L_summary.json` (DS4, DS4b, H4o), `E9r_summary.json` (DS4bR2, DS4bPro), `E9rL_summary.json` (H4oR2, H4oPro), `E12_summary.json` (DS4c family) | `src/axr/bench/analyze_E1.py --prefix <P>` |
| Table 2, column Txt | `results/E9_text_repeats.json` | `src/axr/bench/text_repeats.py` |
| §6.2, reuse statistic | `results/E14G_summary.json`, `results/E14A_H4o_pairdiff.json` | `src/axr/bench/predict_g.py`, `e14_pairdiff.py` |
| §6.3 | `results/E9_per_question.json`, `results/E9_by_outcome.json` | `per_question.py`, `by_outcome.py` (both post hoc) |
| Figure 4, §6.4 | `results/E14_summary.json`: A (all attempts), B (one attempt), C (K attempts), D (W connections) | `src/axr/bench/e14_summary.py`, `paper/tools/make_evalfigs.py` |
| §6.4, in-flight sharing | `results/E9diag_attribution*.json` | `src/axr/bench/attribution.py` |
| Table 3, §6.5 | `results/E10_summary.json`, `results/E10_N4_C3_diag.json` | `analyze_E1.py --prefix E10`, `e10_c3_diag.py` (post hoc) |
| §6.6 | `results/E14_summary.json`: F | `scripts/yokota/run_E14F_job.sh`, `pgpool_ctl.sh` |
| §6.7 | `results/E14_summary.json`: Hu (unrelated table), Hb (table the workload reads) | `scripts/yokota/run_E14H_job.sh`, `run_E14Hu_job.sh`, `src/axr/bench/writer.py` |
| §6.8 | `results/E9sfL_summary.json`, `E9sfL_waits.json` (scale factor 100), `E9pw_summary.json` (parallel workers), `E14_summary.json`: E (budget), `E9*_tails.json`, `E12_tails.json`, `E11_summary.json` | `analyze_E1.py`, `sf100_waits.py`, `tails.py`, `read_bench.py`, `e11_summary.py` |
| §6.9 | `results/correctness_totals.json`, `results/*_limit_check.json`, `results/E12_limit_ties.json`, `runs/axr_tests/` | `count_checked.py`, `limit_check.py`, `e12_limit_ties.py`, `src/axr/test/randq.py`, `correctness.py` |
| §7 | `results/columnar_admission.json`, `results/E4_summary.json` | `columnar_admission.py`, `analyze_E1.py --prefix E4` |

In the complete archive, these commands regenerate the numbers and the figure data:

```
python3 paper/tools/make_numbers.py         # paper/numbers.tex
python3 paper/tools/make_numbers.py --e14   # paper/numbers_e14.tex
python3 paper/tools/make_evalfigs.py        # paper/figures/layers.dat, shape_*.dat
```

## Run prefixes

- `E9*`, `E12`: main experiments on the Xeon servers. Workloads whose runs had started under high load were run again
  in full; both sets are included, and the paper reports the repeated runs (`E9L`, `E9rL`, `E9sfL`).
- `E10`: ablation on one Xeon server. `E11`: overhead of comparing stored descriptions.
- `E14*`: cluster experiments. `E14Ha` is superseded by `E14Hu`: its writer issued a DDL statement in every period, which
  clears the whole cache by design, so it did not measure writes to an unrelated table.
- `E13`: an earlier closed-loop replay, which the paper no longer uses. `E1`-`E7`: earlier experiments on a shared
  server. They count towards the checked executions of §6.9; the policy comparison of §7 is `E4`.

`src/axr/` is the current code. It differs from the build of the cluster experiments only in the handling of two-phase
commit (§4.6), which acts on `COMMIT PREPARED`; no workload issues that statement.

## Running it

- PostgreSQL 16.6: `scripts/build_pg.sh <prefix> [release|assert]`, then
  `make -C src/axr PG_CONFIG=<prefix>/bin/pg_config install`, `shared_preload_libraries = 'axr'`, `CREATE EXTENSION axr`.
- Databases: `pilot/platform2/build_dbs.py` generates TPC-H and TPC-DS data with DuckDB 1.5.5 and loads it with the
  settings of §6.1.
- Python 3.10+ with `psycopg2`, `sqlglot` and `duckdb`. Recording new workloads needs an LLM API key; replaying and
  analyzing do not.
- One replay: `src/axr/bench/replay.py --db_uri <uri> --run runs/agentdb_tpch/SF10_N4 --mode subplan --digest`. The
  drivers `run_E1.py --plan <plan>` and `run_E*.sh` run whole experiments.
- Tests (assertion-enabled build, scale factor 1): `src/axr/test/`; `scripts/yokota/test_2pc_job.sh` shows how to run
  all of them.

Absolute paths and host names of the machines we used are replaced by `<repo>`, `<home>`, `<data>`, `<tmp>` and
`N-server`; nothing else in the raw files was changed.

## License

The code, recordings and results in this artifact are released under the MIT license (`LICENSE`). The license does not
cover TPC material. The TPC-H questions in `data/datasets/tpch/tasks.json`, which the recordings repeat, are taken from
the TPC Benchmark H Standard Specification, Revision 3.0.1, (c) 1993-2022 Transaction Processing Performance Council, and
the TPC-DS questions and the reference queries derive from the TPC specifications; they remain subject to the TPC's
terms, stated in the legal notice of each specification. TPC Benchmark, TPC-H and TPC-DS are trademarks of the
Transaction Processing Performance Council.
