"""Temporary: show how the 6-K scan classifies a company's recent 6-Ks."""
import sys, json, re
sys.path.insert(0, "pipeline")
import sources, earnings
T = sys.argv[1]
cik, _ = sources.cik_for(T)
rec = sources.submissions(cik)["filings"]["recent"]
sizes = rec.get("size", [])
rows = []
for i, f in enumerate(rec["form"]):
    if f != "6-K":
        continue
    if rec["filingDate"][i] < "2026-07-15":
        break
    accn = rec["accessionNumber"][i]
    base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn.replace('-', '')}"
    sz = sizes[i] if i < len(sizes) else None
    if sz and sz < 60000:
        rows.append(f"{rec['filingDate'][i]} {sz} small")
        continue
    docs = earnings._exhibits(base, accn)
    blob = " ".join(f"{d['desc']}|{d['type']}|{d['url'].rsplit('/', 1)[-1]}" for d in docs)[:160]
    nr = earnings.NOT_RESULTS_6K.search(blob)
    r = earnings.RESULTS_6K.search(blob)
    rows.append(f"{rec['filingDate'][i]} {sz} R={r.group(0) if r else '-'} NOT={nr.group(0) if nr else '-'} [{blob}] desc={rec.get('primaryDocDescription', [''] * (i + 1))[i]}")
print(f"::notice title={T} 6-K scan::" + " || ".join(rows)[:60000])
