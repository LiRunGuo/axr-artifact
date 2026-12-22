#!/usr/bin/env python3
"""Write pilot/agentdb_obf/tasks_obf.json: the 22 TPC-H questions rewritten for the de-benchmarked schema
(pilot/agentdb_obf/PLAN.md). Each question is fully specified from the reference query (every filter, output column
and ordering is stated), uses only the `shop` names, and carries no TPC-H query name, clause number or parameter
template. Question ids equal the TPC-H query numbers, so the gold results (runs/agentdb_tpch/gold_sf10.json) apply.
"""
import json
from pathlib import Path

Q = {
    1: "For purchase lines shipped on or before 1998-09-02, report for each combination of return_code and line_state: "
       "the total qty, the total gross_amount, the total of gross_amount * (1 - discount_rate), the total of "
       "gross_amount * (1 - discount_rate) * (1 + tax_rate), the average qty, the average gross_amount, the average "
       "discount_rate, and the number of lines. Order by return_code, then line_state.",
    2: "Among products with size_code 15 whose category ends with 'BRASS', find, for each product, the vendors located "
       "in the area 'EUROPE' whose offer for that product has the lowest unit_cost among all offers for that product "
       "from vendors in 'EUROPE'. List the vendor's balance, the vendor_name, the vendor's country_name, the "
       "product_id, the product's maker, and the vendor's street, telephone and note. Sort by balance descending, "
       "then country_name, vendor_name and product_id, and return the first 100 rows.",
    3: "Consider clients in segment 'BUILDING' and their purchases placed before 1995-03-15. Using only the lines of "
       "these purchases that were shipped after 1995-03-15, report for each purchase its purchase_id, the sum of "
       "gross_amount * (1 - discount_rate) over those lines, its placed_on date and its dispatch_rank. Return the 10 "
       "purchases with the largest sum (ties: earlier placed_on first).",
    4: "Count the purchases placed from 1993-07-01 (inclusive) to 1993-10-01 (exclusive) that have at least one line "
       "whose received_on is later than its promised_on. Report the count for each urgency value, ordered by urgency.",
    5: "For purchases placed in 1994 (placed_on from 1994-01-01 inclusive to 1995-01-01 exclusive), consider the "
       "purchase lines whose vendor is located in the same country as the client who placed the purchase, where that "
       "country belongs to the area 'ASIA'. For each such country report its country_name and the sum of "
       "gross_amount * (1 - discount_rate) over these lines, ordered by the sum descending.",
    6: "Return the sum of gross_amount * discount_rate over purchase lines shipped in 1994 (shipped_on from 1994-01-01 "
       "inclusive to 1995-01-01 exclusive) with discount_rate between 0.05 and 0.07 (inclusive) and qty below 24.",
    7: "Consider purchase lines shipped between 1995-01-01 and 1996-12-31 (inclusive) where the vendor is located in "
       "FRANCE and the client who placed the purchase in GERMANY, or the vendor in GERMANY and the client in FRANCE. "
       "For each combination of vendor country, client country and year of shipped_on, report the vendor's "
       "country_name, the client's country_name, the year, and the sum of gross_amount * (1 - discount_rate). Order "
       "by vendor country, client country and year.",
    8: "Consider purchase lines of products whose category is exactly 'ECONOMY ANODIZED STEEL', in purchases placed "
       "between 1995-01-01 and 1996-12-31 (inclusive) by clients located in the area 'AMERICA'. For each year of "
       "placed_on, report the year and the fraction (between 0 and 1) of the total gross_amount * (1 - discount_rate) "
       "of these lines that comes from vendors located in BRAZIL. Order by year.",
    9: "For purchase lines of products whose product_name contains 'green', define the margin of a line as "
       "gross_amount * (1 - discount_rate) - unit_cost * qty, where unit_cost is taken from the offer of that product "
       "by the line's vendor. For each vendor country and each year of the purchase's placed_on, report the "
       "country_name, the year and the total margin. Order by country_name ascending, then year descending.",
    10: "For purchases placed from 1993-10-01 (inclusive) to 1994-01-01 (exclusive), consider their lines with "
        "return_code 'R'. For each client, compute the sum of gross_amount * (1 - discount_rate) over these lines. "
        "Return the 20 clients with the largest sum, with columns client_id, client_name, the sum, balance, the "
        "client's country_name, street, telephone and note, ordered by the sum descending.",
    11: "For offers from vendors located in GERMANY, the stock value of an offer is unit_cost * stock_qty. For each "
        "product_id, sum the stock value over these offers, and return the products whose sum exceeds 0.0001 times "
        "the total stock value of all offers from vendors in GERMANY, with product_id and the sum, ordered by the sum "
        "descending.",
    12: "Consider purchase lines with transport 'MAIL' or 'SHIP', received in 1994 (received_on from 1994-01-01 "
        "inclusive to 1995-01-01 exclusive), with shipped_on before promised_on and promised_on before received_on. "
        "For each transport, count the lines whose purchase has urgency '1-URGENT' or '2-HIGH', and separately the "
        "lines whose purchase has any other urgency. Columns: transport, the first count, the second count; order by "
        "transport.",
    13: "For every client, count their purchases whose note does not match the pattern '%special%requests%' (a client "
        "without such purchases has count 0). Then report, for each count value, how many clients have that count. "
        "Columns: the count value, the number of clients; order by the number of clients descending, then the count "
        "value descending.",
    14: "For purchase lines shipped in September 1995 (shipped_on from 1995-09-01 inclusive to 1995-10-01 exclusive), "
        "return the percentage (0 to 100) of the total gross_amount * (1 - discount_rate) that comes from products "
        "whose category starts with 'PROMO'.",
    15: "For each vendor, sum gross_amount * (1 - discount_rate) over the purchase lines it supplied that were shipped "
        "from 1996-01-01 (inclusive) to 1996-04-01 (exclusive). Return the vendor or vendors with the largest sum: "
        "vendor_id, vendor_name, street, telephone and the sum, ordered by vendor_id.",
    16: "Consider offers for products whose label is not 'Brand#45', whose category does not start with "
        "'MEDIUM POLISHED', and whose size_code is one of 49, 14, 23, 45, 19, 3, 36, 9, excluding offers from vendors "
        "whose note matches '%Customer%Complaints%'. For each combination of label, category and size_code, count the "
        "distinct vendors with such offers. Columns: label, category, size_code, the count; order by the count "
        "descending, then label, category and size_code.",
    17: "For products with label 'Brand#23' and package 'MED BOX', consider the purchase lines of these products whose "
        "qty is less than 20% of the average qty over all purchase lines of the same product. Return the total "
        "gross_amount of these lines divided by 7.0.",
    18: "Find the purchases whose lines have a total qty above 300. For each, report the client_name, client_id, "
        "purchase_id, placed_on, total_amount, and the total qty of its lines. Order by total_amount descending, then "
        "placed_on, and return the first 100 rows.",
    19: "Return the sum of gross_amount * (1 - discount_rate) over purchase lines with transport 'AIR' or 'AIR REG' and "
        "handling 'DELIVER IN PERSON' that satisfy one of three conditions on the product and the qty (all bounds "
        "inclusive): (a) label 'Brand#12', package one of 'SM CASE', 'SM BOX', 'SM PACK', 'SM PKG', qty between 1 and "
        "11, size_code between 1 and 5; (b) label 'Brand#23', package one of 'MED BAG', 'MED BOX', 'MED PKG', "
        "'MED PACK', qty between 10 and 20, size_code between 1 and 10; (c) label 'Brand#34', package one of "
        "'LG CASE', 'LG BOX', 'LG PACK', 'LG PKG', qty between 20 and 30, size_code between 1 and 15.",
    20: "Find the vendors located in CANADA that have an offer for a product whose product_name starts with 'forest', "
        "where the offer's stock_qty exceeds half of the total qty of that product shipped by that vendor in 1994 "
        "(shipped_on from 1994-01-01 inclusive to 1995-01-01 exclusive); offers with no such shipments do not qualify. "
        "Return vendor_name and street, ordered by vendor_name.",
    21: "For vendors located in SAUDI ARABIA, count the purchase lines they supplied that were received after their "
        "promised date, in purchases with state 'F' that also contain lines from at least one other vendor, where no "
        "line of another vendor in that purchase was received after its promised date. Report vendor_name and the "
        "count, ordered by the count descending, then vendor_name, and return the first 100 rows.",
    22: "Consider clients whose telephone starts with one of the two-character codes '13', '31', '23', '29', '30', "
        "'18', '17', whose balance is greater than the average balance of the clients with those codes that have a "
        "balance above 0.00, and who have never placed a purchase. For each code, report the code, the number of such "
        "clients and the sum of their balances, ordered by code.",
}


def main():
    tasks = [{"question_id": q, "db_id": "shop", "question": text, "evidence": "", "difficulty": "shop", "params": []}
             for q, text in sorted(Q.items())]
    out = Path(__file__).resolve().parent / "tasks_obf.json"
    out.write_text(json.dumps(tasks, indent=1) + "\n")
    print(f"wrote {out} ({len(tasks)} tasks)")


if __name__ == "__main__":
    main()
