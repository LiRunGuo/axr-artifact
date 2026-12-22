#!/usr/bin/env python3
"""Build the 22 TPC-H agent tasks from the TPC-H v3.0.1 specification text (pdftotext -layout output).

Each task = the query's Business Question (2.4.i.1) + its Substitution Parameters definitions (2.4.i.3) + the
validation values (2.4.i.4), all taken verbatim from the specification; gold SQL = DuckDB tpch_queries() (same
validation values), executed on PostgreSQL by build_db.py.
Output: data/datasets/tpch/tasks.json (not tracked; the spec text is TPC's).
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
D = ROOT / "data/datasets/tpch"
FOOTER = re.compile(r"TPC Benchmark|Standard Specification Revision|^\s*Page \d+\s*$")


def section(lines, start_pat, end_pat):
    s = next(i for i, l in enumerate(lines) if re.match(start_pat, l.strip(), re.I))
    e = next(i for i in range(s + 1, len(lines)) if re.match(end_pat, lines[i].strip(), re.I))
    return [l for l in lines[s + 1:e] if l.strip() and not FOOTER.search(l)]


def main():
    lines = open(D / "spec.txt", encoding="utf-8", errors="replace").read().splitlines()
    tasks = []
    for i in range(1, 23):
        bq = " ".join(" ".join(l.split()) for l in section(lines, rf"2\.4\.{i}\.1\s+Business Question",
                                                            rf"2\.4\.{i}\.2\s+Functional Query Definition"))
        sp = " ".join(" ".join(l.split()) for l in section(lines, rf"2\.4\.{i}\.3\s+Substitution Parameters",
                                                            rf"2\.4\.{i}\.4\s+Query Validation"))
        val = section(lines, rf"2\.4\.{i}\.4\s+Query Validation", rf"2\.4\.{i}\.5\s+Sample Output")
        params = []
        for l in val:
            m = re.match(r"^\s*\d+\.\s+([A-Z][A-Z0-9_]*)\s*=\s*(.+?)\s*[.;]?\s*$", l)
            if m:
                params.append(f"{m.group(1)} = {m.group(2)}")
        assert params, f"no validation parameters parsed for Q{i}"
        question = (f"{bq}\n\nSubstitution parameters (from the TPC-H specification): {sp}\n\n"
                    f"Use these parameter values: {'; '.join(params)}.")
        tasks.append({"question_id": i, "db_id": "tpch", "question": question, "evidence": "", "difficulty": "tpch",
                      "params": params})
    json.dump(tasks, open(D / "tasks.json", "w"), indent=1)
    for t in tasks:
        print(f"Q{t['question_id']}: {len(t['question'])} chars; params: {t['params']}")


if __name__ == "__main__":
    main()
