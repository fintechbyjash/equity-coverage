"""Foreign filers: IFRS line items in another currency, converted to US dollars and to a per-ADR basis."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import fundamentals  # noqa: E402
import listing  # noqa: E402

listing._CAPS = {}  # no network in tests


def fy(val, year, form="20-F", start=True):
    r = {"end": f"{year}-12-31", "val": val, "form": form, "filed": f"{year + 1}-03-01", "accn": f"a{year}"}
    if start:
        r["start"] = f"{year}-01-01"
    return r


def series(vals, unit="EUR", start=True):
    return {"units": {unit: [fy(v, 2021 + i, start=start) for i, v in enumerate(vals)]}}


ifrs = {
    "Revenue": series([30e9, 31e9, 33e9, 36e9]),
    "CostOfSales": series([9e9, 9.5e9, 9.9e9, 10.5e9]),
    "ProfitLossFromOperatingActivities": series([7e9, 7.2e9, 8e9, 9e9]),
    "ProfitLossBeforeTax": series([6.8e9, 7e9, 7.9e9, 8.8e9]),
    "IncomeTaxExpenseContinuingOperations": series([1.7e9, 1.8e9, 2e9, 2.2e9]),
    "ProfitLoss": series([5.2e9, 5.3e9, 6e9, 6.7e9]),
    "ProfitLossAttributableToOwnersOfParent": series([5e9, 5.2e9, 5.9e9, 6.6e9]),
    "DilutedEarningsLossPerShare": series([2.5, 2.6, 2.95, 3.3], unit="EUR/shares"),
    "AdjustedWeightedAverageShares": series([2e9] * 4, unit="shares"),
    "CashFlowsFromUsedInOperatingActivities": series([7e9, 7.5e9, 8e9, 9e9]),
    "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities": series([1e9] * 4),
    "AdjustmentsForDepreciationAndAmortisationExpense": series([1.5e9] * 4),
    "CashAndCashEquivalents": series([8e9, 9e9, 10e9, 11e9], start=False),
    "Assets": series([70e9, 72e9, 75e9, 80e9], start=False),
    "Liabilities": series([30e9, 31e9, 32e9, 33e9], start=False),
    "EquityAttributableToOwnersOfParent": series([40e9, 41e9, 43e9, 47e9], start=False),
    "NoncurrentPortionOfNoncurrentBorrowings": series([7e9] * 4, start=False),
    # a stray convenience translation in USD must not be picked up as the reporting currency
    "Equity": {"units": {"EUR": [fy(47.5e9, 2024, start=False)], "USD": []}},
}
facts = {"facts": {"ifrs-full": ifrs, "dei": {"EntityCommonStockSharesOutstanding": {
    "units": {"shares": [{"end": "2025-02-01", "val": 2e9, "filed": "2025-03-01"}]}}}}}

assert fundamentals.reporting_currency(facts) == "EUR"
fin = fundamentals.build(facts)
it = fin["items"]
assert fin["currency"] == "EUR" and fin["foreign"] and fin["annual_form"] == "20-F", fin["annual_form"]
assert it["revenue"][-1] == 36000 and it["cogs"][-1] == 10500 and it["gross_profit"][-1] == 25500
assert it["net_income"][-1] == 6600, "owners-of-parent profit beats total profit"
assert it["long_term_debt"][-1] == 7000 and it["d_and_a"][-1] == 1500 and it["capex"][-1] == 1000

fundamentals.to_usd(fin, 1.10, "EUR", "2026-12-01")
assert abs(it["revenue"][-1] - 39600) < 0.01 and abs(it["eps_diluted"][-1] - 3.63) < 1e-6
assert it["shares_diluted"][-1] == 2000, "share counts are not currency"
g = [it["revenue"][i] / it["revenue"][i - 1] - 1 for i in (1, 2, 3)]
assert abs(g[-1] - (36 / 33 - 1)) < 1e-6, "one spot rate keeps the company's own growth"

# ADR ratio from market cap / price: 2,000mm ordinary shares, 400mm ADRs -> 1 ADR = 5 shares
assert listing.snap(5.04) == 5 and listing.snap(7.9) == 8 and listing.snap(1.02) == 1 and listing.snap(6.9) is None
shares = listing.share_basis(fin, facts, "XYZ", price=100.0, qs={"market_cap": 40000.0})
assert shares == 400 and fin["adr_ratio"] == 5
assert it["shares_diluted"][-1] == 400 and abs(it["eps_diluted"][-1] - 18.15) < 1e-6
note = listing.note(fin)
assert "EUR" in note and "1 ADR = 5 ordinary shares" in note, note

# a US 10-K filer is untouched
us = {"facts": {"us-gaap": {"Revenues": series([1e9, 2e9], unit="USD"),
                            "NetIncomeLoss": series([1e8, 2e8], unit="USD")}}}
for v in us["facts"]["us-gaap"].values():
    for r in v["units"]["USD"]:
        r["form"] = "10-K"
f2 = listing.to_usd(fundamentals.build(us))
assert not f2["foreign"] and not f2.get("fx") and listing.note(f2) is None and f2["items"]["revenue"] == [1000, 2000]
print("OK  foreign filers: IFRS line items, EUR -> USD at one rate, 1 ADR = 5 shares, US filers untouched")
