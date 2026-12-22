# E3 results (mean of 3 repeats; Δ = reduction vs C0, positive = faster)

| wl | cfg | DB s (mean) | ΔDB % [paired min, max] | attempt e2e med s | Δ % | task makespan med s | Δ % [paired min, max] | GB written | waits | mismatches | LIMIT diffs |
|---|---|---|---|---|---|---|---|---|---|---|---|
| DS4 | C0 | 1955 | +0.0 [+0.0, +0.0] | 18.4 | +0.0 | 28.8 | +0.0 [+0.0, +0.0] | 0.0 | 0.0 | 0 | 0 |
| DS4 | C1 | 1859 | +4.9 [+2.4, +6.8] | 18.0 | +1.8 | 28.1 | +2.3 [-0.8, +4.3] | 0.0 | 0.0 | 0 | 13 |
| DS4 | C4 | 1642 | +16.0 [+13.3, +18.7] | 17.2 | +6.3 | 29.6 | -3.0 [-4.8, -1.9] | 50.2 | 0.0 | 0 | 11 |
| DS4 | C6 | 1645 | +15.8 [+13.3, +17.9] | 17.5 | +4.5 | 27.8 | +3.5 [+1.2, +5.7] | 39.6 | 4.0 | 0 | 11 |

Excluded (incomplete) runs: none

## Hypotheses (pilot/agentdb_tpcds/PLAN.md)
- W-H1: {"value": 15.81879527569965, "mismatches": 0, "pass": false}
- W-H2: {"value": 10.899476920785867, "pass": true}
- W-H3: {"value": -0.19983985851785846, "pass": false}
- makespan_C6: 3.49270270042793
- untouched_ratio_C6: 1.0054982836911437
