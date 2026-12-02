"""Build a {TICKER}_v{N}.xlsx 3-statement model from SEC EDGAR data.

Follows JJ's three-statement-model-builder conventions:
* hidden historicals tab (Live_Data) labelled with its source; separate IS / BS / CF tabs,
  roll-forward schedules (PP&E, D&A, other NCA, equity/retained earnings, debt + revolver sweep,
  interest), Revenue Build, WACC, DCF and Financial Ratios tabs
* layout and look follow JJ's LNG model: Calibri 12, navy banners, Cover first; A1 left blank;
  column A narrow, labels in B, data from column D
* blue = hardcoded, black = same-sheet formula, green = cross-sheet link; no SUMPRODUCT/MMULT
* "$" number format and bold ONLY on summed (total / subtotal) rows
* balance check row nets to zero; bull / base / bear selector drives the assumptions
"""
from __future__ import annotations

import re
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.workbook.defined_name import DefinedName

from fundamentals import LINE_ITEMS
from layout import MARKET, MARKET_HEADER_ROW, SCALARS, YEAR_COLS, item_row

FONT = "Calibri"
SIZE = 12
NAVY, NAVY2, HILITE = "1F3864", "1F3764", "FFF2CC"
WHITE = "FFFFFF"
LAST_COL = "K"
BLUE, BLACK, GREEN = "0000FF", "000000", "008000"
NUM = '#,##0.0_);[Red](#,##0.0)'
TOT = '$#,##0.0_);[Red]($#,##0.0)'
PCT = '0.0%;[Red](0.0%)'
MULT = '0.0"x"'
PS = '0.00_);[Red](0.00)'
HIST, PROJ = ["D", "E", "F"], ["G", "H", "I", "J", "K"]
ALL = HIST + PROJ
PREV = {c: chr(ord(c) - 1) for c in ALL}
STANCES = {"bullish": 1, "bull": 1, "balanced": 2, "base": 2, "traditional": 2, "conservative": 2,
           "bearish": 3, "bear": 3}


def _q(sheet: str) -> str:
    return f"'{sheet}'" if re.search(r"[^A-Za-z0-9_]", sheet) else sheet


def L(key: str, col: str) -> str:
    """Link into the hidden historicals tab."""
    return f"Live_Data!{col}{item_row(key)}"


def LM(key: str) -> str:
    return f"Live_Data!$B${MARKET[key][0]}"


def _cols(a, b):
    return [chr(x) for x in range(ord(a), ord(b) + 1)]


def banner(ws, row, first="B", last=LAST_COL, fill=NAVY):
    """Navy band across the row, white text (the LNG model's title / section style)."""
    for col in _cols(first, last):
        c = ws[f"{col}{row}"]
        c.fill = PatternFill("solid", fgColor=fill)
        if not (isinstance(c.value, (int, float)) and not isinstance(c.value, bool)) and not (
                isinstance(c.value, str) and c.value.startswith("=")):
            c.font = Font(name=FONT, size=SIZE, bold=False, color=WHITE)


class Sheet:
    def __init__(self, wb, title, label, heading):
        self.ws = wb.create_sheet(title)
        self.title = title
        ws = self.ws
        ws.sheet_view.showGridLines = False
        ws.sheet_view.zoomScale = 80
        ws.column_dimensions["A"].width = 2.75
        ws.column_dimensions["B"].width = 50
        ws.column_dimensions["C"].width = 4
        for c in ALL:
            ws.column_dimensions[c].width = 13
        self.put("B2", heading)
        banner(ws, 2)

    def ref(self, cell):
        return f"{_q(self.title)}!{cell}"

    def put(self, cell, value, fmt=None, bold=False, note=None):
        c = self.ws[cell]
        c.value = value
        if isinstance(value, str) and value.startswith("="):
            color = GREEN if "!" in value else BLACK
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            color = BLUE
        else:
            color = BLACK
        c.font = Font(name=FONT, size=SIZE, bold=False, color=color)  # JJ: no bold anywhere
        if fmt:
            c.number_format = fmt
        if note:
            c.comment = Comment(note, "Model builder")
        return c

    def header(self, row, years):
        self.put(f"B{row}", "Fiscal year ($ in millions, except per-share data)")
        for c, y in zip(ALL, years):
            self.put(f"{c}{row}", str(y))
            self.ws[f"{c}{row}"].alignment = Alignment(horizontal="right")
        banner(self.ws, row, fill=NAVY2)

    def line(self, row, label, values: dict, fmt=NUM, total=False, note=None):
        self.put(f"B{row}", label, bold=total, note=note)
        for col, v in values.items():
            if v is None:
                continue
            self.put(f"{col}{row}", v, TOT if total and fmt == NUM else fmt, bold=total)

    def section(self, row, text):
        self.put(f"B{row}", text)
        banner(self.ws, row)


def _avg(xs):
    """Median of the available years: robust to one-off impairments or gains."""
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def _clip(x, lo, hi, default):
    if x is None:
        return default
    return max(lo, min(hi, x))


TG_BASE = 0.03       # long-run (terminal) nominal growth, base case
FADE_KEEP = 0.4      # share of the year-2 growth premium over terminal growth still left in year 5
PREMIUM_CAP = 0.15   # ...measured on at most 15 points of premium, so year-5 growth tops out near 9%
EXIT_CAP = 25        # exit EV/EBITDA bounded 4x-25x


def growth_path(g1: float, g2: float, tg: float) -> list[float]:
    """Base-case revenue growth for years 1-5: consensus (or history) for years 1-2, then a straight-line fade
    to a year-5 rate that still keeps 40% of the year-2 premium over long-run growth. Years 6-10 (DCF tab)
    keep fading from there to the terminal rate."""
    g5 = tg + min(g2 - tg, PREMIUM_CAP) * FADE_KEEP
    return [g1, g2, g2 + (g5 - g2) / 3, g2 + 2 * (g5 - g2) / 3, g5]


def _consensus_growth(fin: dict, est: list | None) -> tuple[float | None, float | None, str]:
    """Match analysts' revenue-growth estimates to projection years 1 and 2 by fiscal-year end date."""
    if not est:
        return None, None, ""
    last_end = (fin.get("periods") or [""])[-1][:4]
    by_year = {}
    for e in est:
        if e.get("growth") is None or not e.get("end"):
            continue
        by_year[int(str(e["end"])[:4])] = e
    if not last_end.isdigit():
        return None, None, ""
    y1, y2 = by_year.get(int(last_end) + 1), by_year.get(int(last_end) + 2)
    clip = lambda v: max(-0.3, min(0.5, v))  # noqa: E731
    g1 = clip(y1["growth"]) if y1 else None
    g2 = clip(y2["growth"]) if y2 else None
    n = max((e.get("analysts") or 0) for e in (y1, y2) if e) if (y1 or y2) else 0
    return g1, g2, f"{n} analysts" if n else "analysts"


def _drivers(fin: dict, stance: str, consensus: list | None = None) -> dict:
    it = {k: (v[-3:] if v else [None] * 3) for k, v in fin["items"].items()}
    g = lambda k, i=-1: it[k][i]  # noqa: E731
    rev = it["revenue"]
    cagr = None
    if rev[0] and rev[-1] and rev[0] > 0 and rev[-1] > 0:
        cagr = (rev[-1] / rev[0]) ** 0.5 - 1
    base_g = _clip(cagr, -0.05, 0.12, 0.03)
    cogs = _avg([c / r for c, r in zip(it["cogs"], rev) if c is not None and r])
    gp = [r - c if r is not None and c is not None else None for r, c in zip(rev, it["cogs"])]
    opex = _avg([(p - o) / r for p, o, r in zip(gp, it["operating_income"], rev)
                 if p is not None and o is not None and r]) if cogs is not None else \
        _avg([(r - o) / r for r, o in zip(rev, it["operating_income"]) if r and o is not None])
    cogs = cogs or 0.0
    ppe_mode = g("ppe_net") is not None and (it["ppe_net"][-2] or 0) > 0
    da_rate = (g("d_and_a") or 0) / it["ppe_net"][-2] if ppe_mode else \
        _avg([d / r for d, r in zip(it["d_and_a"], rev) if d is not None and r]) or 0
    debt_now = (g("short_term_debt") or 0) + (g("long_term_debt") or 0)
    debt_prev = (it["short_term_debt"][-2] or 0) + (it["long_term_debt"][-2] or 0)
    net_repay = (g("debt_repaid") or 0) - (g("debt_issued") or 0)
    ni_cons = (g("pretax_income") or 0) - (g("income_tax") or 0)
    nci = ni_cons - (g("net_income") or 0)
    shares = it["shares_diluted"]
    sh_chg = (shares[-1] / shares[0]) ** 0.5 - 1 if shares[0] and shares[-1] else 0
    d = {
        "base_growth": base_g,
        "cogs": cogs, "opex": _clip(opex, -0.5, 1.5, 0.2),
        "ppe_mode": ppe_mode, "da_rate": _clip(da_rate, 0, 0.5, 0.05),
        "capex": _clip(_avg([c / r for c, r in zip(it["capex"], rev) if c is not None and r]), 0, 0.8, 0.05),
        "oca": _clip(((g("current_assets") or 0) - (g("cash") or 0)) / rev[-1] if rev[-1] else None, 0, 2, 0.1),
        "ocl": _clip(((g("current_liabilities") or 0) - (g("short_term_debt") or 0)) / rev[-1] if rev[-1] else None,
                     0, 2, 0.1),
        "tax": _clip((g("income_tax") or 0) / g("pretax_income") if g("pretax_income") else None, 0, 0.35, 0.21),
        "nci": _clip(nci / ni_cons if ni_cons > 0 else 0, 0, 0.9, 0),
        "payout": _clip((g("dividends") or 0) / g("net_income") if (g("net_income") or 0) > 0 else 0, 0, 1, 0),
        "buybacks": round(g("buybacks") or 0, 1),
        "share_chg": _clip(sh_chg, -0.05, 0.03, 0),
        "repay": _clip(net_repay / debt_prev if debt_prev else 0, 0, 0.15, 0),
        "min_cash": round((g("cash") or 0) * 0.5, 1),
        "rate": _clip((g("interest_expense") or 0) / ((debt_now + debt_prev) / 2) if debt_now + debt_prev else None,
                      0.02, 0.12, 0.05),
    }
    c1, c2, who = _consensus_growth(fin, consensus)
    d["consensus"] = {"g1": c1, "g2": c2, "who": who}
    st = stance.lower().split()[0].strip("/")
    d["selector"] = STANCES.get(st, 2)
    d["conservative"] = st in ("traditional", "conservative")
    if d["conservative"]:
        d["base_growth"] -= 0.01
    return d


def _write_live_data(wb, label, live: dict, fin: dict):
    ws = wb.create_sheet("Live_Data")
    ws.sheet_state = "hidden"
    ws.sheet_view.showGridLines = False
    f = lambda color=BLACK, bold=False: Font(name=FONT, size=10, color=color, bold=False)  # noqa: E731
    ws["A1"].value = None
    ws["A2"].value = ("LIVE DATA (historicals source: SEC EDGAR 10-K XBRL; prices & market data: Yahoo Finance). "
                      "Refreshed automatically by the pipeline.")
    ws["A2"].font = f()
    for key, (row, lab, fmt, _n) in SCALARS.items():
        ws[f"A{row}"].value, ws[f"A{row}"].font = lab, f()
        c = ws[f"B{row}"]
        c.value, c.font = live.get(key), f(BLUE)
        if fmt:
            c.number_format = fmt
    labels, periods = fin["labels"][-5:], fin["periods"][-5:]
    pad = 5 - len(labels)
    ws["A15"].value, ws["A15"].font = "($ millions unless noted)", f(bold=True)
    ws["A16"].value, ws["A16"].font = "Fiscal period end", f()
    for j, col in enumerate(YEAR_COLS):
        i = j - pad
        ws[f"{col}15"].value, ws[f"{col}15"].font = (labels[i] if i >= 0 else None), f(bold=True)
        ws[f"{col}16"].value, ws[f"{col}16"].font = (periods[i] if i >= 0 else None), f()
    for key, lab, _k, _c in LINE_ITEMS:
        r = item_row(key)
        ws[f"A{r}"].value, ws[f"A{r}"].font = lab, f()
        vals = fin["items"].get(key, [])[-5:]
        for j, col in enumerate(YEAR_COLS):
            i = j - pad
            v = vals[i] if 0 <= i < len(vals) else None
            ws[f"{col}{r}"].value, ws[f"{col}{r}"].font = v, f(BLUE)
            ws[f"{col}{r}"].number_format = NUM
        ws[f"G{r}"].value, ws[f"G{r}"].font = fin["concepts"].get(key, "n/a"), f()
    ws[f"A{MARKET_HEADER_ROW}"].value, ws[f"A{MARKET_HEADER_ROW}"].font = "Market data & cost of capital", f(bold=True)
    mk = live.get("market") or {}
    for key, (row, lab, fmt, _n) in MARKET.items():
        ws[f"A{row}"].value, ws[f"A{row}"].font = lab, f()
        ws[f"B{row}"].value, ws[f"B{row}"].font = mk.get(key), f(BLUE)
        ws[f"B{row}"].number_format = fmt
    ws.column_dimensions["A"].width = 40


def build(ticker: str, dest: Path, ctx: dict, stance: str = "Balanced") -> Path:
    live, fin = ctx["live"], ctx["fin"]
    label = dest.stem
    T = ticker.upper()
    d = _drivers(fin, stance, (live.get("market") or {}).get("revenue_growth_est"))
    y0 = int(fin["labels"][-1][2:])
    years = [f"FY{y0 - 2}A", f"FY{y0 - 1}A", f"FY{y0}A"] + [f"FY{y0 + i}E" for i in range(1, 6)]

    wb = Workbook()
    wb.remove(wb.active)
    IS = Sheet(wb, f"{T} Income Statement", label, f"{live['company']} ({T}) - Income Statement")
    BS = Sheet(wb, f"{T} Balance Sheet", label, f"{live['company']} ({T}) - Balance Sheet")
    CF = Sheet(wb, f"{T} Cash Flow Statement", label, f"{live['company']} ({T}) - Cash Flow Statement")
    SC = Sheet(wb, f"{T} Schedules", label, f"{live['company']} ({T}) - Supporting Schedules")
    RB = Sheet(wb, f"{T} Revenue Build", label, f"{live['company']} ({T}) - Revenue Build & Assumptions")
    WA = Sheet(wb, f"{T} WACC", label, f"{live['company']} ({T}) - Weighted Average Cost of Capital")
    DC = Sheet(wb, f"{T} DCF", label, f"{live['company']} ({T}) - Discounted Cash Flow")
    CO = Sheet(wb, f"{T} Comps", label, f"{live['company']} ({T}) - Comparable Companies")
    VS = Sheet(wb, f"{T} Target Price", label, f"{live['company']} ({T}) - Target Price: Valuation Blend & Scenarios")
    FR = Sheet(wb, f"{T} Financial Ratios", label, f"{live['company']} ({T}) - Financial Ratios")
    _write_live_data(wb, label, live, fin)
    for s in (IS, BS, CF, SC, RB, FR):
        s.header(3, years)
    DC.header(3, years)

    # --------------------------------------------------------- Revenue Build
    rb = RB.ref
    RB.put("B5", "Active scenario (1 = Bull, 2 = Base, 3 = Bear) - set it on the Scenarios tab")
    RB.put("D5", f"='{T} Scenarios'!$D$4", "0", note="Linked to the switch on the Scenarios tab")
    RB.put("B6", "Model stance")
    RB.put("D6", {1: "Bullish", 2: "Traditional / Conservative" if d["conservative"] else "Balanced / Base case",
                  3: "Bearish"}[d["selector"]])
    RB.section(8, "Revenue growth")
    tg0 = TG_BASE - (0.005 if d["conservative"] else 0)
    cg = d["consensus"]
    if cg["g1"] is not None:
        g1 = cg["g1"] - (0.01 if d["conservative"] else 0)
        g2 = (cg["g2"] if cg["g2"] is not None else g1 + (tg0 - g1) * 0.25) - (0.01 if d["conservative"] else 0)
        src = (f"Years 1-2: Wall Street consensus revenue growth ({cg['who']}, Yahoo Finance)"
               + ("" if cg["g2"] is not None else "; year 2 eased a quarter of the way toward long-run growth")
               + "; then fading toward long-run growth (40% of up to 15 points of premium left in year 5)")
    else:
        g1 = g2 = d["base_growth"]
        src = ("No consensus available - years 1-2: 2-year revenue CAGR from the 10-K (clipped to -5%/+12%); "
               "then fading toward long-run growth (40% of up to 15 points of premium left in year 5)")
    fade = growth_path(g1, g2, tg0)
    RB.line(9, "Bull case growth", {c: round(v + 0.03, 4) for c, v in zip(PROJ, fade)}, PCT)
    RB.line(10, "Base case growth", {c: round(v, 4) for c, v in zip(PROJ, fade)}, PCT, note=src)
    RB.line(11, "Bear case growth", {c: round(v - 0.03, 4) for c, v in zip(PROJ, fade)}, PCT)
    RB.line(12, "Selected revenue growth", {c: f"=CHOOSE($D$5,{c}9,{c}10,{c}11)" for c in PROJ}, PCT)
    RB.line(14, "Total Revenue", {**{c: f"={L('revenue', c)}" for c in HIST},
                                  **{c: f"={PREV[c]}14*(1+{c}12)" for c in PROJ}}, total=True)
    RB.line(15, "Revenue growth", {**{c: f"=IFERROR({c}14/{PREV[c]}14-1,0)" for c in HIST[1:]},
                                   **{c: f"={c}12" for c in PROJ}}, PCT)
    RB.put("B16", "Revenue is driven at the consolidated level: segment detail is not in standardized XBRL.")

    RB.section(18, "Operating drivers")
    cogs_rows = {"bull": d["cogs"] - 0.01, "base": d["cogs"], "bear": d["cogs"] + 0.01}
    if d["conservative"]:
        cogs_rows = {k: v + 0.005 for k, v in cogs_rows.items()}
    RB.line(19, "Cost of revenue % of revenue - bull", {c: round(max(0, cogs_rows["bull"]), 4) for c in PROJ}, PCT)
    RB.line(20, "Cost of revenue % of revenue - base", {c: round(cogs_rows["base"], 4) for c in PROJ}, PCT,
            note="3-year median from the 10-K")
    RB.line(21, "Cost of revenue % of revenue - bear", {c: round(cogs_rows["bear"], 4) for c in PROJ}, PCT)
    RB.line(22, "Selected cost of revenue % of revenue",
            {**{c: f"=IFERROR({IS.ref(c + '7')}/{IS.ref(c + '5')},0)" for c in HIST},
             **{c: f"=CHOOSE($D$5,{c}19,{c}20,{c}21)" for c in PROJ}}, PCT)
    drivers = [
        (23, "Operating expenses (incl. D&A) % of revenue", d["opex"], PCT, "3-year median from the 10-K"),
        (24, "D&A % of beginning PP&E" if d["ppe_mode"] else "D&A % of revenue", d["da_rate"], PCT,
         "Latest 10-K D&A over prior-year net PP&E" if d["ppe_mode"] else "PP&E not tagged: D&A tied to revenue"),
        (25, "Capital expenditures % of revenue", d["capex"], PCT, "3-year median from the 10-K"),
        (26, "Other current assets % of revenue", d["oca"], PCT, "Latest 10-K"),
        (27, "Current liabilities (excl. debt) % of revenue", d["ocl"], PCT, "Latest 10-K"),
        (28, "Tax rate", d["tax"], PCT, "Latest 10-K effective rate (clipped 0-35%)"),
        (29, "Noncontrolling interest share of net income", d["nci"], PCT, "Latest 10-K"),
        (30, "Dividend payout (% of net income to common)", d["payout"], PCT, "Latest 10-K"),
        (31, "Share repurchases", d["buybacks"], NUM, "Held flat at the latest 10-K level"),
        (32, "Diluted share count change", d["share_chg"], PCT, "2-year trend from the 10-K"),
        (33, "Mandatory debt repayment (% of beginning term debt)", d["repay"], PCT, "Latest 10-K net repayment"),
        (34, "Minimum cash balance", d["min_cash"], NUM, "50% of latest 10-K cash"),
        (35, "Interest rate on term debt", d["rate"], PCT, "Latest 10-K interest / average debt"),
        (36, "Interest rate on revolver", round(d["rate"] + 0.005, 4), PCT, "Term debt rate + 50 bp"),
    ]
    for row, lab, v, fmt, note in drivers:
        RB.line(row, lab, {c: round(v, 4) if fmt == PCT else v for c in PROJ}, fmt, note=note)
    for row, num, den in ((23, "10", "5"), (28, "19", "18")):
        for c in HIST:
            RB.put(f"{c}{row}", f"=IFERROR({IS.ref(c + num)}/{IS.ref(c + den)},0)", PCT)
    for c in HIST:
        RB.put(f"{c}25", f"=IFERROR(-{CF.ref(c + '12')}/{IS.ref(c + '5')},0)", PCT)
    RB.line(37, "Interest rate on cash (10Y Treasury, live)", {c: f"={LM('risk_free')}" for c in PROJ}, PCT)
    RB.section(39, "Terminal growth rate")
    RB.line(40, "Bull", {"D": round(tg0 + 0.005, 4)}, PCT)
    RB.line(41, "Base", {"D": round(tg0, 4)}, PCT, note="Long-run nominal growth (roughly inflation + real GDP)")
    RB.line(42, "Bear", {"D": round(tg0 - 0.005, 4)}, PCT)
    RB.line(43, "Selected terminal growth rate", {"D": "=CHOOSE($D$5,D40,D41,D42)"}, PCT)
    RB.line(44, "Exit multiple vs. current EV/EBITDA: bull / base / bear", {"D": 1.1, "E": 1.0, "F": 0.9}, '0.00"x"')
    RB.line(45, "Selected exit multiple factor", {"D": "=CHOOSE($D$5,D44,E44,F44)"}, '0.00"x"')
    RB.put("B47", f"Stance note: {RB.ws['D6'].value}. Bull = base growth +3 pts and cost of revenue -1 pt, "
                  "terminal growth 3.0%, exit multiple +10%; bear = growth -3 pts, cost of revenue +1 pt, terminal growth 2.0%, "
                  "exit multiple -10%."
                  + (" Conservative: base growth -1 pt, cost of revenue +0.5 pt, terminal 2.0%." if d["conservative"]
                     else ""))
    RB.put("B48", "Historicals source: SEC EDGAR 10-K XBRL company facts (hidden Live_Data tab).")

    # --------------------------------------------------------- Income Statement
    IS.line(5, "Total Revenue", {c: f"={rb(c + '14')}" for c in ALL}, total=True)
    IS.line(6, "Revenue growth", {c: f"=IFERROR({c}5/{PREV[c]}5-1,0)" for c in ALL[1:]}, PCT)
    IS.line(7, "Cost of revenue", {**{c: f"={L('cogs', c)}" for c in HIST},
                                   **{c: f"={c}5*{rb(c + '22')}" for c in PROJ}})
    IS.line(8, "Gross Profit", {c: f"={c}5-{c}7" for c in ALL}, total=True)
    IS.line(9, "Gross margin", {c: f"=IFERROR({c}8/{c}5,0)" for c in ALL}, PCT)
    IS.line(10, "Operating expenses (incl. D&A)", {**{c: f"={c}8-{L('operating_income', c)}" for c in HIST},
                                                   **{c: f"={c}5*{rb(c + '23')}" for c in PROJ}})
    IS.line(11, "Operating Income (EBIT)", {c: f"={c}8-{c}10" for c in ALL}, total=True)
    IS.line(12, "EBIT margin", {c: f"=IFERROR({c}11/{c}5,0)" for c in ALL}, PCT)
    IS.line(13, "Depreciation & amortization (memo)", {**{c: f"={L('d_and_a', c)}" for c in HIST},
                                                       **{c: f"={SC.ref(c + '14')}" for c in PROJ}})
    IS.line(14, "EBITDA", {c: f"={c}11+{c}13" for c in ALL}, total=True)
    IS.line(15, "EBITDA margin", {c: f"=IFERROR({c}14/{c}5,0)" for c in ALL}, PCT)
    IS.line(16, "Interest expense", {**{c: f"={L('interest_expense', c)}" for c in HIST},
                                     **{c: f"={SC.ref(c + '48')}" for c in PROJ}})
    IS.line(17, "Interest income & other, net", {**{c: f"={L('pretax_income', c)}-({c}11-{c}16)" for c in HIST},
                                                 **{c: f"={SC.ref(c + '49')}" for c in PROJ}})
    IS.line(18, "Pre-Tax Income", {c: f"={c}11-{c}16+{c}17" for c in ALL}, total=True)
    IS.line(19, "Income tax expense", {**{c: f"={L('income_tax', c)}" for c in HIST},
                                       **{c: f"={c}18*{rb(c + '28')}" for c in PROJ}})
    IS.line(20, "Effective tax rate", {c: f"=IFERROR({c}19/{c}18,0)" for c in ALL}, PCT)
    IS.line(21, "Net Income (consolidated)", {c: f"={c}18-{c}19" for c in ALL}, total=True)
    IS.line(22, "Less: net income attributable to noncontrolling interests",
            {**{c: f"={c}21-{L('net_income', c)}" for c in HIST}, **{c: f"={c}21*{rb(c + '29')}" for c in PROJ}})
    IS.line(23, "Net Income to Common", {c: f"={c}21-{c}22" for c in ALL}, total=True)
    IS.line(24, "Diluted shares outstanding (mm)", {**{c: f"={L('shares_diluted', c)}" for c in HIST},
                                                    **{c: f"={PREV[c]}24*(1+{rb(c + '32')})" for c in PROJ}}, '#,##0.0')
    IS.line(25, "Diluted EPS", {c: f"=IFERROR({c}23/{c}24,0)" for c in ALL}, PS)

    # --------------------------------------------------------- Balance Sheet
    BS.section(4, "Assets")
    BS.line(5, "Cash & equivalents", {**{c: f"={L('cash', c)}" for c in HIST}, **{c: f"={SC.ref(c + '43')}" for c in PROJ}})
    BS.line(6, "Other current assets", {**{c: f"={L('current_assets', c)}-{L('cash', c)}" for c in HIST},
                                        **{c: f"={IS.ref(c + '5')}*{rb(c + '26')}" for c in PROJ}})
    BS.line(7, "Total Current Assets", {c: f"={c}5+{c}6" for c in ALL}, total=True)
    BS.line(8, "PP&E, net", {**{c: f"={L('ppe_net', c)}" for c in HIST}, **{c: f"={SC.ref(c + '9')}" for c in PROJ}})
    BS.line(9, "Other non-current assets",
            {**{c: f"={L('total_assets', c)}-{L('current_assets', c)}-{L('ppe_net', c)}" for c in HIST},
             **{c: f"={SC.ref(c + '20')}" for c in PROJ}})
    BS.line(10, "Total Assets", {c: f"={c}7+{c}8+{c}9" for c in ALL}, total=True)
    BS.section(11, "Liabilities & equity")
    BS.line(12, "Current liabilities (excl. debt)",
            {**{c: f"={L('current_liabilities', c)}-{L('short_term_debt', c)}" for c in HIST},
             **{c: f"={IS.ref(c + '5')}*{rb(c + '27')}" for c in PROJ}})
    BS.line(13, "Revolver", {**{c: 0 for c in HIST}, **{c: f"={SC.ref(c + '42')}" for c in PROJ}})
    BS.line(14, "Term debt (incl. current portion)",
            {**{c: f"={L('short_term_debt', c)}+{L('long_term_debt', c)}" for c in HIST},
             **{c: f"={SC.ref(c + '34')}" for c in PROJ}})
    BS.line(15, "Other non-current liabilities",
            {**{c: f"={L('total_liabilities', c)}-{L('current_liabilities', c)}-{L('long_term_debt', c)}" for c in HIST},
             **{c: f"={PREV[c]}15" for c in PROJ}})
    BS.line(16, "Total Liabilities", {c: f"=SUM({c}12:{c}15)" for c in ALL}, total=True)
    BS.line(18, "Total Equity (incl. noncontrolling interests)",
            {**{c: f"={L('total_assets', c)}-{L('total_liabilities', c)}" for c in HIST},
             **{c: f"={SC.ref(c + '27')}" for c in PROJ}}, total=True)
    BS.line(19, "Total Liabilities & Equity", {c: f"={c}16+{c}18" for c in ALL}, total=True)
    BS.line(21, "Balance check (total assets - total liabilities & equity)", {c: f"=ROUND({c}10-{c}19,3)" for c in ALL})

    # --------------------------------------------------------- Cash Flow
    def chg(sheet, row, c, live_expr):
        """change vs prior year; first historical column reaches back into Live_Data column C"""
        if c == "D":
            return live_expr
        return f"{sheet.ref(c + row)}-{sheet.ref(PREV[c] + row)}"

    CF.section(4, "Operating activities")
    CF.line(5, "Net income (consolidated)", {c: f"={IS.ref(c + '21')}" for c in ALL})
    CF.line(6, "Depreciation & amortization", {c: f"={IS.ref(c + '13')}" for c in ALL})
    CF.line(7, "(Increase) / decrease in other current assets", {c: "=-(" + chg(
        BS, "6", c, f"({L('current_assets', 'D')}-{L('cash', 'D')})-({L('current_assets', 'C')}-{L('cash', 'C')})") + ")"
        for c in ALL})
    CF.line(8, "Increase / (decrease) in current liabilities", {c: "=" + chg(
        BS, "12", c, f"({L('current_liabilities', 'D')}-{L('short_term_debt', 'D')})-"
                     f"({L('current_liabilities', 'C')}-{L('short_term_debt', 'C')})") for c in ALL})
    CF.line(9, "Other operating items (historical: reconciles to reported CFO)",
            {**{c: f"={L('cfo', c)}-SUM({c}5:{c}8)" for c in HIST}, **{c: 0 for c in PROJ}})
    CF.line(10, "Net Cash from Operating Activities", {c: f"=SUM({c}5:{c}9)" for c in ALL}, total=True)
    CF.section(11, "Investing activities")
    CF.line(12, "Capital expenditures", {**{c: f"=-{L('capex', c)}" for c in HIST},
                                         **{c: f"=-{SC.ref(c + '7')}" for c in PROJ}})
    CF.line(13, "Other investing", {**{c: f"={L('cfi', c)}-{c}12" for c in HIST},
                                    **{c: f"=-{SC.ref(c + '19')}" for c in PROJ}})
    CF.line(14, "Net Cash from Investing Activities", {c: f"={c}12+{c}13" for c in ALL}, total=True)
    CF.section(15, "Financing activities")
    CF.line(16, "Debt issued", {**{c: f"={L('debt_issued', c)}" for c in HIST}, **{c: 0 for c in PROJ}})
    CF.line(17, "Debt repaid", {**{c: f"=-{L('debt_repaid', c)}" for c in HIST},
                                **{c: f"=-{SC.ref(c + '33')}" for c in PROJ}})
    CF.line(18, "Revolver draw / (repayment)", {**{c: 0 for c in HIST}, **{c: f"={SC.ref(c + '41')}" for c in PROJ}})
    CF.line(19, "Dividends paid", {**{c: f"=-{L('dividends', c)}" for c in HIST},
                                   **{c: f"=-{SC.ref(c + '24')}" for c in PROJ}})
    CF.line(20, "Share repurchases", {**{c: f"=-{L('buybacks', c)}" for c in HIST},
                                      **{c: f"=-{SC.ref(c + '25')}" for c in PROJ}})
    CF.line(21, "Distributions to noncontrolling interests", {**{c: 0 for c in HIST},
                                                               **{c: f"=-{SC.ref(c + '26')}" for c in PROJ}})
    CF.line(22, "Other financing (historical: reconciles to reported CFF)",
            {**{c: f"={L('cff', c)}-SUM({c}16:{c}21)" for c in HIST}, **{c: 0 for c in PROJ}})
    CF.line(23, "Net Cash from Financing Activities", {c: f"=SUM({c}16:{c}22)" for c in ALL}, total=True)
    CF.line(25, "Net Change in Cash", {c: f"={c}10+{c}14+{c}23" for c in ALL}, total=True)
    CF.line(26, "Beginning cash", {c: (f"={L('cash', 'C')}" if c == "D" else f"={BS.ref(PREV[c] + '5')}") for c in ALL})
    CF.line(27, "Ending Cash", {c: f"={c}26+{c}25" for c in ALL}, total=True)
    CF.line(28, "Memo: cash per balance sheet", {c: f"={BS.ref(c + '5')}" for c in ALL})
    CF.line(29, "Memo: difference (historical restricted cash / FX only)", {c: f"={c}27-{c}28" for c in ALL})

    # --------------------------------------------------------- Schedules
    SC.section(4, "PP&E roll-forward")
    SC.line(6, "Beginning PP&E, net", {c: (f"={BS.ref('F8')}" if c == "G" else f"={PREV[c]}9") for c in PROJ})
    SC.line(7, "Plus: capital expenditures", {c: f"={IS.ref(c + '5')}*{rb(c + '25')}" for c in PROJ})
    SC.line(8, "Less: depreciation & amortization", {c: f"=-{c}14" for c in PROJ})
    SC.line(9, "Ending PP&E, net", {"F": f"={BS.ref('F8')}", **{c: f"=SUM({c}6:{c}8)" for c in PROJ}}, total=True)
    SC.section(11, "D&A schedule")
    SC.line(12, "D&A rate", {c: f"={rb(c + '24')}" for c in PROJ}, PCT)
    SC.line(13, "Beginning PP&E, net" if d["ppe_mode"] else "Revenue",
            {c: (f"={c}6" if d["ppe_mode"] else f"={IS.ref(c + '5')}") for c in PROJ})
    SC.line(14, "Depreciation & amortization", {c: f"={c}12*{c}13" for c in PROJ})
    SC.section(16, "Other non-current assets roll-forward")
    SC.line(17, "Other non-current assets % of revenue (latest 10-K)",
            {"F": f"=IFERROR({BS.ref('F9')}/{IS.ref('F5')},0)"}, PCT)
    SC.line(18, "Beginning other non-current assets", {c: (f"={BS.ref('F9')}" if c == "G" else f"={PREV[c]}20")
                                                      for c in PROJ})
    SC.line(19, "Plus: additions (held at % of incremental revenue)",
            {c: f"=({IS.ref(c + '5')}-{IS.ref(PREV[c] + '5')})*$F$17" for c in PROJ})
    SC.line(20, "Ending other non-current assets", {"F": f"={BS.ref('F9')}", **{c: f"={c}18+{c}19" for c in PROJ}},
            total=True)
    SC.section(22, "Retained earnings / total equity roll-forward")
    SC.line(23, "Beginning total equity", {c: (f"={BS.ref('F18')}" if c == "G" else f"={PREV[c]}27") for c in PROJ})
    SC.line(24, "Dividends to common", {c: f"=MAX(0,{IS.ref(c + '23')}*{rb(c + '30')})" for c in PROJ})
    SC.line(25, "Share repurchases", {c: f"={rb(c + '31')}" for c in PROJ})
    SC.line(26, "Distributions to noncontrolling interests", {c: f"=MAX(0,{IS.ref(c + '22')})" for c in PROJ})
    SC.line(27, "Ending total equity", {"F": f"={BS.ref('F18')}", **{
        c: f"={c}23+{IS.ref(c + '21')}-{c}24-{c}25-{c}26" for c in PROJ}}, total=True)
    SC.section(31, "Debt schedule & revolver cash sweep")
    SC.line(32, "Beginning term debt", {c: (f"={BS.ref('F14')}" if c == "G" else f"={PREV[c]}34") for c in PROJ})
    SC.line(33, "Mandatory term debt repayment", {c: f"={c}32*{rb(c + '33')}" for c in PROJ})
    SC.line(34, "Ending term debt", {"F": f"={BS.ref('F14')}", **{c: f"={c}32-{c}33" for c in PROJ}}, total=True)
    SC.line(35, "Beginning cash", {c: (f"={BS.ref('F5')}" if c == "G" else f"={PREV[c]}43") for c in PROJ})
    SC.line(36, "Plus: cash from operating and investing activities",
            {c: f"={CF.ref(c + '10')}+{CF.ref(c + '14')}" for c in PROJ})
    SC.line(37, "Less: mandatory repayment, dividends, buybacks, NCI distributions",
            {c: f"=-({c}33+{c}24+{c}25+{c}26)" for c in PROJ})
    SC.line(38, "Cash Available Before Revolver", {c: f"=SUM({c}35:{c}37)" for c in PROJ}, total=True)
    SC.line(39, "Minimum cash balance", {c: f"={rb(c + '34')}" for c in PROJ})
    SC.line(40, "Beginning revolver", {c: (f"={BS.ref('F13')}" if c == "G" else f"={PREV[c]}42") for c in PROJ})
    SC.line(41, "Revolver draw / (repayment)", {c: f"=MAX({c}39-{c}38,-{c}40)" for c in PROJ})
    SC.line(42, "Ending revolver", {"F": f"={BS.ref('F13')}", **{c: f"={c}40+{c}41" for c in PROJ}}, total=True)
    SC.line(43, "Ending Cash", {"F": f"={BS.ref('F5')}", **{c: f"={c}38+{c}41" for c in PROJ}}, total=True)
    SC.section(45, "Interest expense / income (on beginning balances, no circularity)")
    SC.line(46, "Interest on term debt", {c: f"={c}32*{rb(c + '35')}" for c in PROJ})
    SC.line(47, "Interest on revolver", {c: f"={c}40*{rb(c + '36')}" for c in PROJ})
    SC.line(48, "Total Interest Expense", {c: f"={c}46+{c}47" for c in PROJ}, total=True)
    SC.line(49, "Interest income on cash", {c: f"={c}35*{rb(c + '37')}" for c in PROJ})

    # --------------------------------------------------------- WACC
    WA.section(4, "Cost of equity (CAPM)")
    WA.line(5, "Risk-free rate (10Y Treasury, live)", {"D": f"={LM('risk_free')}"}, PCT)
    WA.line(6, "Adjusted beta (0.67 x raw beta + 0.33, kept within 0.6-2.0)",
            {"D": f"=MIN(2,MAX(0.6,0.67*{LM('beta')}+0.33))"}, '0.00',
            note=f"Raw beta {(live.get('market') or {}).get('beta') or 1:.2f} (Yahoo Finance, 5Y monthly). Blume adjustment, "
                 "as Bloomberg's 'adjusted beta': betas drift toward 1 over time")
    WA.line(7, "Equity risk premium", {"D": f"={LM('erp')}"}, PCT)
    WA.line(8, "Beta x equity risk premium", {"D": "=D6*D7"}, PCT)
    WA.line(9, "Cost of equity", {"D": "=D5+D8"}, PCT)
    WA.section(10, "Cost of debt")
    WA.line(11, "Pre-tax cost of debt (10-K interest / debt)", {"D": f"={LM('pre_tax_cost_of_debt')}"}, PCT)
    WA.line(12, "Tax rate", {"D": f"={LM('tax_rate')}"}, PCT)
    WA.line(13, "After-tax cost of debt", {"D": "=D11*(1-D12)"}, PCT)
    WA.section(14, "Capital structure")
    WA.line(15, "Market value of equity", {"D": "=Live_Data!$B$9"})
    WA.line(16, "Total debt (latest 10-K)", {"D": f"={BS.ref('F13')}+{BS.ref('F14')}"})
    WA.line(17, "Total Capital", {"D": "=D15+D16"}, total=True)
    WA.line(18, "Weight of equity", {"D": "=IFERROR(D15/D17,1)"}, PCT)
    WA.line(19, "Weight of debt", {"D": "=IFERROR(D16/D17,0)"}, PCT)
    WA.line(21, "Weighted cost of equity", {"D": "=D18*D9"}, PCT)
    WA.line(22, "Weighted cost of debt", {"D": "=D19*D13"}, PCT)
    WA.line(23, "WACC", {"D": "=D21+D22"}, PCT)

    # --------------------------------------------------------- DCF
    DC.line(5, "EBIT", {c: f"={IS.ref(c + '11')}" for c in PROJ})
    DC.line(6, "Tax rate", {c: f"={rb(c + '28')}" for c in PROJ}, PCT)
    DC.line(7, "NOPAT (EBIT x (1 - tax rate))", {c: f"={c}5*(1-{c}6)" for c in PROJ})
    DC.line(8, "Plus: depreciation & amortization", {c: f"={IS.ref(c + '13')}" for c in PROJ})
    DC.line(9, "Less: capital expenditures", {c: f"={CF.ref(c + '12')}" for c in PROJ})
    DC.line(10, "Less: increase in net working capital", {c: f"={CF.ref(c + '7')}+{CF.ref(c + '8')}" for c in PROJ})
    DC.line(11, "Unlevered Free Cash Flow", {c: f"={c}7+{c}8+{c}9+{c}10" for c in PROJ}, total=True)
    DC.line(13, "Discount period (years, mid-year convention)", {c: (0.5 if i == 0 else f"={PROJ[i - 1]}13+1") for i, c in enumerate(PROJ)}, '0.0')
    DC.line(14, "WACC", {c: f"={WA.ref('$D$23')}" for c in PROJ}, PCT)
    DC.line(15, "Discount factor", {c: f"=1/(1+{c}14)^{c}13" for c in PROJ}, '0.0000')
    DC.line(16, "PV of unlevered free cash flow", {c: f"={c}11*{c}15" for c in PROJ})
    FADE = ["L", "M", "N", "O", "P"]
    for i, c in enumerate(FADE):
        DC.put(f"{c}3", f"FY{y0 + 6 + i}E")
        DC.ws[f"{c}3"].alignment = Alignment(horizontal="right")
        DC.ws.column_dimensions[c].width = 12
    banner(DC.ws, 3, last="P", fill=NAVY2)
    DC.put("L4", "Years 6-10: cash flow grows at a rate fading to terminal growth")
    DC.line(12, "Free cash flow growth (years 6-10 fade to terminal growth)",
            {c: f"={rb('$K$12')}+($D$19-{rb('$K$12')})*{i + 1}/5" for i, c in enumerate(FADE)}, PCT)
    for i, c in enumerate(FADE):
        prev = "K" if i == 0 else FADE[i - 1]
        DC.put(f"{c}11", f"={prev}11*(1+{c}12)", TOT, bold=True)
        DC.put(f"{c}13", f"={prev}13+1", "0.0")
        DC.put(f"{c}14", f"={WA.ref('$D$23')}", PCT)
        DC.put(f"{c}15", f"=1/(1+{c}14)^{c}13", "0.0000")
        DC.put(f"{c}16", f"={c}11*{c}15", NUM)
    DC.line(17, "Sum of PV of UFCF, years 6-10 (fade)", {"D": "=SUM(L16:P16)"}, total=True)
    DC.line(18, "Sum of PV of UFCF, years 1-5", {"D": "=SUM(G16:K16)"}, total=True)
    DC.line(19, "Terminal growth rate (selected scenario)", {"D": f"={rb('$D$43')}"}, PCT)
    DC.line(20, "Terminal value (perpetuity growth, after year 10)", {"D": "=P11*(1+D19)/(P14-D19)"})
    DC.line(21, "PV of terminal value (discounted from the end of year 10)", {"D": "=D20/(1+P14)^(P13+0.5)"})
    DC.line(22, "Enterprise Value", {"D": "=D18+D17+D21"}, total=True)
    DC.line(23, "Less: total debt incl. revolver (latest 10-K)", {"D": f"=-({BS.ref('F13')}+{BS.ref('F14')})"})
    DC.line(24, "Plus: cash and equity-method / long-term investments (latest 10-K)",
            {"D": f"={BS.ref('F5')}+{L('equity_investments', 'F')}"})
    DC.line(25, "Equity Value (incl. noncontrolling interests)", {"D": "=D22+D23+D24"}, total=True)
    DC.line(26, "Less: noncontrolling interests' share", {"D": f"=-D25*{rb('G29')}"})
    DC.line(27, "Equity Value to Common", {"D": "=D25+D26"}, total=True)
    DC.line(28, "Shares outstanding (mm, latest cover page)", {"D": "=Live_Data!$B$8"}, '#,##0.0')
    DC.line(29, "Target Price (implied value per share)", {"D": "=IFERROR(D27/D28,0)"}, PS)
    DC.line(30, "Current share price", {"D": "=Live_Data!$B$6"}, PS)
    DC.line(31, "Implied upside / (downside)", {"D": "=IFERROR(D29/D30-1,0)"}, PCT)
    DC.line(32, "PV of terminal value as % of enterprise value", {"D": "=IFERROR(D21/D22,0)"}, PCT)
    DC.line(33, "Implied terminal EV / EBITDA (year-10 EBITDA grown with cash flow)",
            {"D": f"=IFERROR(D20/({IS.ref('K14')}*P11/K11),0)"}, MULT)

    DC.section(35, "Sensitivity - implied value per share: WACC (rows) vs. terminal growth (columns)")
    DC.put("C36", "WACC \\ g")
    steps = [-0.01, -0.005, 0, 0.005, 0.01]
    gcols = ["D", "E", "F", "G", "H"]
    for gc, s in zip(gcols, steps):
        DC.put(f"{gc}36", f"=$D$19+({s})" if s else "=$D$19", PCT)
    for i, s in enumerate(steps):
        r = 37 + i
        DC.put(f"C{r}", f"=$K$14+({s})" if s else "=$K$14", PCT)
        for gc in gcols:
            w, g = f"$C{r}", f"{gc}$36"
            pv = "+".join(f"${c}$11/(1+{w})^${c}$13" for c in PROJ + FADE)
            tv = f"($P$11*(1+{g})/({w}-{g}))/(1+{w})^($P$13+0.5)"
            DC.put(f"{gc}{r}", f"=IFERROR(({pv}+{tv}+$D$23+$D$24)*(1+$D$26/$D$25)/$D$28,0)", PS)

    DC.section(44, "Terminal value - exit multiple method")
    DC.line(45, "Current EV / EBITDA (market, latest FY)",
            {"D": f"=IFERROR((Live_Data!$B$9+{BS.ref('F13')}+{BS.ref('F14')}-{BS.ref('F5')})/{IS.ref('F14')},0)"}, MULT)
    DC.line(46, f"Exit multiple (current, bounded 4x-{EXIT_CAP}x, scenario factor applied)",
            {"D": f"=MIN({EXIT_CAP},MAX(4,D45))*{rb('$D$45')}"}, MULT)
    DC.line(47, "Final-year EBITDA", {"D": f"={IS.ref('K14')}"})
    DC.line(48, "Terminal value (exit multiple)", {"D": "=D46*D47"})
    DC.line(49, "PV of terminal value (discounted from the end of year 5)", {"D": "=D48/(1+K14)^(K13+0.5)"})
    DC.line(50, "Enterprise Value (exit multiple)", {"D": "=D18+D49"}, total=True)
    DC.line(51, "Equity Value to Common (exit multiple)", {"D": "=(D50+D23+D24)*(1+D26/D25)"}, total=True)
    DC.line(52, "Exit-multiple value per share", {"D": "=IFERROR(MAX(0,D51/D28),0)"}, PS)
    DC.line(53, "Implied perpetual growth in exit terminal value", {"D": "=IFERROR((D48*K14-K11)/(D48+K11),0)"}, PCT)

    # --------------------------------------------------------- Financial Ratios
    i_, b_ = IS.ref, BS.ref
    ratio_rows = [
        ("Gross margin", lambda c: f"={i_(c + '9')}", PCT),
        ("EBITDA margin", lambda c: f"={i_(c + '15')}", PCT),
        ("EBIT margin", lambda c: f"={i_(c + '12')}", PCT),
        ("Net margin (to common)", lambda c: f"=IFERROR({i_(c + '23')}/{i_(c + '5')},0)", PCT),
        ("Return on equity", lambda c: f"=IFERROR({i_(c + '21')}/{b_(c + '18')},0)", PCT),
        ("Return on assets", lambda c: f"=IFERROR({i_(c + '21')}/{b_(c + '10')},0)", PCT),
        ("Current ratio", lambda c: f"=IFERROR({b_(c + '7')}/{b_(c + '12')},0)", MULT),
        ("Debt / equity", lambda c: f"=IFERROR(({b_(c + '13')}+{b_(c + '14')})/{b_(c + '18')},0)", MULT),
        ("Net debt / EBITDA", lambda c: f"=IFERROR(({b_(c + '13')}+{b_(c + '14')}-{b_(c + '5')})/{i_(c + '14')},0)", MULT),
        ("Interest coverage (EBIT / interest)", lambda c: f"=IFERROR({i_(c + '11')}/{i_(c + '16')},0)", MULT),
        ("Revenue growth", lambda c: f"={i_(c + '6')}", PCT),
        ("Diluted EPS", lambda c: f"={i_(c + '25')}", PS),
        ("P / E at current price", lambda c: f"=IFERROR(Live_Data!$B$6/{i_(c + '25')},0)", MULT),
        ("EV / EBITDA at current price", lambda c: f"=IFERROR((Live_Data!$B$9+{b_(c + '13')}+{b_(c + '14')}-"
                                                   f"{b_(c + '5')})/{i_(c + '14')},0)", MULT),
    ]
    for k, (lab, fn, fmt) in enumerate(ratio_rows):
        FR.line(5 + k, lab, {c: fn(c) for c in (ALL if lab != "Revenue growth" else ALL[1:])}, fmt)

    # --------------------------------------------------------- Comps
    peers = [p for p in (ctx.get("peers") or []) if p.get("price") and p.get("shares")]
    for col, w in zip("DEFGHIJKLMN", (10, 11, 12, 12, 12, 12, 10, 11, 10, 11, 10)):
        CO.ws.column_dimensions[col].width = w
    CO.ws.column_dimensions["C"].width = 9
    heads = ["Ticker", "Price", "Shares (mm)", "Market cap", "Net debt", "Enterprise value", "EBITDA (10-K)",
             "Diluted EPS", "EV / EBITDA", "P / E", "Forward EPS (consensus)", "Forward P / E"]
    CO.put("B3", "Company ($ in millions, except per-share data)", bold=True)
    for col, h in zip("CDEFGHIJKLMN", heads):
        CO.put(f"{col}3", h, bold=True)
        CO.ws[f"{col}3"].alignment = Alignment(horizontal="right", wrap_text=True)
    first = 5
    for i, p in enumerate(peers):
        r = first + i
        CO.put(f"B{r}", p.get("name", p["ticker"])[:40])
        CO.put(f"C{r}", p["ticker"])
        CO.put(f"D{r}", round(p["price"], 2), PS, note="Close from Yahoo Finance at generation")
        CO.put(f"E{r}", round(p["shares"], 2), '#,##0.0', note="SEC 10-K / 10-Q cover page")
        CO.put(f"F{r}", f"=D{r}*E{r}")
        CO.put(f"G{r}", round(p.get("net_debt") or 0, 1), note="SEC 10-K: total debt less cash")
        CO.put(f"H{r}", f"=F{r}+G{r}")
        CO.put(f"I{r}", round(p.get("ebitda") or 0, 1), note="SEC 10-K: operating income + D&A")
        CO.put(f"J{r}", round(p.get("eps") or 0, 2), PS, note="SEC 10-K diluted EPS")
        CO.put(f"K{r}", f'=IF(I{r}>0,H{r}/I{r},"")', MULT)
        CO.put(f"L{r}", f'=IF(J{r}>0,D{r}/J{r},"")', MULT)
        CO.put(f"M{r}", round(p.get("forward_eps") or 0, 2), PS, note="Yahoo Finance consensus EPS, next fiscal year")
        CO.put(f"N{r}", f'=IF(M{r}>0,D{r}/M{r},"")', MULT)
        for col in "FH":
            CO.ws[f"{col}{r}"].number_format = NUM
    last = first + max(len(peers), 1) - 1
    rm = last + 2
    CO.put(f"B{rm}", "Peer median")
    CO.put(f"K{rm}", f'=IFERROR(MEDIAN(K{first}:K{last}),0)', MULT)
    CO.put(f"L{rm}", f'=IFERROR(MEDIAN(L{first}:L{last}),0)', MULT)
    CO.put(f"N{rm}", f'=IFERROR(MEDIAN(N{first}:N{last}),0)', MULT)
    rs = rm + 1
    CO.put(f"B{rs}", f"{live['company']} ({T}) at current price")
    CO.put(f"K{rs}", f"=IFERROR((Live_Data!$B$9+{BS.ref('F13')}+{BS.ref('F14')}-{BS.ref('F5')})/{IS.ref('F14')},0)", MULT)
    CO.put(f"L{rs}", f"=IFERROR(Live_Data!$B$6/{IS.ref('F25')},0)", MULT)
    fwd = live.get("forward_eps")
    CO.put(f"M{rs}", round(fwd, 2) if fwd else 0, PS, note="Yahoo Finance consensus EPS, next fiscal year")
    CO.put(f"N{rs}", f'=IF(M{rs}>0,Live_Data!$B$6/M{rs},"")', MULT)
    r0 = rs + 2
    CO.section(r0, "Comps-implied value (peer median EV / EBITDA and forward P / E)")
    CO.line(r0 + 1, f"Peer median EV / EBITDA (bounded 4x-{EXIT_CAP}x)", {"D": f"=MIN({EXIT_CAP},MAX(4,K{rm}))"}, MULT)
    CO.line(r0 + 2, "EBITDA, latest fiscal year", {"D": f"={IS.ref('F14')}"})
    CO.line(r0 + 3, "Implied enterprise value", {"D": f"=D{r0 + 1}*D{r0 + 2}"})
    CO.line(r0 + 4, "Less: total debt", {"D": f"=-({BS.ref('F13')}+{BS.ref('F14')})"})
    CO.line(r0 + 5, "Plus: cash", {"D": f"={BS.ref('F5')}"})
    CO.line(r0 + 6, "Implied Equity Value", {"D": f"=SUM(D{r0 + 3}:D{r0 + 5})"}, total=True)
    CO.line(r0 + 7, "Less: noncontrolling interests' share", {"D": f"=-D{r0 + 6}*{rb('G29')}"})
    CO.line(r0 + 8, "Implied Equity Value to Common", {"D": f"=D{r0 + 6}+D{r0 + 7}"}, total=True)
    CO.line(r0 + 9, "Shares outstanding (mm)", {"D": "=Live_Data!$B$8"}, '#,##0.0')
    CO.line(r0 + 10, "Value per share - peer median EV / EBITDA (latest FY)", {"D": f"=IFERROR(MAX(0,D{r0 + 8}/D{r0 + 9}),0)"}, PS)
    CO.line(r0 + 11, "Value per share - peer median forward P / E x consensus forward EPS",
            {"D": f'=IF(AND(N{rm}>0,M{rs}>0),N{rm}*M{rs},0)'}, PS,
            note="Forward multiples price next year's earnings, as most analysts do for growing companies")
    CO.line(r0 + 12, "Comps-implied value per share (average of the two)",
            {"D": f"=IF(AND(D{r0 + 10}>0,D{r0 + 11}>0),(D{r0 + 10}+D{r0 + 11})/2,MAX(D{r0 + 10},D{r0 + 11}))"}, PS, total=True)
    CO.put(f"B{r0 + 14}", f"Peers: {len(peers)} NYSE/Nasdaq companies matched on Yahoo Finance industry first, then SEC industry "
                          "code (" + "; ".join(f"{p['ticker']}: {p.get('match') or 'same SEC industry code'}" for p in peers)
                          + "). Inputs are hardcoded at generation (blue).")
    comps_ref = CO.ref(f"$D${r0 + 12}")

    # --------------------------------------------------------- Valuation Summary
    VS.section(4, "Blended price target")
    VS.line(5, "DCF value per share (perpetuity growth)", {"D": f"={DC.ref('$D$29')}"}, PS)
    VS.line(6, "Comps-implied value per share", {"D": f"={comps_ref}"}, PS)
    VS.line(7, "DCF value per share (exit multiple)", {"D": f"={DC.ref('$D$52')}"}, PS)
    w_c = 0.2 if peers else 0.0
    VS.line(8, "Weight: DCF perpetuity growth", {"D": "=(1-D9)/2"}, PCT)
    VS.line(9, "Weight: trading comps", {"D": w_c}, PCT,
            note=None if peers else "No usable peers found: comps weight set to 0")
    VS.line(10, "Weight: DCF exit multiple", {"D": "=(1-D9)/2"}, PCT)
    VS.line(11, "DCF perpetuity contribution", {"D": "=D5*D8"}, PS)
    VS.line(12, "Comps + exit-multiple contribution", {"D": "=D6*D9+D7*D10"}, PS)
    VS.line(13, "Model value (blended intrinsic, per share)", {"D": "=D11+D12"}, PS)
    VS.line(14, "Current share price", {"D": "=Live_Data!$B$6"}, PS)
    VS.line(15, "Model upside / (downside)", {"D": "=IFERROR(D13/D14-1,0)"}, PCT)
    VS.line(16, "12-month roll-forward (cost of equity - dividend yield)",
            {"D": f"={WA.ref('$D$9')}-MIN(0.08,IFERROR(-{CF.ref('F19')}/Live_Data!$B$9,0))"}, PCT,
            note="Model value is worth this much more in a year; a 12-month target rolls it forward")
    VS.section(17, "Scenario comparison")
    for col, name in zip("DEF", ("Bear", "Base", "Bull")):
        VS.put(f"{col}18", name, bold=True)
        VS.ws[f"{col}18"].alignment = Alignment(horizontal="right")
    VS.line(19, "Revenue growth, year 1", {"D": f"={rb('G11')}", "E": f"={rb('G10')}", "F": f"={rb('G9')}"}, PCT)
    VS.line(20, "Revenue growth, year 5", {"D": f"={rb('K11')}", "E": f"={rb('K10')}", "F": f"={rb('K9')}"}, PCT)
    VS.line(21, "Cost of revenue % of revenue", {"D": f"={rb('G21')}", "E": f"={rb('G20')}", "F": f"={rb('G19')}"}, PCT)
    VS.line(22, "Terminal growth rate", {"D": f"={rb('D42')}", "E": f"={rb('D41')}", "F": f"={rb('D40')}"}, PCT)
    VS.put("B26", "Exit multiple factor bull / base / bear: Revenue Build row 44.")
    VS.line(23, "Model value per case (blended intrinsic)", {"D": 0, "E": 0, "F": 0}, PS,
            note="Recorded at generation by switching Revenue Build D5 to 3 / 2 / 1 and recalculating the model")
    VS.line(24, "Final target per case (base target x case / base)",
            {c: f"=IFERROR($D$45*{c}23/$E$23,0)" for c in "DEF"}, PS)
    VS.line(25, "Upside / (downside) vs current price", {c: f"=IFERROR({c}24/$D$14-1,0)" for c in "DEF"}, PCT)
    VS.put("B27", "To rerun a case yourself: set Revenue Build D5 to 1 (bull), 2 (base) or 3 (bear); every tab follows.")

    # ---- final target: the model's own blended value; Wall Street shown alongside for comparison only
    anc = ctx.get("anchor") or {}
    street = anc.get("street_median")
    VS.section(28, "Final price target (independent of Wall Street)")
    VS.line(29, "Model value - base case", {"D": "=IF(E23>0,E23,D13)"}, PS)
    VS.line(30, "Wall Street consensus (median analyst target) - for comparison, not used",
            {"D": round(street, 2) if street else 0}, PS,
            note=f"Yahoo Finance, {anc.get('analysts') or 'n/a'} analysts, at generation" if street else "No consensus available")
    VS.line(31, "Model target vs. Wall Street consensus", {"D": "=IFERROR(IF(D30>0,D45/D30-1,0),0)"}, PCT)
    VS.line(43, "Target Price (final, active case)", {"D": "=D45*IFERROR(D13/D29,1)"}, PS)
    VS.line(44, "Upside / (downside) to final target", {"D": "=IFERROR(D43/D14-1,0)"}, PCT)
    VS.line(45, "Base-case 12-month target (model value x (1 + roll-forward); comps, then consensus, if not positive)",
            {"D": "=IF(D29>0,D29*(1+D16),IF(D6>0,D6,D30))"}, PS)
    VS.line(47, "Model supports a rating (1 = yes): positive free cash flow, model value 0.3x-3x the price",
            {"D": f"=IF(AND(D29>0,IFERROR(D13/D14,0)>=0.3,IFERROR(D13/D14,0)<=3,{CF.ref('F10')}+{CF.ref('F12')}>0),1,0)"}, "0",
            note="When free cash flow is negative or the model lands far from the price, a DCF isn't a sound basis "
                 "for a call: the model is shown, but no Buy / Hold / Sell")
    VS.put("B46", "The target is the weighted model value (40% DCF perpetuity growth, 40% DCF exit multiple, "
                  "20% trading comps), rolled forward 12 months. The street's target is shown only to compare against.")

    _cover(wb, T, label, live, ctx, VS, WA, RB, IS, BS, CF)
    SN = _scenarios(wb, T, label, live, d, RB, IS, DC, VS)
    AU = _audit(wb, T, label, live, IS, BS, CF, VS)
    MC = _monte_carlo(wb, T, label, live, IS, RB, WA, DC, VS)
    order = [f"{T} Cover", SN.title, RB.title, IS.title, BS.title, CF.title, SC.title, WA.title, DC.title, CO.title,
             VS.title, MC.title, FR.title, AU.title, "Live_Data"]
    wb._sheets.sort(key=lambda w: order.index(w.title) if w.title in order else 99)
    wb.active = 0

    for sheet, cells in ((RB, ["D40", "D41", "D42", "D44", "E44", "F44"]),
                         (VS, ["D9", "D30", "D31", "D34", "D35", "D40"])):
        for cell in cells:
            sheet.ws[cell].fill = PatternFill("solid", fgColor="FFFF00")
    RB.put("B49", "Yellow cells are the key levers: scenario switch, terminal growth and exit multiple. "
                  "Blue = typed input, black = formula on this tab, green = link from another tab.")

    wb.defined_names["Scenario"] = DefinedName("Scenario", attr_text=f"{SN.ref('$D$4')}")
    wb.defined_names["TargetPrice"] = DefinedName("TargetPrice", attr_text=f"{VS.ref('$D$43')}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    wb.save(dest)
    return dest


def _big(sheet, cell, value, fmt, size, bold=True, fill=None):
    c = sheet.put(cell, value, fmt, bold=bold)
    c.font = Font(name=FONT, size=size, bold=False, color=c.font.color)
    if fill:
        c.fill = PatternFill("solid", fgColor=fill)
    return c


MC_TRIALS = 1000
MC_FIRST = 73          # first trial row


def _monte_carlo(wb, T, label, live, IS, RB, WA, DC, VS):
    """1,000 random trials of the DCF. Each trial redraws growth, margin, WACC, terminal growth and the exit multiple
    around the active case, then runs the same cash-flow bridge as the DCF tab. Press F9 to draw a new set."""
    MC = Sheet(wb, f"{T} Monte Carlo", label, f"{live['company']} ({T}) - Monte Carlo simulation: {MC_TRIALS:,} trials of the valuation")
    ws, put = MC.ws, MC.put
    for col, w in {"B": 46, "C": 13, "D": 13}.items():
        ws.column_dimensions[col].width = w
    for col in _cols("L", "W"):
        ws.column_dimensions[col].width = 13
    put("B4", "Each row below the histogram is one possible future. Growth, operating margin, WACC, terminal growth and the")
    put("B5", "exit multiple are drawn at random around the model's active case, then valued the same way as the DCF tab.")
    put("B6", "The spreads come from the bear and bull cases (treated as the 10th and 90th percentiles). Press F9 to re-run.")
    is_, dc, vs, rb, wa = IS.ref, DC.ref, VS.ref, RB.ref, WA.ref
    yrs = ["C", "D", "E", "F", "G", "H"]              # C = last actual year, D..H = projection years 1..5
    MC.section(8, "Base path (linked to the model, active case)")
    put("B9", "Revenue ($mm)")
    put("C9", f"={is_('F5')}", NUM)
    rows = (("Revenue ($mm)", 9, "5", IS), ("Operating income / EBIT ($mm)", 10, "5", DC), ("Tax rate", 11, "6", DC),
            ("D&A ($mm)", 12, "8", DC), ("Capital expenditures ($mm)", 13, "9", DC), ("Change in working capital ($mm)", 14, "10", DC))
    for lab, r, src, S in rows:
        put(f"B{r}", lab)
        for c, sc in zip(yrs[1:], PROJ):
            put(f"{c}{r}", f"={S.ref(sc + src)}", PCT if r == 11 else NUM)
    scal = (("WACC", 15, f"={wa('D23')}", PCT), ("Terminal growth", 16, f"={dc('D19')}", PCT),
            ("Exit EV/EBITDA multiple", 17, f"={dc('D46')}", MULT), ("Debt (negative) ($mm)", 18, f"={dc('D23')}", NUM),
            ("Cash ($mm)", 19, f"={dc('D24')}", NUM), ("Non-controlling interest / equity value", 20, f"=IFERROR({dc('D26')}/{dc('D25')},0)", PCT),
            ("Diluted shares (mm)", 21, f"={dc('D28')}", NUM), ("Comps value per share", 22, f"={vs('D6')}", PS),
            ("Weight: DCF perpetuity", 23, f"={vs('D8')}", PCT), ("Weight: DCF exit multiple", 24, f"={vs('D10')}", PCT),
            ("Weight: comps", 25, f"={vs('D9')}", PCT), ("Base-case model value per share", 26, f"={vs('D29')}", PS),
            ("Base-case target", 27, f"={vs('D45')}", PS), ("Share price today", 28, f"={vs('D14')}", PS))
    for lab, r, f, fmt in scal:
        put(f"B{r}", lab)
        put(f"D{r}", f, fmt)
    put("B29", "Years 6-10 cash flow vs. year 5 (fade path, DCF tab)")
    for i, (c, sc) in enumerate(zip(yrs[1:], ["L", "M", "N", "O", "P"])):
        put(f"{c}29", f"=IFERROR({dc(sc + '11')}/{dc('K11')},1)", '0.000')

    MC.section(30, "How much each input can move (one standard deviation)")
    sds = (("Revenue growth, each year (+/- pts)", 31, f"=ABS({rb('G9')}-{rb('G11')})/2/1.2816", PCT),
           ("Operating margin (+/- pts)", 32, f"=ABS({rb('G21')}-{rb('G19')})/2/1.2816", PCT),
           ("WACC (+/- pts)", 33, 0.0075, PCT),
           ("Terminal growth (+/- pts)", 34, f"=ABS({rb('D40')}-{rb('D42')})/2/1.2816", PCT),
           ("Exit multiple (log scale)", 35, f"=ABS(LN({rb('D44')}/{rb('F44')}))/2/1.2816", "0.000"))
    for lab, r, f, fmt in sds:
        put(f"B{r}", lab)
        put(f"D{r}", f, fmt)
        ws[f"D{r}"].fill = PatternFill("solid", fgColor="FFFF00")
    put("B36", "Bear and bull cases sit about 1.28 standard deviations either side of base, so each spread = (bull - bear) / 2 / 1.28.")

    first, last = MC_FIRST, MC_FIRST + MC_TRIALS - 1
    rng = lambda c: f"${c}${first}:${c}${last}"  # noqa: E731
    MC.section(38, "Results")
    res = (("Trials", 39, f"=COUNT({rng('W')})", "#,##0"),
           ("Average target", 40, f"=AVERAGE({rng('W')})", PS),
           ("Median target (50th percentile)", 41, f"=MEDIAN({rng('W')})", PS),
           ("Downside case (10th percentile)", 42, f"=PERCENTILE({rng('W')},0.1)", PS),
           ("Upside case (90th percentile)", 43, f"=PERCENTILE({rng('W')},0.9)", PS),
           ("Chance the target is above today's price", 44, f'=COUNTIF({rng("W")},">"&D28)/D39', PCT),
           ("Chance of 15%+ upside (Buy territory)", 45, f'=COUNTIF({rng("W")},">"&D28*1.15)/D39', PCT),
           ("Chance of 15%+ downside (Sell territory)", 46, f'=COUNTIF({rng("W")},"<"&D28*0.85)/D39', PCT),
           ("Engine check: trial at base inputs", 47, f"=W{first - 2}", PS),
           ("Model target (Target Price tab)", 48, f"={vs('D43')}", PS))
    for lab, r, f, fmt in res:
        put(f"B{r}", lab)
        put(f"D{r}", f, fmt)
    for r in (41, 44):
        ws[f"D{r}"].fill = PatternFill("solid", fgColor=HILITE)
    put("B49", "With the Scenario switch on Base, the engine check equals the model target.")

    MC.section(51, "Histogram of trial targets ($/share)")
    put("B52", "Bin")
    put("C52", "From")
    put("D52", "To")
    put("E52", "Trials")
    banner(ws, 52, last="E", fill=NAVY2)
    put("C53", f"=PERCENTILE({rng('W')},0.01)", PS)
    put("H53", f"=(PERCENTILE({rng('W')},0.99)-C53)/15", PS)
    put("G53", "Bin width")
    for i in range(15):
        r = 53 + i
        put(f"B{r}", f'=TEXT(C{r},"$0")&" - "&TEXT(D{r},"$0")')
        if i:
            put(f"C{r}", f"=D{r - 1}", PS)
        put(f"D{r}", f"=C{r}+$H$53", PS)
        put(f"E{r}", (f'=COUNTIF({rng("W")},"<"&D{r})' if i == 0 else
                      f'=COUNTIF({rng("W")},">="&C{r})' if i == 14 else
                      f'=COUNTIFS({rng("W")},">="&C{r},{rng("W")},"<"&D{r})'), "#,##0")
    from openpyxl.chart import BarChart, Reference
    ch = BarChart()
    ch.type, ch.gapWidth = "col", 20
    ch.title, ch.y_axis.title, ch.x_axis.title = "Distribution of 12-month targets", "Trials", "Target ($/share)"
    ch.add_data(Reference(ws, min_col=5, min_row=52, max_row=67), titles_from_data=True)
    ch.set_categories(Reference(ws, min_col=2, min_row=53, max_row=67))
    ch.legend = None
    ch.roundedCorners = False
    ch.x_axis.delete = False
    ch.y_axis.delete = False
    ch.height, ch.width = 8.5, 17
    ws.add_chart(ch, "G38")

    hdr = ["Trial", "Growth shock", "Margin shock", "WACC", "Terminal g", "Exit multiple", "Revenue Y1", "Revenue Y2",
           "Revenue Y3", "Revenue Y4", "Revenue Y5", "UFCF Y1", "UFCF Y2", "UFCF Y3", "UFCF Y4", "UFCF Y5",
           "PV of UFCF", "DCF value", "EBITDA Y5", "Exit value", "Model value", "Target"]
    cols = _cols("B", "W")

    def trial(r, shocks: bool):
        draw = (lambda sd, extra="": f"NORMINV(RAND(),0,{sd}){extra}") if shocks else (lambda sd, extra="": "0")
        put(f"B{r}", f"={r}-{first - 1}" if shocks else "Base inputs, no shocks")
        put(f"C{r}", f"={draw('$D$31')}", PCT)
        put(f"D{r}", f"={draw('$D$32')}", PCT)
        put(f"E{r}", f"=MAX(0.04,$D$15+{draw('$D$33')})", PCT)
        put(f"F{r}", f"=MIN(E{r}-0.005,$D$16+{draw('$D$34')})", PCT)
        put(f"G{r}", f"=$D$17*EXP({draw('$D$35')})", MULT)
        rv = ["H", "I", "J", "K", "L"]
        for i, c in enumerate(rv):
            prev, bprev, bcur = (f"$C$9", f"$C$9", f"${yrs[1]}$9") if i == 0 else (f"{rv[i - 1]}{r}", f"${yrs[i]}$9", f"${yrs[i + 1]}$9")
            put(f"{c}{r}", f"={prev}*({bcur}/{bprev}+$C{r})", NUM)
        uf = ["M", "N", "O", "P", "Q"]
        for i, c in enumerate(uf):
            y, R = yrs[i + 1], rv[i]
            prevR, bprev = ("$C$9", "$C$9") if i == 0 else (f"{rv[i - 1]}{r}", f"${yrs[i]}$9")
            put(f"{c}{r}", f"={R}{r}*(${y}$10/${y}$9+$D{r})*(1-${y}$11)+${y}$12*(1+0.5*({R}{r}/${y}$9-1))"
                           f"+${y}$13*{R}{r}/${y}$9+${y}$14*IFERROR(({R}{r}-{prevR})/(${y}$9-{bprev}),{R}{r}/${y}$9)", NUM)
        put(f"R{r}", "=" + "+".join(f"{c}{r}/(1+E{r})^{i + 0.5}" for i, c in enumerate(uf)), NUM)
        fade = "+".join(f"${c}$29/(1+E{r})^{5.5 + i}" for i, c in enumerate(yrs[1:]))
        put(f"S{r}", f"=((R{r}+Q{r}*({fade})+Q{r}*$H$29*(1+F{r})/(E{r}-F{r})/(1+E{r})^10+$D$18+$D$19)*(1+$D$20))/$D$21", PS)
        put(f"T{r}", f"=L{r}*($H$10/$H$9+D{r})+$H$12*(1+0.5*(L{r}/$H$9-1))", NUM)
        put(f"U{r}", f"=MAX(0,((R{r}+G{r}*T{r}/(1+E{r})^5+$D$18+$D$19)*(1+$D$20))/$D$21)", PS)
        put(f"V{r}", f"=$D$23*S{r}+$D$24*U{r}+$D$25*$D$22", PS)
        put(f"W{r}", f"=IF($D$26>0,$D$27*V{r}/$D$26,$D$27)", PS)

    for c, h in zip(cols, hdr):
        put(f"{c}{first - 3}", h)
        ws[f"{c}{first - 3}"].alignment = Alignment(horizontal="right" if c != "B" else "left")
    banner(ws, first - 3, last="W", fill=NAVY2)
    trial(first - 2, shocks=False)
    for r in range(first, last + 1):
        trial(r, shocks=True)
    ws.freeze_panes = f"C{first}"
    return MC


def _audit(wb, T, label, live, IS, BS, CF, VS):
    """Live integrity checks: anyone opening the file can confirm it is sound in ten seconds."""
    AU = Sheet(wb, f"{T} Audit", label, f"{live['company']} ({T}) - Model Audit: integrity checks")
    ws = AU.ws
    ws.column_dimensions["E"].width = 16
    ws.column_dimensions["F"].width = 70
    is_, bs, cf, vs = IS.ref, BS.ref, CF.ref, VS.ref
    absmax = lambda cells: "MAX(" + ",".join(f"ABS({c})" for c in cells) + ")"  # noqa: E731
    checks = [
        ("Balance sheet balances in every year (max |assets - liabilities & equity|, $mm)",
         absmax([bs(f"{c}21") for c in ALL]), 0.5,
         "Balance Sheet row 21 must be zero in all eight columns."),
        ("Cash flow ending cash = balance sheet cash, projections ($mm)",
         absmax([f"{cf(c + '27')}-{bs(c + '5')}" for c in PROJ]), 0.5,
         "The cash flow statement and the balance sheet agree on cash every projected year."),
        ("Historical revenue ties to the 10-K ($mm)",
         absmax([f"{is_(c + '5')}-{L('revenue', c)}" for c in HIST]), 0.5,
         "Income Statement revenue equals the SEC XBRL figure in the hidden Live_Data tab."),
        ("Historical net income ties to the 10-K ($mm)",
         absmax([f"{is_(c + '23')}-{L('net_income', c)}" for c in HIST]), 0.5,
         "Net income to common equals the reported figure."),
        ("Historical total assets tie to the 10-K ($mm)",
         absmax([f"{bs(c + '10')}-{L('total_assets', c)}" for c in HIST]), 0.5,
         "Total assets equal the reported balance sheet."),
        ("Projected cash never negative (lowest projected cash, $mm)",
         "MIN(" + ",".join(bs(c + "5") for c in PROJ) + ")", None,
         "The revolver funds any shortfall, so cash should stay at or above zero."),
        ("Cover target = Target Price tab ($/share)",
         f"ABS('{T} Cover'!$C$6-{vs('$D$43')})", 0.005,
         "The headline on the Cover is the final target."),
    ]
    AU.put("B4", "Check")
    AU.put("D4", "Result")
    AU.put("E4", "Status")
    AU.put("F4", "What it means")
    banner(ws, 4, fill=NAVY2)
    for i, (lab, f, tol, why) in enumerate(checks):
        r = 5 + i
        AU.put(f"B{r}", lab)
        AU.put(f"D{r}", f"={f}", NUM)
        AU.put(f"E{r}", f'=IF(D{r}>=-0.5,"PASS","CHECK")' if tol is None else f'=IF(D{r}<={tol},"PASS","CHECK")')
        AU.put(f"F{r}", why)
        ws[f"E{r}"].alignment = Alignment(horizontal="right")
    last = 5 + len(checks) - 1
    AU.put(f"B{last + 2}", "Overall")
    AU.put(f"E{last + 2}", f'=IF(COUNTIF(E5:E{last},"CHECK")=0,"ALL PASS","REVIEW")')
    ws[f"E{last + 2}"].alignment = Alignment(horizontal="right")
    ws[f"E{last + 2}"].fill = PatternFill("solid", fgColor=HILITE)
    AU.put(f"B{last + 4}", "Hardcoded inputs are blue, same-tab formulas black, links from other tabs green. "
                           "Every check above is a live formula: change an input and it re-tests.")
    pass_fill = PatternFill(start_color="E2EFDA", end_color="E2EFDA", fill_type="solid")
    fail_fill = PatternFill(start_color="FCE4D6", end_color="FCE4D6", fill_type="solid")
    ws.conditional_formatting.add(f"E5:E{last + 2}", FormulaRule(formula=['OR(E5="PASS",E5="ALL PASS")'], fill=pass_fill))
    ws.conditional_formatting.add(f"E5:E{last + 2}", FormulaRule(formula=['OR(E5="CHECK",E5="REVIEW")'], fill=fail_fill))
    return AU


ACTIVE_FILL = PatternFill(start_color=HILITE, end_color=HILITE, fill_type="solid")


def _highlight_active(ws, switch, ranges_by_case):
    """Conditional fill on whichever case is switched on, so flipping the switch visibly moves the highlight."""
    for case, ranges in ranges_by_case.items():
        for rng in ranges:
            ws.conditional_formatting.add(rng, FormulaRule(formula=[f"{switch}={case}"], fill=ACTIVE_FILL))


def _scenarios(wb, T, label, live, d, RB, IS, DC, VS):
    """Scenario switch + every case-driven assumption side by side, with live outputs for the active case
    (same idea as the Sensitivity Analysis tab in JJ's LNG model)."""
    SN = Sheet(wb, f"{T} Scenarios", label, f"{live['company']} ({T}) - Scenarios: switch the case and see what changes")
    ws = SN.ws
    ws.column_dimensions["I"].width = 62
    ws.column_dimensions["G"].width = ws.column_dimensions["H"].width = 16
    rb, is_, dc, vs = RB.ref, IS.ref, DC.ref, VS.ref
    SN.put("B4", "SCENARIO SWITCH: type 1 = Bull, 2 = Base, 3 = Bear")
    SN.put("D4", d["selector"], "0", note="Every tab follows this cell")
    ws["D4"].fill = PatternFill("solid", fgColor="FFFF00")
    SN.put("B5", "Active case")
    SN.put("D5", '=CHOOSE(D4,"BULL CASE","BASE CASE","BEAR CASE")')
    SN.put("F4", "Change D4, then read across: the highlighted column is the case now flowing through the model.")

    def header(row, first):
        for col, t in (("B", first), ("D", "Bull"), ("E", "Base"), ("F", "Bear"), ("G", "Active"),
                       ("H", "Active vs. base"), ("I", "What changes and why")):
            SN.put(f"{col}{row}", t)
            if col in "DEFGH":
                ws[f"{col}{row}"].alignment = Alignment(horizontal="right")
        banner(ws, row, fill=NAVY2)

    SN.section(7, "Assumptions that change with the case (linked from the Revenue Build tab)")
    header(8, "Driver")
    DELTA_PCT, DELTA_X = '+0.0%;-0.0%;0.0%', '+0.00"x";-0.00"x";0.00"x"'
    rows = [
        (9, "Revenue growth, first projected year", (f"G9", f"G10", f"G11"), PCT, DELTA_PCT,
         "Bull adds 3 pts of growth a year, bear takes 3 pts off: the demand call."),
        (10, "Revenue growth, final projected year", (f"K9", f"K10", f"K11"), PCT, DELTA_PCT,
         "Base growth fades toward long-run growth by year 5; the +/-3 pt gap holds every year."),
        (11, "Cost of revenue % of revenue", (f"G19", f"G20", f"G21"), PCT, DELTA_PCT,
         "Bull is 1 pt cheaper, bear 1 pt dearer than the 3-year median: gross margin moves the other way."),
        (12, "Terminal growth rate (after year 5)", ("D40", "D41", "D42"), PCT, DELTA_PCT,
         "Long-run growth in the perpetuity DCF: higher growth, higher terminal value."),
        (13, "Exit multiple vs. current EV/EBITDA", ("D44", "E44", "F44"), '0.00"x"', DELTA_X,
         "Multiple applied to year-5 EBITDA in the exit-multiple DCF."),
    ]
    for r, lab, (b, m, br), fmt, dfmt, why in rows:
        SN.put(f"B{r}", lab)
        for col, ref in zip("DEF", (b, m, br)):
            SN.put(f"{col}{r}", f"={rb('$' + ref[0] + '$' + ref[1:])}", fmt)
        SN.put(f"G{r}", f"=CHOOSE($D$4,D{r},E{r},F{r})", fmt)
        SN.put(f"H{r}", f"=G{r}-E{r}", dfmt)
        SN.put(f"I{r}", why)
    SN.put("B14", "Held at base in every case: SG&A, D&A, capex, working capital, tax rate, buybacks and the cost "
                  "of capital, so the three cases isolate the demand and margin call.")

    SN.section(16, "What the active case produces (recalculates live when you change D4)")
    header(17, "Output")
    outs = [
        (18, "Revenue, final projected year ($mm)", f"={is_('$K$5')}", NUM, None),
        (19, "Revenue CAGR over the projection", f"=IFERROR(({is_('$K$5')}/{is_('$F$5')})^(1/5)-1,0)", PCT, None),
        (20, "EBITDA margin, final projected year", f"={is_('$K$15')}", PCT, None),
        (21, "Net income to common, final projected year ($mm)", f"={is_('$K$23')}", NUM, None),
        (22, "Sum of PV of unlevered free cash flow ($mm)", f"={dc('$D$18')}", NUM, None),
        (23, "DCF value per share - perpetuity growth", f"={vs('$D$5')}", PS, None),
        (24, "DCF value per share - exit multiple", f"={vs('$D$7')}", PS, None),
        (25, "Model value per share (40/40/20 blend)", f"={vs('$D$13')}", PS, "23"),
        (26, "Final price target", f"={vs('$D$43')}", PS, "24"),
        (27, "Upside / (downside) to current price", f"={vs('$D$44')}", PCT, "25"),
    ]
    for r, lab, f, fmt, rec in outs:
        SN.put(f"B{r}", lab)
        SN.put(f"G{r}", f, fmt)
        if rec:
            for col, vcol in zip("DEF", "FED"):  # Target Price tab stores bear/base/bull in D/E/F
                SN.put(f"{col}{r}", f"={vs('$' + vcol + '$' + rec)}", fmt)
            SN.put(f"H{r}", f"=G{r}-E{r}", DELTA_PCT if fmt == PCT else '+#,##0.00;-#,##0.00;0.00')
    SN.put("B28", "Rating for the active case")
    SN.put("G28", '=IF(G27>=0.15,"BUY",IF(G27<=-0.1,"SELL","HOLD"))')
    ws["G28"].alignment = Alignment(horizontal="right")
    SN.put("B30", "How to read this: the Active column is the case the whole workbook is running. Flip D4 and the "
                  "statements, DCF and target price on every tab recalculate.")
    SN.put("B32", "Bull / Base / Bear valuation columns are recorded when the file is generated; Active is live.")
    SN.put("B31", "The final target is the model's own blended value (Target Price tab); the street's target is "
                  "shown there only for comparison.")

    cases = {c: [f"{col}9:{col}13", f"{col}18:{col}27"] for c, col in ((1, "D"), (2, "E"), (3, "F"))}
    _highlight_active(ws, "$D$4", cases)
    # Revenue Build: the active case's rows light up too
    _highlight_active(RB.ws, "$D$5", {1: ["B9:K9", "B19:K19", "B40:D40", "D44"],
                                      2: ["B10:K10", "B20:K20", "B41:D41", "E44"],
                                      3: ["B11:K11", "B21:K21", "B42:D42", "F44"]})
    return SN


def _cover(wb, T, label, live, ctx, VS, WA, RB, IS, BS, CF):
    """First tab, laid out like JJ's LNG model cover: snapshot, market data, capital structure and the
    valuation summary, with the final target price highlighted at the top and the bottom."""
    CV = Sheet(wb, f"{T} Cover", label, "")
    ws = CV.ws
    ws["B2"].value = None
    for col in _cols("B", LAST_COL):
        ws[f"{col}2"].fill = PatternFill(fill_type=None)
    widths = {"B": 2, "C": 40, "D": 26, "E": 3, "F": 34, "G": 16, "H": 3, "I": 30, "J": 16, "K": 3}
    for k, v in widths.items():
        ws.column_dimensions[k].width = v
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 1
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_area = "B2:K44"
    vs, wa = VS.ref, WA.ref
    i_, b_, c_ = IS.ref, BS.ref, CF.ref

    def band(row, text, fill=NAVY, first="C", last="J"):
        CV.put(f"{first}{row}", text)
        banner(ws, row, first, last, fill)

    def kv(row, col, label_, value, fmt=None):
        CV.put(f"{col}{row}", label_)
        CV.put(f"{chr(ord(col) + 1)}{row}", value, fmt)

    band(3, f"{live['company'].upper()}  ({ctx.get('exchange') or 'NYSE'}: {T})")

    # ---- headline: the call
    for col in ("C", "D", "F", "G", "I", "J"):
        ws[f"{col}5"].fill = ws[f"{col}6"].fill = PatternFill("solid", fgColor=HILITE)
    CV.put("C5", "12-MONTH PRICE TARGET", bold=True)
    _big(CV, "C6", f"={vs('$D$43')}", '$#,##0.00', 36, fill=HILITE)
    CV.put("F5", "RATING", bold=True)
    _big(CV, "F6", f'=IF({vs("$D$47")}<>1,"NOT RATED",IF(G6>=0.15,"BUY",IF(G6<=-0.1,"SELL","HOLD")))', None, 28, fill=HILITE)
    CV.put("G5", "UPSIDE", bold=True)
    _big(CV, "G6", f"={vs('$D$44')}", PCT, 24, fill=HILITE)
    CV.put("I5", "BEAR / BASE / BULL", bold=True)
    _big(CV, "I6", f'=TEXT({vs("$D$24")},"$0")&" / "&TEXT({vs("$E$24")},"$0")&" / "&TEXT({vs("$F$24")},"$0")',
         None, 16, fill=HILITE)
    for c in ("C6", "F6", "G6", "I6"):
        ws[c].alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[6].height = 50
    CV.put("C7", "Rating rule: Buy at 15%+ upside to target, Sell at 10%+ downside, otherwise Hold. Not rated when "
                 "free cash flow is negative or the model value is under 0.3x or over 3x the price.")
    import listing as _listing
    _note = _listing.note(ctx.get("fin") or {})
    if _note:
        CV.put("C8", ("Foreign filer: " if (ctx.get("fin") or {}).get("foreign") else "Data note: ") + _note)

    band(9, "COMPANY SNAPSHOT")
    kv(10, "C", "Company:", live["company"]); kv(10, "F", "Ticker:", T); kv(10, "I", "Exchange:", ctx.get("exchange") or "NYSE")
    kv(11, "C", "Sector:", ctx.get("sector") or "n/a"); kv(11, "F", "Price date:", "=Live_Data!$B$7")
    _fx = (ctx.get("fin") or {}).get("fx")
    kv(11, "I", "Currency:", f"USD ($mm), from {_fx['currency']} at {_fx['rate']:.6g}" if _fx else "USD ($mm)")
    kv(12, "C", "Share price:", "=Live_Data!$B$6", PS); kv(12, "F", f"Latest {(ctx.get('fin') or {}).get('annual_form') or '10-K'} filed:", "=Live_Data!$B$11")
    kv(12, "I", "Active case:", f'=CHOOSE({RB.ref("$D$5")},"Bull","Base","Bear")')
    kv(13, "C", "Shares out. (mm):", "=Live_Data!$B$8", NUM)

    band(15, "MARKET DATA")
    for col, t in (("C", "PRICE & SHARES"), ("F", "VALUATION MULTIPLES"), ("I", "CAPITAL RETURN")):
        band(16, t, NAVY2, col, chr(ord(col) + 1))
    kv(17, "C", "Share price", "=D12", PS)
    kv(18, "C", "Shares out. (mm)", "=D13", NUM)
    kv(19, "C", "Market cap ($mm)", "=D17*D18", NUM)
    kv(20, "C", "Beta", f"={wa('$D$6')}", "0.00")
    kv(17, "F", "P / E (latest FY EPS)", f"=IFERROR(D17/{i_('$F$25')},0)", MULT)
    kv(18, "F", "Enterprise value ($mm)", f"=D19+{b_('$F$13')}+{b_('$F$14')}-{b_('$F$5')}", NUM)
    kv(19, "F", "EV / EBITDA (latest FY)", f"=IFERROR(G18/{i_('$F$14')},0)", MULT)
    kv(20, "F", "Dividend yield", f"=IFERROR(J18/D19,0)", PCT)
    kv(17, "I", "Latest FY buybacks ($mm)", f"=-{c_('$F$20')}", NUM)
    kv(18, "I", "Latest FY dividends ($mm)", f"=-{c_('$F$19')}", NUM)
    kv(19, "I", "Payout (% of net income)", f"=IFERROR(J18/{i_('$F$23')},0)", PCT)

    band(22, "CAPITAL STRUCTURE (LATEST FY)")
    kv(23, "C", "Total debt ($mm)", f"={b_('$F$13')}+{b_('$F$14')}", NUM)
    kv(24, "C", "Cash & equivalents ($mm)", f"={b_('$F$5')}", NUM)
    kv(25, "C", "Net debt ($mm)", "=D23-D24", NUM)
    kv(26, "C", "Net debt / EBITDA", f"=IFERROR(D25/{i_('$F$14')},0)", MULT)
    kv(27, "C", "WACC", f"={wa('$D$23')}", PCT)

    band(29, "VALUATION SUMMARY")
    for col, t in (("C", "Method"), ("F", "Value / share"), ("G", "vs. current"), ("I", "Weighting"),
                   ("J", "Wtd. contribution")):
        CV.put(f"{col}30", t)
    banner(ws, 30, "C", "J", NAVY2)
    CV.put("C31", "Current share price"); CV.put("F31", "=D17", PS)
    dcf_ = lambda c: f"'{T} DCF'!{c}"  # noqa: E731
    wacc_txt = f'="WACC: "&TEXT({wa("$D$23")},"0.00%")'
    rows = [  # (label formula, WACC note, value, weight)
        (f'="DCF - perpetuity growth (g = "&TEXT({dcf_("$D$19")},"0.0%")&")"', wacc_txt, "$D$5", "$D$8"),
        (f'="DCF - exit EV/EBITDA multiple ("&TEXT({dcf_("$D$46")},"0.0")&"x)"', wacc_txt, "$D$7", "$D$10"),
        ("Trading comps (EV/EBITDA LTM + forward P/E)", None, "$D$6", "$D$9"),
    ]
    for i, (lab, note, v, w) in enumerate(rows):
        r = 32 + i
        CV.put(f"C{r}", lab)
        if note:
            CV.put(f"D{r}", note)
            ws[f"D{r}"].alignment = Alignment(horizontal="right")
        CV.put(f"F{r}", f"={vs(v)}", PS)
        CV.put(f"G{r}", f"=IFERROR(F{r}/$D$17-1,0)", PCT)
        CV.put(f"I{r}", f"={vs(w)}", PCT)
        CV.put(f"J{r}", f"=F{r}*I{r}", PS)
    CV.put("C35", "Model value today (weighted blend)", bold=True)
    CV.put("F35", f"={vs('$D$13')}", PS, bold=True)
    CV.put("G35", "=IFERROR(F35/$D$17-1,0)", PCT)
    CV.put("I35", "=SUM(I32:I34)", PCT)
    CV.put("J35", "=SUM(J32:J34)", PS, bold=True)
    CV.put("C36", f'="12-month roll-forward (cost of equity "&TEXT({wa("$D$9")},"0.0%")&" less dividend yield)"')
    CV.put("I36", f"={vs('$D$16')}", PCT)
    CV.put("J36", "=C6", PS)
    CV.put("C38", "Wall Street consensus (median analyst target) - for comparison only")
    CV.put("F38", f"=IF({vs('$D$30')}>0,{vs('$D$30')},\"n/a\")", PS)
    CV.put("G38", f"=IFERROR(F38/$D$17-1,\"\")", PCT)
    CV.put("I38", "Model vs. street")
    CV.put("J38", f"=IFERROR(IF({vs('$D$30')}>0,C6/{vs('$D$30')}-1,\"\"),\"\")", PCT)
    CV.put("C41", "MODEL TARGET PRICE")
    _big(CV, "F41", "=C6", '$#,##0.00', 16)
    _big(CV, "G41", "=G6", PCT, 16)
    banner(ws, 41, "C", "J", NAVY)
    for col in ("F", "G"):
        ws[f"{col}41"].fill = PatternFill("solid", fgColor=HILITE)

    CV.put("C43", "Sources: SEC EDGAR (10-K XBRL) for financials; Yahoo Finance for prices, beta and consensus. "
                  "Automated model for educational use, not investment advice.")
    kind = ctx.get("sector_kind")
    if kind:
        what = {"bank": "a bank", "insurer": "an insurer", "reit": "a REIT", "financial": "a financial company"}[kind]
        metric = "P/FFO" if kind == "reit" else "P/B, P/TBV and ROE"
        CV.put("C45", f"Note: this is {what}. EV/EBITDA and unlevered free cash flow fit it poorly, so treat the DCF "
                      f"as a rough cross-check and lean on {metric} (shown on the model's web page).")
        ws.merge_cells("C45:J45")
        ws["C45"].fill = PatternFill("solid", fgColor=HILITE)
        ws["C45"].alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[45].height = 32
        ws.print_area = "B2:K46"
    ws.merge_cells("C43:J43")
    ws["C43"].alignment = Alignment(wrap_text=True, vertical="top")
    ws.row_dimensions[43].height = 32


# ------------------------------------------------------------------ verify
def verify(path: Path) -> list[str]:
    """The skill's verification scans. Returns a list of problems (empty = pass)."""
    issues = []
    wb = load_workbook(path)
    label = path.stem
    for ws in wb:
        if ws["A1"].value not in (None, ""):
            issues.append(f"{ws.title}!A1 should be blank, has {ws['A1'].value!r}")
        for row in ws.iter_rows():
            for c in row:
                v = c.value
                if isinstance(v, str) and v.startswith("="):
                    up = v.upper()
                    if "SUMPRODUCT" in up or "MMULT" in up:
                        issues.append(f"{ws.title}!{c.coordinate} uses SUMPRODUCT/MMULT")
                    want = GREEN if "!" in v else BLACK
                    if (c.font.color.rgb if c.font.color else None) not in (f"00{want}", f"FF{want}", want):
                        issues.append(f"{ws.title}!{c.coordinate} formula colour {c.font.color.rgb if c.font.color else None}")
                elif isinstance(v, (int, float)) and not isinstance(v, bool):
                    if ws.title != "Live_Data" or c.column > 1:
                        rgb = c.font.color.rgb if c.font.color else None
                        if rgb not in ("000000FF", "FF0000FF", "0000FF"):
                            issues.append(f"{ws.title}!{c.coordinate} hardcode colour {rgb}")
                if c.value is not None and c.font.bold:
                    issues.append(f"{ws.title}!{c.coordinate} is bold")
    for ws in wb:
        if ws.sheet_view.showGridLines:
            issues.append(f"{ws.title} shows gridlines")
    if wb["Live_Data"].sheet_state != "hidden":
        issues.append("Live_Data is not hidden")
    return issues
