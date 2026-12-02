"""Put a foreign (20-F / 40-F) filer on the same footing as a US 10-K filer.

Two adjustments, both recorded on fin so the model and the site can show them:

1. Currency: every money line is restated in US dollars at one spot rate (fundamentals.to_usd). Using one rate
   for all years keeps growth and margins the company's own instead of mixing in exchange-rate moves.
2. Share basis: a US listing is often an ADR that stands for several ordinary shares (TSMC 1:5, Alibaba 1:8,
   Toyota 1:10, Shell 1:2). The ratio is worked out from the US market cap and the US share price, then share
   counts and EPS are restated per US-listed share (fundamentals.per_listed_share), so the price target is
   directly comparable with the US price.
"""
from __future__ import annotations

import fundamentals
import sources

NICE = (1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30, 40, 50, 75, 100, 0.5, 1 / 3, 0.25, 0.2, 0.1)
_CAPS: dict | None = None


def to_usd(fin: dict) -> dict:
    """Convert fin to US dollars in place if the company reports in another currency."""
    cur = fin.get("currency") or "USD"
    if cur == "USD" or fin.get("fx"):
        return fin
    rate, when = sources.fx_rate(cur)
    print(f"  reports in {cur}: converted at {rate:.6g} USD per {cur} ({when})")
    return fundamentals.to_usd(fin, rate, cur, when)


def _nasdaq_cap(ticker: str) -> float | None:
    global _CAPS
    if sources.FIXTURES:
        return None
    if _CAPS is None:
        try:
            import screener_data
            _CAPS = screener_data.nasdaq_caps()
        except Exception as exc:  # noqa: BLE001
            print(f"  · nasdaq caps unavailable: {exc}")
            _CAPS = {}
    return (_CAPS.get(ticker.upper()) or (None,))[0]


def snap(raw: float) -> float | None:
    """Nearest common ADR ratio if within 12%, else None (the inputs don't agree)."""
    best = min(NICE, key=lambda n: abs(raw / n - 1))
    return best if abs(raw / best - 1) <= 0.12 else None


def share_basis(fin: dict, facts: dict, ticker: str, price: float, qs: dict | None = None) -> float | None:
    """Shares outstanding (millions) on the US-listed basis; restates fin per US-listed share when needed."""
    it = fin["items"]
    ordinary = fundamentals.shares_outstanding(facts) or (it.get("shares_diluted") or [None])[-1]
    if not fin.get("foreign") or not price or not ordinary:
        # US filers: the cover page can list only some share classes (Visa, Alphabet, Berkshire...). If it is far
        # from the market's count (market cap / price), use the market's count and say so.
        if price and not fin.get("foreign"):
            try:
                qs = qs if qs is not None else sources.quote_summary(ticker)
            except Exception:  # noqa: BLE001
                qs = {}
            cap = (qs or {}).get("market_cap") or _nasdaq_cap(ticker)
            if cap:
                mkt = cap / price
                if not ordinary or abs(ordinary / mkt - 1) > 0.25:
                    print(f"  ! {ticker}: cover-page shares {ordinary} vs market cap / price {mkt:.1f}: using the market count")
                    fin["share_note"] = (f"share count taken from market cap / price ({mkt:,.0f}mm); the SEC cover page "
                                         f"showed {ordinary or 0:,.0f}mm, likely only some share classes")
                    return round(mkt, 3)
        return ordinary
    if fin.get("adr_ratio"):
        return ordinary / fin["adr_ratio"]
    qs = qs if qs is not None else sources.quote_summary(ticker)
    caps = [c for c in ((qs or {}).get("market_cap"), _nasdaq_cap(ticker)) if c]
    # the cover-page count and the income-statement count can be on different bases (ADS vs ordinary):
    # use whichever lines up with a common ADR ratio
    diluted = (it.get("shares_diluted") or [None])[-1]
    found = []
    for base in [b for b in (ordinary, diluted) if b]:
        for c in caps:
            r = snap(base / (c / price))
            if r:
                found.append((abs(base / (c / price) / r - 1), r, base))
    if not found:
        print(f"  ! {ticker}: couldn't confirm the ADR ratio (caps {caps}); using market cap / price as the share count")
        fin["adr_ratio_note"] = "share count taken from market cap / price"
        fin["adr_ratio"] = 1.0
        return round(caps[0] / price, 3) if caps else ordinary
    _err, ratio, base = min(found)
    print(f"  US listing = {ratio:g} ordinary share(s) (from market cap / US price)")
    if base != diluted and diluted and abs(diluted / ordinary - 1) > 0.25:
        # the two counts disagree by more than dilution: restate the income-statement count onto the same basis
        r2 = snap(diluted / (base / ratio))
        if r2 and r2 != 1:
            fundamentals.per_listed_share(fin, r2)  # records adr_ratio = r2 (ordinary shares per US share)
            return round(base / ratio, 3)
        fin["adr_ratio"] = ratio
        return round(base / ratio, 3)
    if ratio != 1:
        fundamentals.per_listed_share(fin, ratio)
    else:
        fin["adr_ratio"] = 1.0
    return round(base / ratio, 3)


def prepare(facts: dict, ticker: str, price: float, years: int = 5, qs: dict | None = None) -> tuple[dict, float]:
    """fin in US dollars per US-listed share, and shares outstanding on that basis."""
    fin = to_usd(fundamentals.build(facts, years=years))
    return fin, share_basis(fin, facts, ticker, price, qs)


def note(fin: dict) -> str | None:
    """One plain-English line describing the adjustments, or None for a US-dollar 10-K filer."""
    parts = []
    fx = fin.get("fx")
    if fx:
        parts.append(f"Reported in {fx['currency']} and converted to US dollars at {fx['rate']:.6g} USD per "
                     f"{fx['currency']} ({fx['as_of']}) for every year")
    r = fin.get("adr_ratio")
    if r and r != 1:
        parts.append(f"per-share figures are per US-listed share (1 ADR = {r:g} ordinary shares)")
    elif fin.get("adr_ratio_note"):
        parts.append(f"US share basis {fin['adr_ratio_note']}")
    if fin.get("share_note"):
        parts.append(fin["share_note"])
    if fin.get("foreign"):
        parts.append(f"annual figures come from the {fin.get('annual_form', '20-F')}, which has no quarterly XBRL")
    return ("; ".join(parts) + ".") if parts else None
