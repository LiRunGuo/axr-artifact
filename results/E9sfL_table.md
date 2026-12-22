# E9sfL results (mean of 3 repeats; Δ = reduction vs C0, positive = faster)

| wl | cfg | DB s (mean) | ΔDB % [paired min, max] | attempt e2e med s | Δ % | task makespan med s | Δ % [paired min, max] | GB written | waits | mismatches | LIMIT diffs |
|---|---|---|---|---|---|---|---|---|---|---|---|
| N4 | C0 | 27647 | +0.0 [+0.0, +0.0] | 248.2 | +0.0 | 445.7 | +0.0 [+0.0, +0.0] | 0.0 | 0.0 | 0 | 0 |
| N4 | C1i | 21670 | +21.6 [+18.9, +23.5] | 168.6 | +32.1 | 273.6 | +38.6 [+37.8, +39.6] | 0.0 | 51.0 | 0 | 60 |
| N4 | C6 | 21043 | +23.9 [+21.2, +25.6] | 139.5 | +43.8 | 238.2 | +46.6 [+44.9, +48.7] | 29.1 | 61.0 | 0 | 60 |

Excluded (incomplete) runs: none

## Hypotheses (src/axr/bench/PLAN_E9.md)
- A1: {"N4": {"delta": 2.266022354075904, "paired": [6.746629365156096, 2.3227576358778235, -2.21939812602183], "holds": false}}
- A3: {"mismatches_all_configs": 0, "pass": true}
- A4: {"N4": {"C0": {"db_s": 0.0, "e2e_mean_s": 0.0, "e2e_med_s": 0.0, "makespan_med_s": 0.0}, "C1i": {"db_s": 21.621500069697895, "e2e_mean_s": 21.295501859673806, "e2e_med_s": 32.054004153166815, "makespan_med_s": 38.616832267601694}, "C6": {"db_s": 23.8875224237738, "e2e_mean_s": 23.527772099825384, "e2e_med_s": 43.771846710594446, "makespan_med_s": 46.567055344802725}}}
- C1i_minus_C1: {}
- C6_minus_C5: {}
- load_flagged_ge_40: []
