"""Verified data sources.

Fundamentals come only from SEC EDGAR (the XBRL data the company itself files
with its 10-K). Prices come from Yahoo Finance, with Stooq as a fallback.

Set FIXTURES_DIR to a folder of saved JSON responses to run fully offline
(used by the test suite).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import time
from pathlib import Path

import requests

SEC_UA = os.environ.get("SEC_USER_AGENT") or "ModelPulse equity research admin@example.com"
FIXTURES = os.environ.get("FIXTURES_DIR")

_session = requests.Session()


def _fixture(name: str):
    path = Path(FIXTURES) / name
    if not path.exists():
        raise FileNotFoundError(f"missing fixture {path}")
    text = path.read_text()
    return json.loads(text) if name.endswith(".json") else text


def _get(url: str, *, headers: dict | None = None, as_json: bool = True, tries: int = 4):
    last = None
    for attempt in range(tries):
        try:
            r = _session.get(url, headers=headers or {}, timeout=30)
            if r.status_code == 429 or r.status_code >= 500:
                raise requests.HTTPError(f"{r.status_code} for {url}")
            r.raise_for_status()
            return r.json() if as_json else r.text
        except Exception as exc:  # noqa: BLE001 - retry anything transient
            last = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"failed to fetch {url}: {last}")


def _sec(url: str):
    time.sleep(0.15)  # SEC fair-access policy: max 10 requests/second
    return _get(url, headers={"User-Agent": SEC_UA, "Accept-Encoding": "gzip, deflate"})


# ---------------------------------------------------------------- SEC EDGAR
def cik_for(ticker: str) -> tuple[int, str]:
    data = _fixture("company_tickers.json") if FIXTURES else _sec(
        "https://www.sec.gov/files/company_tickers.json")
    t = ticker.upper().replace(".", "-")
    for row in data.values():
        if row["ticker"].upper() == t:
            return int(row["cik_str"]), row["title"]
    raise KeyError(f"{ticker} not found in SEC ticker list")


def company_facts(cik: int) -> dict:
    if FIXTURES:
        return _fixture(f"companyfacts_{cik}.json")
    return _sec(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json")


def submissions(cik: int) -> dict:
    if FIXTURES:
        return _fixture(f"submissions_{cik}.json")
    return _sec(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")


def annual_filings(subs: dict, cik: int, limit: int = 6) -> list[dict]:
    """Latest 10-K (or 20-F/40-F) filings with direct links to the documents."""
    recent = subs.get("filings", {}).get("recent", {})
    out = []
    for i, form in enumerate(recent.get("form", [])):
        if form not in ("10-K", "10-K/A", "20-F", "40-F"):
            continue
        accn = recent["accessionNumber"][i]
        doc = recent["primaryDocument"][i]
        base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn.replace('-', '')}"
        out.append({
            "form": form,
            "filed": recent["filingDate"][i],
            "period": recent.get("reportDate", [""] * (i + 1))[i],
            "url": f"{base}/{doc}",
            "index": f"{base}/",
        })
        if len(out) >= limit:
            break
    return out


def recent_filings(subs: dict, cik: int, forms=("10-K", "10-K/A", "10-Q", "10-Q/A", "20-F", "40-F"), limit=8):
    recent = subs.get("filings", {}).get("recent", {})
    out = []
    for i, form in enumerate(recent.get("form", [])):
        if form in forms:
            accn = recent["accessionNumber"][i]
            base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn.replace('-', '')}"
            out.append({"form": form, "filed": recent["filingDate"][i], "accession": accn,
                        "period": recent.get("reportDate", [""] * (i + 1))[i],
                        "url": f"{base}/{recent['primaryDocument'][i]}"})
            if len(out) >= limit:
                break
    return out


# ------------------------------------------------------------------ prices
def price_history(ticker: str) -> dict:
    """1y of daily closes plus the latest price. Yahoo first, Stooq fallback."""
    sym = ticker.upper().replace(".", "-")
    try:
        if FIXTURES:
            data = _fixture(f"chart_{_fname(sym)}.json")
        else:
            data = _get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(sym)}?range=1y&interval=1d",
                headers={"User-Agent": "Mozilla/5.0 (ModelPulse)"})
        res = data["chart"]["result"][0]
        closes = res["indicators"]["quote"][0]["close"]
        series = [
            [dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d"), round(c, 4)]
            for ts, c in zip(res["timestamp"], closes) if c is not None
        ]
        meta = res["meta"]
        price = meta.get("regularMarketPrice") or series[-1][1]
        when = dt.datetime.fromtimestamp(meta.get("regularMarketTime", res["timestamp"][-1]), dt.timezone.utc)
        return {"price": float(price), "as_of": when.strftime("%Y-%m-%d"),
                "currency": meta.get("currency", "USD"), "history": series, "source": "Yahoo Finance"}
    except Exception as exc:  # noqa: BLE001
        if FIXTURES:
            raise
        print(f"  ! Yahoo failed for {sym} ({exc}); trying Stooq")
    text = _get(f"https://stooq.com/q/l/?s={sym.lower()}.us&f=sd2t2ohlcv&h&e=csv", as_json=False)
    row = text.strip().splitlines()[1].split(",")
    return {"price": float(row[6]), "as_of": row[1], "currency": "USD",
            "history": [], "source": "Stooq"}


# --------------------------------------------------- Yahoo quote summary
_crumb = None


def _fname(sym: str) -> str:
    return sym.replace("^", "_")


def _yahoo_crumb():
    global _crumb
    if _crumb is None:
        h = {"User-Agent": "Mozilla/5.0 (ModelPulse)"}
        try:
            _session.get("https://fc.yahoo.com", headers=h, timeout=20)
        except Exception:  # noqa: BLE001 - it 404s but still sets the cookie
            pass
        _crumb = _get("https://query2.finance.yahoo.com/v1/test/getcrumb", headers=h, as_json=False, tries=2)
    return _crumb


_QS_CACHE: dict[str, dict] = {}


def quote_summary(ticker: str) -> dict:
    """Street consensus targets, beta, sector. Returns {} if Yahoo refuses. Cached per run."""
    key = ticker.upper().replace(".", "-")
    if key not in _QS_CACHE:
        _QS_CACHE[key] = _quote_summary(key)
    return dict(_QS_CACHE[key])


def _quote_summary(ticker: str) -> dict:
    sym = ticker.upper().replace(".", "-")
    try:
        if FIXTURES:
            data = _fixture(f"quoteSummary_{_fname(sym)}.json")
        else:
            data = _get(
                f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{sym}"
                f"?modules=financialData,defaultKeyStatistics,summaryProfile,price,earningsTrend&crumb={_yahoo_crumb()}",
                headers={"User-Agent": "Mozilla/5.0 (ModelPulse)"}, tries=2)
        res = data["quoteSummary"]["result"][0]
    except Exception as exc:  # noqa: BLE001
        if not FIXTURES:
            print(f"  ! consensus unavailable for {sym}: {exc}")
        return {}
    fd, ks, sp = res.get("financialData", {}), res.get("defaultKeyStatistics", {}), res.get("summaryProfile", {})
    pr = res.get("price", {})
    trend = (res.get("earningsTrend") or {}).get("trend") or []
    raw = lambda d, k: (d.get(k) or {}).get("raw") if isinstance(d.get(k), dict) else d.get(k)  # noqa: E731
    return {
        "target_mean": raw(fd, "targetMeanPrice"), "target_median": raw(fd, "targetMedianPrice"),
        "target_high": raw(fd, "targetHighPrice"), "target_low": raw(fd, "targetLowPrice"),
        "analysts": raw(fd, "numberOfAnalystOpinions"), "recommendation": fd.get("recommendationKey"),
        "beta": raw(ks, "beta"), "sector": sp.get("sector"), "industry": sp.get("industry"),
        "revenue": (raw(fd, "totalRevenue") / 1e6) if raw(fd, "totalRevenue") else None,
        "website": sp.get("website"), "source": "Yahoo Finance",
        "market_cap": (raw(pr, "marketCap") / 1e6) if raw(pr, "marketCap") else None,
        "quote_currency": pr.get("currency"), "country": sp.get("country"),
        "forward_eps": raw(ks, "forwardEps"), "forward_pe": raw(ks, "forwardPE"),
        # analysts' consensus revenue growth for the current and next fiscal year, with each year's end date
        "revenue_growth_est": [{"period": t.get("period"), "end": t.get("endDate"),
                                "growth": raw(t.get("revenueEstimate") or {}, "growth"),
                                "analysts": raw(t.get("revenueEstimate") or {}, "numberOfAnalysts")}
                               for t in trend if t.get("period") in ("0y", "+1y")],
    }


def similar_symbols(ticker: str) -> list[str]:
    """Yahoo Finance's 'similar companies' list for a ticker ([] if unavailable)."""
    if FIXTURES:
        return []
    sym = ticker.upper().replace(".", "-")
    try:
        data = _get(f"https://query2.finance.yahoo.com/v6/finance/recommendationsbysymbol/{sym}",
                    headers={"User-Agent": "Mozilla/5.0 (ModelPulse)"}, tries=2)
        res = (data.get("finance", {}).get("result") or [{}])[0]
        return [r["symbol"] for r in res.get("recommendedSymbols", []) if r.get("symbol")]
    except Exception as exc:  # noqa: BLE001
        print(f"  ! similar companies unavailable for {sym}: {exc}")
        return []


NEWS_GENERIC = {"the", "first", "american", "united", "general", "international", "national", "global", "royal", "bank", "new",
                "great", "china", "taiwan", "us", "north", "south", "west", "east", "southern", "northern", "western", "eastern"}
NEWS_ALIASES = {"GOOGL": ["Google", "Alphabet"], "GOOG": ["Google", "Alphabet"], "TSM": ["TSMC"], "META": ["Facebook", "Instagram"],
                "BRK-B": ["Berkshire"], "BRK-A": ["Berkshire"], "RY": ["RBC"], "TD": ["TD Bank"], "HSBC": ["HSBC"]}


def news_terms(ticker: str, name: str | None) -> list[str]:
    """Words a relevant headline must contain: the company's short name, its ticker and known aliases."""
    import re as _re
    words = [w for w in _re.sub(r"[/,.]|\b(inc|corp|corporation|co|ltd|plc|sa|se|nv|ag|a s|holdings?|group|company|limited)\b", " ",
                                (name or ""), flags=_re.I).split() if w]
    terms = []
    if words:
        first = words[0]
        terms.append((" ".join(words[:2]) if first.lower() in NEWS_GENERIC and len(words) > 1 else first).lower())
    terms += NEWS_ALIASES.get(ticker.upper(), [])
    terms.append(ticker.upper())
    return [t for t in dict.fromkeys(terms) if len(t) >= 2]


def news_relevant(title: str, terms: list[str]) -> bool:
    import re as _re
    for t in terms:
        flags = 0 if t.isupper() else _re.I  # tickers and acronyms must match in capitals; names in any case
        if _re.search(r"(?<![A-Za-z])" + _re.escape(t) + r"(?![A-Za-z])", title, flags):
            return True
    return False


def news(ticker: str, n: int = 10, name: str | None = None) -> dict:
    """Recent headlines for a company (title, publisher, time, link - never article text). Yahoo Finance search.
    Tagged stories are preferred; returns {"items": [], ...} when the source is unavailable."""
    sym = ticker.upper().replace(".", "-")
    out = {"items": [], "source": "Yahoo Finance", "fetched_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    if FIXTURES:
        return out
    try:
        data = _get(f"https://query2.finance.yahoo.com/v1/finance/search?q={requests.utils.quote(sym)}"
                    "&quotesCount=0&newsCount=15&enableFuzzyQuery=false",
                    headers={"User-Agent": "Mozilla/5.0 (ModelPulse)"}, tries=2)
    except Exception as exc:  # noqa: BLE001
        print(f"  ! news unavailable for {sym}: {str(exc)[:80]}")
        return out
    items = []
    for r in data.get("news") or []:
        link = str(r.get("link") or "")
        if not r.get("title") or not link.startswith(("https://", "http://")):
            continue
        ts = r.get("providerPublishTime")
        items.append({"title": str(r["title"])[:220], "publisher": str(r.get("publisher") or "")[:60], "url": link,
                      "published": dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None,
                      "tickers": list(r.get("relatedTickers") or [])[:8]})
    terms = news_terms(sym, name)
    pool = [i for i in items if news_relevant(i["title"], terms)]  # the headline must name the company
    seen, keep = set(), []
    for i in sorted(pool, key=lambda x: x["published"] or "", reverse=True):
        if i["title"].lower() not in seen:
            seen.add(i["title"].lower())
            keep.append(i)
    out["items"] = keep[:n]
    return out


_FX: dict[str, tuple[float, str]] = {}


def fx_rate(cur: str) -> tuple[float, str]:
    """US dollars per one unit of `cur` and its date (Yahoo Finance spot rate)."""
    cur = cur.upper()
    if cur == "USD":
        return 1.0, dt.date.today().isoformat()
    if cur in _FX:
        return _FX[cur]
    if FIXTURES:
        data = _fixture("fx.json")
        _FX[cur] = (float(data[cur]), data.get("as_of", ""))
        return _FX[cur]
    rate = when = None
    try:
        h = price_history(f"{cur}USD=X")
        rate, when = h["price"], h["as_of"]
    except Exception as exc:  # noqa: BLE001
        print(f"  ! {cur}USD=X unavailable ({exc}); trying {cur}=X")
    if not rate:
        h = price_history(f"{cur}=X")  # quoted as units of cur per USD
        rate, when = (1 / h["price"] if h["price"] else None), h["as_of"]
    if not rate or rate <= 0:
        raise RuntimeError(f"no exchange rate for {cur}")
    _FX[cur] = (float(rate), when)
    return _FX[cur]


def rates() -> dict:
    """10-year Treasury yield and 13-week T-bill yield (decimals)."""
    out = {}
    for key, sym in (("rf_10y", "^TNX"), ("tbill_3m", "^IRX")):
        try:
            p = price_history(sym)["price"]
            out[key] = round((p / 10 if p > 20 else p) / 100, 5)
        except Exception as exc:  # noqa: BLE001
            print(f"  ! {sym} unavailable: {exc}")
    out.setdefault("rf_10y", 0.042)
    out.setdefault("tbill_3m", out["rf_10y"])
    return out
