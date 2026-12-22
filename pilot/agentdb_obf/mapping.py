#!/usr/bin/env python3
"""De-benchmarked TPC-H (pilot/agentdb_obf/PLAN.md): neutral names for the TPC-H tables and columns, exposed as views
in schema `shop` over the unchanged TPC-H tables, readable only by role `analyst`.

  python3 pilot/agentdb_obf/mapping.py views        -> SQL that creates schema, views and role
  python3 pilot/agentdb_obf/mapping.py check <uri>  -> every view returns exactly its base table's rows
"""
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "shop"
ROLE = "analyst"
TABLES = {  # TPC-H table -> (new name, {column: new column})
    "region": ("area", {"r_regionkey": "area_id", "r_name": "area_name", "r_comment": "note"}),
    "nation": ("country", {"n_nationkey": "country_id", "n_name": "country_name", "n_regionkey": "area_id",
                           "n_comment": "note"}),
    "part": ("product", {"p_partkey": "product_id", "p_name": "product_name", "p_mfgr": "maker", "p_brand": "label",
                         "p_type": "category", "p_size": "size_code", "p_container": "package",
                         "p_retailprice": "list_price", "p_comment": "note"}),
    "supplier": ("vendor", {"s_suppkey": "vendor_id", "s_name": "vendor_name", "s_address": "street",
                            "s_nationkey": "country_id", "s_phone": "telephone", "s_acctbal": "balance",
                            "s_comment": "note"}),
    "partsupp": ("offer", {"ps_partkey": "product_id", "ps_suppkey": "vendor_id", "ps_availqty": "stock_qty",
                           "ps_supplycost": "unit_cost", "ps_comment": "note"}),
    "customer": ("client", {"c_custkey": "client_id", "c_name": "client_name", "c_address": "street",
                            "c_nationkey": "country_id", "c_phone": "telephone", "c_acctbal": "balance",
                            "c_mktsegment": "segment", "c_comment": "note"}),
    "orders": ("purchase", {"o_orderkey": "purchase_id", "o_custkey": "client_id", "o_orderstatus": "state",
                            "o_totalprice": "total_amount", "o_orderdate": "placed_on", "o_orderpriority": "urgency",
                            "o_clerk": "handled_by", "o_shippriority": "dispatch_rank", "o_comment": "note"}),
    "lineitem": ("purchase_line", {"l_orderkey": "purchase_id", "l_partkey": "product_id", "l_suppkey": "vendor_id",
                                   "l_linenumber": "line_no", "l_quantity": "qty", "l_extendedprice": "gross_amount",
                                   "l_discount": "discount_rate", "l_tax": "tax_rate", "l_returnflag": "return_code",
                                   "l_linestatus": "line_state", "l_shipdate": "shipped_on",
                                   "l_commitdate": "promised_on", "l_receiptdate": "received_on",
                                   "l_shipinstruct": "handling", "l_shipmode": "transport", "l_comment": "note"}),
}
RENAME = {t: n for t, (n, _) in TABLES.items()} | {c: nc for _, (_, cols) in TABLES.items() for c, nc in cols.items()}


def views_sql():
    out = [f"CREATE SCHEMA IF NOT EXISTS {SCHEMA};",
           f"DO $$BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{ROLE}') THEN CREATE ROLE {ROLE} LOGIN; "
           f"END IF; END$$;"]
    for t, (n, cols) in TABLES.items():
        sel = ", ".join(f"{c} AS {nc}" for c, nc in cols.items())
        out.append(f"CREATE OR REPLACE VIEW {SCHEMA}.{n} AS SELECT {sel} FROM public.{t};")
    out += [f"GRANT USAGE ON SCHEMA {SCHEMA} TO {ROLE};",
            f"GRANT SELECT ON ALL TABLES IN SCHEMA {SCHEMA} TO {ROLE};",
            f"ALTER ROLE {ROLE} SET search_path = {SCHEMA};",
            f"ALTER ROLE {ROLE} SET default_transaction_read_only = on;"]
    return "\n".join(out)


def obfuscate_sql(sql):
    """Rename TPC-H identifiers in a query to the shop names (identifier tokens only, outside string literals)."""
    parts = re.split(r"('(?:[^']|'')*')", sql)
    for i in range(0, len(parts), 2):
        parts[i] = re.sub(r"[A-Za-z_][A-Za-z0-9_]*", lambda m: RENAME.get(m.group(0).lower(), m.group(0)), parts[i])
    return "".join(parts)


def check(uri):
    """Every view returns exactly the rows of its base table (count and an order-independent row-hash sum)."""
    import psycopg2
    conn = psycopg2.connect(uri)
    conn.autocommit = True
    cur = conn.cursor()
    bad = 0
    for t, (n, cols) in TABLES.items():
        q = "SELECT count(*), sum(hashtext(x::text)::numeric) FROM (SELECT {} FROM {}) x"
        cur.execute(q.format(", ".join(cols), f"public.{t}"))
        a = cur.fetchone()
        cur.execute(q.format(", ".join(cols.values()), f"{SCHEMA}.{n}"))
        b = cur.fetchone()
        bad += a != b
        print(f"{t} -> {n}: rows {a[0]} {'same' if a == b else 'DIFFERENT'}")
    print("all same" if not bad else f"{bad} DIFFERENT")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    if sys.argv[1] == "views":
        print(views_sql())
    elif sys.argv[1] == "check":
        check(sys.argv[2])
