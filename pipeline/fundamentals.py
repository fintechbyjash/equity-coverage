"""Turn SEC XBRL company facts into clean annual (10-K) financials."""
from __future__ import annotations

import datetime as dt

ANNUAL_FORMS = {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"}

# key -> (label, kind, candidate us-gaap concepts in priority order)
# kind: "flow" = income/cash-flow item over a year, "stock" = balance-sheet point in time
LINE_ITEMS: list[tuple[str, str, str, list[str]]] = [
    ("revenue", "Revenue", "flow", [
        "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueGoodsNet"]),
    ("cogs", "Cost of revenue", "flow", [
        "CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfServices"]),
    ("gross_profit", "Gross profit", "flow", ["GrossProfit"]),
    ("operating_income", "Operating income", "flow", ["OperatingIncomeLoss"]),
    ("d_and_a", "Depreciation & amortization", "flow", [
        "DepreciationDepletionAndAmortization", "DepreciationAndAmortization",
        "DepreciationAmortizationAndAccretionNet", "Depreciation"]),
    ("interest_expense", "Interest expense", "flow", [
        "InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt"]),
    ("pretax_income", "Pre-tax income", "flow", [
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"]),
    ("income_tax", "Income tax expense", "flow", ["IncomeTaxExpenseBenefit"]),
    ("net_income", "Net income", "flow", ["NetIncomeLoss", "ProfitLoss"]),
    ("eps_diluted", "Diluted EPS ($)", "flow", ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted"]),
    ("shares_diluted", "Diluted shares (mm)", "flow", ["WeightedAverageNumberOfDilutedSharesOutstanding"]),
    ("cfo", "Cash from operations", "flow", [
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"]),
    ("capex", "Capital expenditures", "flow", [
        "PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"]),
    ("dividends", "Dividends paid", "flow", ["PaymentsOfDividends", "PaymentsOfDividendsCommonStock"]),
    ("cash", "Cash & equivalents", "stock", [
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"]),
    ("current_assets", "Current assets", "stock", ["AssetsCurrent"]),
    ("total_assets", "Total assets", "stock", ["Assets"]),
    ("current_liabilities", "Current liabilities", "stock", ["LiabilitiesCurrent"]),
    ("total_liabilities", "Total liabilities", "stock", ["Liabilities"]),
    ("short_term_debt", "Short-term debt", "stock", [
        "LongTermDebtCurrent", "DebtCurrent", "ShortTermBorrowings", "LoansAndNotesPayable",
        "LongTermDebtAndCapitalLeaseObligationsCurrent", "CommercialPaper"]),
    ("long_term_debt", "Long-term debt", "stock", [
        "LongTermDebtNoncurrent", "LongTermDebt", "LongTermDebtAndCapitalLeaseObligations"]),
    ("equity", "Shareholders' equity", "stock", [
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]),
    # appended later (keep order: Live_Data rows are fixed)
    ("ppe_net", "PP&E, net", "stock", [
        "PropertyPlantAndEquipmentNet",
        "PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization"]),
    ("sga", "SG&A", "flow", ["SellingGeneralAndAdministrativeExpense", "GeneralAndAdministrativeExpense"]),
    ("buybacks", "Share repurchases", "flow", ["PaymentsForRepurchaseOfCommonStock"]),
    ("debt_repaid", "Debt repayments", "flow", ["RepaymentsOfLongTermDebt", "RepaymentsOfDebt",
                                                 "RepaymentsOfDebtMaturingInMoreThanThreeMonths",
                                                 "RepaymentsOfLongTermDebtAndCapitalSecurities", "RepaymentsOfSeniorDebt"]),
    ("debt_issued", "Debt issued", "flow", ["ProceedsFromIssuanceOfLongTermDebt", "ProceedsFromIssuanceOfDebt",
                                                "ProceedsFromDebtMaturingInMoreThanThreeMonths",
                                                "ProceedsFromIssuanceOfSeniorLongTermDebt"]),
    ("cfi", "Cash from investing", "flow", [
        "NetCashProvidedByUsedInInvestingActivities",
        "NetCashProvidedByUsedInInvestingActivitiesContinuingOperations"]),
    ("cff", "Cash from financing", "flow", [
        "NetCashProvidedByUsedInFinancingActivities",
        "NetCashProvidedByUsedInFinancingActivitiesContinuingOperations"]),
    ("equity_investments", "Equity-method & long-term investments", "stock", [
        "EquityMethodInvestments", "LongTermInvestments"]),
]

# IFRS (ifrs-full) names used by 20-F / 40-F filers, tried after the US-GAAP names above
IFRS = {'revenue': ['Revenue', 'RevenueFromContractsWithCustomers', 'RevenueFromSaleOfGoods'],
        'cogs': ['CostOfSales'],
        'operating_income': ['ProfitLossFromOperatingActivities'],
        'd_and_a': ['DepreciationAndAmortisationExpense', 'AdjustmentsForDepreciationAndAmortisationExpense', 'DepreciationAmortisationAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss', 'AdjustmentsForDepreciationAmortisationAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss', 'DepreciationExpense'],
        'interest_expense': ['FinanceCosts', 'InterestExpenseOnBorrowings', 'InterestPaidClassifiedAsOperatingActivities'],
        'pretax_income': ['ProfitLossBeforeTax'],
        'income_tax': ['IncomeTaxExpenseContinuingOperations'],
        'net_income': ['ProfitLossAttributableToOwnersOfParent'],
        'eps_diluted': ['DilutedEarningsLossPerShare', 'BasicAndDilutedEarningsLossPerShare', 'DilutedEarningsLossPerShareFromContinuingOperations'],
        'shares_diluted': ['AdjustedWeightedAverageShares', 'WeightedAverageShares'],
        'cfo': ['CashFlowsFromUsedInOperatingActivities', 'CashFlowsFromUsedInOperatingActivitiesContinuingOperations'],
        'capex': ['PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities', 'PurchaseOfPropertyPlantAndEquipment', 'PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestmentPropertyAndOtherNoncurrentAssets',
        'PurchaseOfOtherLongtermAssetsClassifiedAsInvestingActivities'],
        'dividends': ['DividendsPaidClassifiedAsFinancingActivities', 'DividendsPaidToEquityHoldersOfParentClassifiedAsFinancingActivities', 'DividendsPaid', 'DividendsPaidOrdinaryShares'],
        'cash': ['CashAndCashEquivalents'],
        'current_assets': ['CurrentAssets'],
        'current_liabilities': ['CurrentLiabilities'],
        'short_term_debt': ['CurrentBorrowings', 'ShorttermBorrowings', 'CurrentPortionOfLongtermBorrowings', 'CurrentLoansAndBorrowings', 'CurrentBondsIssued'],
        'long_term_debt': ['NoncurrentPortionOfNoncurrentBorrowings', 'LongtermBorrowings', 'NoncurrentBorrowings', 'NoncurrentLoansAndBorrowings', 'Borrowings'],
        'equity': ['EquityAttributableToOwnersOfParent', 'Equity'],
        'ppe_net': ['PropertyPlantAndEquipment'],
        'sga': ['SellingGeneralAndAdministrativeExpense', 'AdministrativeExpense'],
        'buybacks': ['PaymentsToAcquireOrRedeemEntitysShares', 'PurchaseOfTreasuryShares'],
        'debt_repaid': ['RepaymentsOfBorrowingsClassifiedAsFinancingActivities', 'RepaymentsOfBorrowings', 'RepaymentsOfNoncurrentBorrowings', 'RepaymentsOfBondsNotesAndDebentures'],
        'debt_issued': ['ProceedsFromBorrowingsClassifiedAsFinancingActivities', 'ProceedsFromBorrowings', 'ProceedsFromNoncurrentBorrowings', 'ProceedsFromIssueOfBondsNotesAndDebentures'],
        'cfi': ['CashFlowsFromUsedInInvestingActivities'],
        'cff': ['CashFlowsFromUsedInFinancingActivities'],
        'equity_investments': ['InvestmentsAccountedForUsingEquityMethod']}

PER_SHARE = {"eps_diluted"}
ZERO_IF_UNTAGGED = ("short_term_debt", "debt_repaid", "debt_issued", "buybacks", "dividends",
                    "equity_investments")
SHARE_COUNTS = {"shares_diluted"}


def _d(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


class NonUSD(ValueError):
    """Kept for callers that still catch it; build() now converts instead of raising."""


def concepts_for(key: str) -> list[str]:
    """US-GAAP names first, then IFRS names (net income: owners of the parent before total profit)."""
    base = next(c for k, _l, _kind, c in LINE_ITEMS if k == key)
    extra = IFRS.get(key, [])
    if key == "net_income":
        return ["NetIncomeLoss"] + extra + [c for c in base if c != "NetIncomeLoss"]
    return base + [c for c in extra if c not in base]


def _node(facts: dict, concept: str) -> dict | None:
    f = facts.get("facts", {})
    return f.get("us-gaap", {}).get(concept) or f.get("ifrs-full", {}).get(concept)


def reporting_currency(facts: dict) -> str | None:
    """Currency the company reports in: the unit with the most annual revenue / net income facts."""
    for key in ("revenue", "net_income"):
        for c in concepts_for(key):
            node = _node(facts, c)
            if node and node.get("units"):
                counts = {u: sum(1 for r in rows if r.get("form") in ANNUAL_FORMS)
                          for u, rows in node["units"].items() if "/" not in u}
                if counts and max(counts.values()) > 0:
                    return max(counts, key=lambda u: (counts[u], u == "USD"))
    return None


def _facts(facts: dict, concept: str, unit_pref: str) -> list[dict]:
    node = _node(facts, concept)
    if not node:
        return []
    units = node.get("units", {})
    rows = units.get(unit_pref)
    if rows is None:
        # never mix currencies: only fall back to a unit of the same kind (money / per share / shares)
        kind = "ps" if "/" in unit_pref else ("sh" if unit_pref == "shares" else "money")
        same = [u for u in units if ("ps" if "/" in u else ("sh" if u == "shares" else "money")) == kind]
        rows = units[same[0]] if len(same) == 1 and kind != "money" else []
    return [r for r in rows if r.get("form") in ANNUAL_FORMS]


def _annual_values(rows: list[dict], kind: str) -> dict[str, tuple[float, str]]:
    """period-end date -> (value, filed). Latest filing wins (captures restatements)."""
    out: dict[str, tuple[float, str]] = {}
    for r in rows:
        if kind == "flow":
            if "start" not in r:
                continue
            days = (_d(r["end"]) - _d(r["start"])).days
            if not 340 <= days <= 380:
                continue
        prev = out.get(r["end"])
        if prev is None or r.get("filed", "") >= prev[1]:
            out[r["end"]] = (float(r["val"]), r.get("filed", ""), r.get("accn", ""), r.get("form", ""))
    return out


def build(facts: dict, years: int = 5) -> dict:
    """Return {"periods": [...end dates oldest->newest], "labels": [...], "items": {key: [...]},
    "concepts": {key: concept used}} in $ millions (EPS in $, shares in millions)."""
    cur = reporting_currency(facts) or "USD"
    series: dict[str, dict[str, float]] = {}
    used: dict[str, str] = {}
    src: dict[str, dict[str, tuple]] = {}  # key -> end -> (concept, accn, filed, form)
    for key, _label, kind, _c in LINE_ITEMS:
        concepts = concepts_for(key)
        unit = f"{cur}/shares" if key in PER_SHARE else ("shares" if key in SHARE_COUNTS else cur)
        # pick the concept with the most recent data as primary, fill older gaps from the rest
        ranked = []
        for c in concepts:
            vals = _annual_values(_facts(facts, c, unit), kind)
            if vals:
                ranked.append((max(vals), c, vals))
        ranked.sort(key=lambda x: x[0], reverse=True)
        merged: dict[str, float] = {}
        for _, c, vals in ranked:
            used.setdefault(key, c)
            for end, (v, f_, accn, form) in vals.items():
                if end not in merged:
                    merged[end] = v
                    src.setdefault(key, {})[end] = (c, accn, f_, form)
        series[key] = merged

    # fiscal year ends = flow periods reported for revenue / net income
    anchor = series.get("revenue") or series.get("net_income") or {}
    if len(anchor) < 2 and series.get("net_income"):
        anchor = series["net_income"]
    ends = sorted(anchor)[-years:]
    if not ends:
        raise ValueError("no annual 10-K data found in XBRL facts")

    def scale(key, v):
        if v is None:
            return None
        if key in PER_SHARE:
            return round(v, 4)
        return round(v / 1e6, 3)

    items = {}
    for key, *_ in LINE_ITEMS:
        s = series.get(key, {})
        items[key] = [scale(key, s.get(e)) for e in ends]

    # derived where the tag is missing
    for i in range(len(ends)):
        if items["gross_profit"][i] is None and items["revenue"][i] is not None and items["cogs"][i] is not None:
            items["gross_profit"][i] = round(items["revenue"][i] - items["cogs"][i], 3)

    # total liabilities is often not tagged: derive it from assets - total equity (incl. NCI)
    if any(v is None for v in items["total_liabilities"]):
        eq_total = (_annual_values(_facts(facts, "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
                                          cur), "stock")
                    or _annual_values(_facts(facts, "Equity", cur), "stock"))
        for i, e in enumerate(ends):
            if items["total_liabilities"][i] is None and items["total_assets"][i] is not None:
                eq = eq_total.get(e, (None,))[0]
                eq = eq / 1e6 if eq is not None else items["equity"][i]
                if eq is not None:
                    items["total_liabilities"][i] = round(items["total_assets"][i] - eq, 3)

    def annual(concept, kind="stock"):
        return {e: v[0] / 1e6 for e, v in _annual_values(_facts(facts, concept, cur), kind).items()}

    # operating profit: many IFRS income statements don't present it - derive it as pre-tax profit + interest
    if any(v is None for v in items["operating_income"]):
        hit = False
        for i in range(len(ends)):
            if items["operating_income"][i] is None and items["pretax_income"][i] is not None:
                items["operating_income"][i] = round(items["pretax_income"][i] + (items["interest_expense"][i] or 0), 3)
                hit = True
        if hit:
            used["operating_income"] = (used.get("operating_income") or "") + " (derived: pre-tax income + interest)"

    # debt: IFRS filers often tag bonds apart from bank borrowings; US-GAAP filers sometimes tag only notes
    extras = {"long_term_debt": ["NoncurrentPortionOfNoncurrentBondsIssued", "NoncurrentBondsIssued"],
              "short_term_debt": ["CurrentBondsIssuedAndCurrentPortionOfNoncurrentBondsIssued", "CurrentBondsIssued"]}
    total_b = annual("Borrowings")
    for key, tags in extras.items():
        bonds = next((v for v in (annual(t) for t in tags) if v), {})
        if not bonds:
            continue
        for i, e in enumerate(ends):
            b = bonds.get(e)
            if b is None:
                continue
            cur_v = items[key][i] or 0
            others = (items["long_term_debt"][i] or 0) + (items["short_term_debt"][i] or 0)
            if total_b.get(e) and others + b > total_b[e] * 1.05:
                continue  # the borrowings figure already includes the bonds
            items[key][i] = round(cur_v + b, 3)
            used[key] = (used.get(key) or "") + " + bonds issued"
    if all(v is None for v in items["long_term_debt"]):
        parts = [annual(t) for t in ("SeniorLongTermNotes", "ConvertibleDebtNoncurrent", "LongTermNotesPayable",
                                     "UnsecuredLongTermDebt", "LongTermBankLoansNoncurrent")]
        parts = [p for p in parts if p]
        if parts:
            items["long_term_debt"] = [round(sum(p.get(e, 0) for p in parts), 3) if any(e in p for p in parts) else None
                                       for e in ends]
            used["long_term_debt"] = "sum of notes / convertible / bank-loan tags"

    # capital spending: when no standard tag exists (custom company tags), assume capex = D&A and say so
    if all(v is None for v in items["capex"]) and any(v for v in items["d_and_a"]):
        items["capex"] = [abs(v) if v is not None else None for v in items["d_and_a"]]
        used["capex"] = "not tagged - estimated as equal to D&A"

    # detail lines a company doesn't tag in some years: an explicit 0 so every model link has a value to flow
    for key in ZERO_IF_UNTAGGED:
        if any(v is None for v in items.get(key, [])):
            items[key] = [0.0 if v is None else v for v in items[key]]
            used[key] = used.get(key, "not tagged") + " (untagged years = 0)"

    labels = [f"FY{_d(e).year}" for e in ends]
    sources_ = {key: [src.get(key, {}).get(e) for e in ends] for key, *_ in LINE_ITEMS}
    forms = [x[3] for x in (sources_.get("revenue") or []) + (sources_.get("net_income") or []) if x]
    annual_form = (forms[-1] if forms else "10-K").replace("/A", "")
    return {"periods": ends, "labels": labels, "items": items, "concepts": used, "sources": sources_,
            "currency": cur, "annual_form": annual_form, "foreign": annual_form in ("20-F", "40-F"),
            "meta": {key: {"label": label, "kind": kind} for key, label, kind, _ in LINE_ITEMS}}


MONEY_SKIP = SHARE_COUNTS


def to_usd(fin: dict, rate: float, cur: str, as_of: str) -> dict:
    """Restate every money line (and EPS) in US dollars at one spot rate, so growth rates and margins are the
    company's own, not exchange-rate moves. Records the rate on fin["fx"]."""
    for key, vals in fin["items"].items():
        if key in MONEY_SKIP:
            continue
        nd = 4 if key in PER_SHARE else 3
        fin["items"][key] = [round(v * rate, nd) if v is not None else None for v in vals]
    fin["fx"] = {"currency": cur, "rate": rate, "as_of": as_of}
    return fin


def per_listed_share(fin: dict, ratio: float) -> dict:
    """Restate share counts and EPS per US-listed share (ADR): 1 ADR = ratio ordinary shares."""
    it = fin["items"]
    it["shares_diluted"] = [round(v / ratio, 3) if v is not None else None for v in it["shares_diluted"]]
    it["eps_diluted"] = [round(v * ratio, 4) if v is not None else None for v in it["eps_diluted"]]
    fin["adr_ratio"] = ratio
    return fin


def shares_outstanding(facts: dict) -> float | None:
    """Latest cover-page share count (millions)."""
    node = facts.get("facts", {}).get("dei", {}).get("EntityCommonStockSharesOutstanding")
    if not node:
        return None
    rows = node.get("units", {}).get("shares", [])
    if not rows:
        return None
    # cover page may list several share classes for the same date: sum the latest date
    latest = max(r["end"] for r in rows)
    latest_filed = max(r.get("filed", "") for r in rows if r["end"] == latest)
    total = sum(r["val"] for r in rows if r["end"] == latest and r.get("filed", "") == latest_filed)
    return round(total / 1e6, 3)


def latest_annual(facts: dict, concepts: list[str], kind: str = "stock", fin: dict | None = None) -> float | None:
    """Latest annual value ($mm) of the first concept that has data (used for one-off checks like goodwill).
    With fin, reads the company's reporting currency and converts at fin's exchange rate."""
    cur = (fin or {}).get("currency") or "USD"
    rate = ((fin or {}).get("fx") or {}).get("rate") or 1.0
    for c in concepts:
        vals = _annual_values(_facts(facts, c, cur), kind)
        if vals:
            return round(vals[max(vals)][0] / 1e6 * rate, 3)
    return None


# ------------------------------------------------------------------ latest quarter / trailing twelve months
QUARTER_ITEMS = ("revenue", "operating_income", "net_income", "eps_diluted", "cfo", "capex")


def _all_rows(facts: dict, concept: str, unit: str) -> list[dict]:
    node = facts.get("facts", {}).get("us-gaap", {}).get(concept)
    if not node:
        return []
    return [r for r in node.get("units", {}).get(unit, []) if "start" in r and r.get("form", "").startswith(("10-K", "10-Q"))]


def _durations(rows):
    """(start, end) -> value, latest filing wins."""
    best = {}
    for r in rows:
        k = (r["start"], r["end"])
        if k not in best or r.get("filed", "") >= best[k][1]:
            best[k] = (float(r["val"]), r.get("filed", ""), r.get("form", ""))
    return best


def latest_quarter(facts: dict, fin: dict) -> dict | None:
    """Latest reported quarter vs the same quarter a year ago, and trailing-twelve-month figures from 10-Q + 10-K
    data. Returns None when the company files no usable quarterly XBRL."""
    out = {"quarter": {}, "ttm": {}, "fy": {}}
    anchor = None
    for key in QUARTER_ITEMS:
        concept = (fin.get("concepts", {}).get(key) or "").split(" (")[0]
        if not concept:
            continue
        unit = "USD/shares" if key in PER_SHARE else "USD"
        d = _durations(_all_rows(facts, concept, unit))
        if not d:
            continue
        scale = (lambda v: round(v, 4)) if key in PER_SHARE else (lambda v: round(v / 1e6, 3))
        days = lambda k: (_d(k[1]) - _d(k[0])).days  # noqa: E731
        fys = sorted((k for k in d if 340 <= days(k) <= 380), key=lambda k: k[1])
        if not fys:
            continue
        fy = fys[-1]
        last_end = max(k[1] for k in d)
        if key == "revenue":
            anchor = {"end": last_end, "fy_end": fy[1]}
        # discrete quarter ending last_end, and the one a year earlier
        q = [k for k in d if k[1] == last_end and 80 <= days(k) <= 100]
        if not q and last_end == fy[1]:  # Q4 is rarely tagged on its own: FY minus nine-month YTD
            ytd9 = [k for k in d if k[0] == fy[0] and 260 <= days(k) <= 290]
            q_val = d[fy][0] - d[ytd9[0]][0] if ytd9 else None
        else:
            q_val = d[q[0]][0] if q else None
        prior_end = _d(last_end) - dt.timedelta(days=364)
        pq = [k for k in d if abs((_d(k[1]) - prior_end).days) <= 10 and 80 <= days(k) <= 100]
        if not pq:
            pfys = [k for k in fys if abs((_d(k[1]) - prior_end).days) <= 10]
            if pfys:
                p9 = [k for k in d if k[0] == pfys[0][0] and 260 <= days(k) <= 290]
                pq_val = d[pfys[0]][0] - d[p9[0]][0] if p9 else None
            else:
                pq_val = None
        else:
            pq_val = d[pq[0]][0]
        if q_val is not None:
            out["quarter"][key] = {"cur": scale(q_val), "prior": scale(pq_val) if pq_val is not None else None,
                                   "chg": (q_val / pq_val - 1) if pq_val not in (None, 0) and pq_val > 0 else None}
        # trailing twelve months: FY + current YTD - prior-year YTD
        if last_end == fy[1]:
            ttm = d[fy][0]
        else:
            ytd = [k for k in d if k[1] == last_end and k[0] > fy[1]]
            ytd = max(ytd, key=days) if ytd else None
            prior_ytd = None
            if ytd:
                for k in d:
                    if abs((_d(k[1]) - prior_end).days) <= 10 and abs(days(k) - days(ytd)) <= 10:
                        prior_ytd = k
                        break
            ttm = d[fy][0] + d[ytd][0] - d[prior_ytd][0] if ytd and prior_ytd else None
        if ttm is not None and key != "eps_diluted":
            out["ttm"][key] = scale(ttm)
        if key == "eps_diluted" and ttm is not None:
            out["ttm"][key] = scale(ttm)
        out["fy"][key] = scale(d[fy][0])
    if not anchor or not out["quarter"]:
        return None
    end = _d(anchor["end"])
    out["as_of"] = anchor["end"]
    out["is_10q"] = anchor["end"] != anchor["fy_end"]
    out["label"] = f"Quarter ended {end.strftime('%b %d, %Y')}"
    return out
