"""Temporary: print what the pipeline reads for a foreign filer (run in Actions)."""
import sys, json
sys.path.insert(0, "pipeline")
import sources, fundamentals, listing, universe
T = sys.argv[1]
me = next(c for c in universe.load()["companies"] if c["ticker"] == T)
facts = sources.company_facts(me["cik"])
mkt = sources.price_history(T); qs = sources.quote_summary(T)
fin = fundamentals.build(facts)
raw = {k: fin["items"][k] for k in ("revenue", "operating_income", "d_and_a", "capex", "cfo", "net_income", "eps_diluted",
                                    "shares_diluted", "long_term_debt", "short_term_debt", "cash", "equity")}
ifrs = facts["facts"].get("ifrs-full", {})
rev_ends = {c: sorted({r["end"] for u in ifrs.get(c, {}).get("units", {}).values() for r in u
                       if r.get("form", "").startswith(("20-F", "40-F")) and "start" in r})[-3:]
            for c in ("Revenue", "RevenueFromContractsWithCustomers")}
out = {"labels": fin["labels"], "cur": fin["currency"], "concepts": {k: fin["concepts"].get(k) for k in raw},
       "raw": raw, "dei": fundamentals.shares_outstanding(facts), "price": mkt["price"],
       "yahoo_cap": qs.get("market_cap"), "nasdaq_cap": listing._nasdaq_cap(T), "rev_ends": rev_ends}
print("::notice title=" + T + " diag::" + json.dumps(out, default=str))
