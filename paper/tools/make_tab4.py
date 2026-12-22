# generate paper/sections/tab_tpch.tex (Table 4, E10 ablation) with one column group per workload
#   python3 paper/tools/make_tab4.py [--groups N4,DS4b,DS4bR2] [--no-ete] [--sep 2.2pt] [--gap 8pt] [--size scriptsize] [--out F]
# the paper's Table 4: --groups N4,N16,DS4b,DS4bR2,DS4bPro --no-ete --sep 1.8pt --gap 7pt --size scriptsize
import argparse
P = {"N4": ("rEtenNfour", "TPC-H N4"), "N16": ("rEtenNsixteen", "TPC-H N16"), "DS4b": ("rEtenDSfourb", "TPC-DS DS4b"),
     "DS4bR2": ("rEtenDSfourbRtwo", "TPC-DS DS4bR2"), "DS4bPro": ("rEtenDSfourbPro", "TPC-DS DS4bPro")}
ap = argparse.ArgumentParser()
ap.add_argument("--groups", default="N4,DS4b,DS4bR2")
ap.add_argument("--no-ete", action="store_true")
ap.add_argument("--sep", default="2.2pt")
ap.add_argument("--gap", default="8pt")
ap.add_argument("--size", default="footnotesize")
ap.add_argument("--c3", default="C3 +col.\\ subset")
ap.add_argument("--out", default="paper/sections/tab_tpch.tex")
a = ap.parse_args()
G = [P[w] for w in a.groups.split(",")]
R = [("C1 stmt", "Cone", None), ("C2 exact cols", "Ctwo", "Cone"), (a.c3, "Cthree", "Ctwo"),
     ("C4 +coverage", "Cfour", "Cthree"), ("C5 +admission", "Cfive", "Cfour"), ("C6 \\sys", "Csix", "Cfive")]
k = 5 if a.no_ete else 6  # columns per group
n = len(G)
cols = f" @{{\\hspace{{{a.gap}}}}} ".join(["r" * k] * n)
metrics = ("Mk: makespan reduction" if a.no_ete else
           "Ete, Mk: reduction of the mean attempt end-to-end time and question makespan")
out = [r"""\begin{table*}[t]
  \centering\SIZE
  \caption{Ablation (\S\ref{sec:eval:ablation}; second server): reduction vs.\ C0 (\%, mean of three runs). Step:
  change from the row above in points of C0 database time, with the paired minimum and maximum (C2 differs from C1 in
  granularity and coverage; each later row adds one element). METRICS; GB: data written per run.}
  \label{tab:tpch}
  \setlength{\tabcolsep}{SEP}
  \begin{tabular}{l COLS}
    \toprule""".replace("SEP", a.sep).replace("COLS", cols).replace("METRICS", metrics).replace("SIZE", a.size)]
out.append("    & " + " & ".join(r"\multicolumn{%d}{c}{%s}" % (k, t) for _, t in G) + r" \\")
out.append("    " + "".join(r"\cmidrule(lr){%d-%d}" % (2 + k * i, 1 + k * (i + 1)) for i in range(n)))
head = r"DB & \multicolumn{2}{c}{Step} & " + ("" if a.no_ete else "Ete & ") + "Mk & GB"
out.append("    Config & " + " & ".join([head] * n) + r" \\")
out.append(r"    \midrule")
for lab, c, p in R:
    cells = []
    for m, _ in G:
        if p is None:
            step = "-- & "
        else:
            g = f"\\{m}Gain{c}{p}"
            step = f"{g} & [{g}Min, {g}Max]"
        ete = "" if a.no_ete else f" & \\{m}{c}EteMean"
        cells.append(f"\\{m}{c}Db & {step}{ete} & \\{m}{c}MkMean & \\{m}{c}Gb")
    out.append(f"    {lab} & " + "\n      & ".join(cells) + r" \\")
out.append(r"""    \bottomrule
  \end{tabular}
\end{table*}""")
open(a.out, "w").write("\n".join(out) + "\n")
