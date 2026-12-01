"""Temporary: list the tags a foreign filer uses for capex, operating profit and debt (run in Actions)."""
import sys, json, re
sys.path.insert(0, "pipeline")
import sources, universe
T = sys.argv[1]
me = next(c for c in universe.load()["companies"] if c["ticker"] == T)
facts = sources.company_facts(me["cik"])
pat = re.compile(r"Purchase|PaymentsToAcquire|Capital|Operating(Profit|Income)|ProfitLossFromOperating|Borrowing|Debt|Bond|Notes|Lease|OperatingActivities|Interest", re.I)
out = {}
for ns, tags in facts["facts"].items():
    for name, node in tags.items():
        if not pat.search(name):
            continue
        for unit, rows in node.get("units", {}).items():
            ann = [r for r in rows if str(r.get("form", "")).startswith(("20-F", "40-F", "10-K"))]
            if not ann:
                continue
            last = max(r["end"] for r in ann)
            if last < "2024-01-01":
                continue
            v = [r["val"] for r in ann if r["end"] == last][-1]
            out[f"{ns[:4]}:{name}"] = f"{unit} {last} {v:.4g}"
print("::notice title=" + T + " tags::" + json.dumps(out)[:60000])
