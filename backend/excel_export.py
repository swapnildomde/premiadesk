"""Excel export for scanner and strike-map reports."""

from __future__ import annotations

from datetime import datetime
from io import BytesIO
from typing import Any, Dict, List

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter


HEADER_FILL = PatternFill("solid", fgColor="0F6E5C")
HEADER_FONT = Font(color="FFFFFF", bold=True, name="Calibri", size=11)
TITLE_FONT = Font(bold=True, name="Calibri", size=14, color="14201C")
META_FONT = Font(name="Calibri", size=10, color="5B6B64")
THIN = Border(
    left=Side(style="thin", color="D0D8D3"),
    right=Side(style="thin", color="D0D8D3"),
    top=Side(style="thin", color="D0D8D3"),
    bottom=Side(style="thin", color="D0D8D3"),
)
ZEBRA = PatternFill("solid", fgColor="F3F7F4")

SCANNER_HEADERS = [
    "Rank",
    "Symbol",
    "Name",
    "Sector",
    "Market Cap (Cr)",
    "Mcap Bucket",
    "Spot",
    "ATM IV %",
    "CE IV % (OTM)",
    "PE IV % (OTM)",
    "Best Side",
    "Best IV %",
    "OTM Call Strike",
    "OTM Put Strike",
    "Best OTM Strike",
    "Premium",
    "Premium / Lot",
    "Yield %",
    "ATR (21d)",
    "ATR% (month)",
    "Avg daily range %",
    "Lot Size",
    "DTE",
    "Expiry",
    "High IV (≥25)",
    "Data Source",
    "NSE Timestamp",
]


def _autosize(ws, min_width: int = 10, max_width: int = 28) -> None:
    for col in ws.columns:
        letter = get_column_letter(col[0].column)
        length = 0
        for cell in col:
            val = "" if cell.value is None else str(cell.value)
            length = max(length, len(val))
        ws.column_dimensions[letter].width = min(max(length + 2, min_width), max_width)


def _write_header(ws, headers: List[str], row: int = 3) -> None:
    for i, h in enumerate(headers, 1):
        cell = ws.cell(row=row, column=i, value=h)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = THIN


def _row_values(rank: int, r: Dict[str, Any]) -> List[Any]:
    best_strike = (
        r.get("otm_put_strike") if r.get("best_side") == "PE" else r.get("otm_call_strike")
    )
    return [
        rank,
        r.get("symbol"),
        r.get("name"),
        r.get("sector"),
        r.get("market_cap_cr"),
        r.get("market_cap_bucket"),
        r.get("spot"),
        r.get("atm_iv"),
        r.get("ce_iv_otm"),
        r.get("pe_iv_otm"),
        r.get("best_side"),
        r.get("best_iv"),
        r.get("otm_call_strike"),
        r.get("otm_put_strike"),
        best_strike,
        r.get("best_premium"),
        r.get("premium_per_lot"),
        r.get("premium_yield_pct"),
        r.get("atr"),
        r.get("atr_pct"),
        r.get("avg_daily_range_pct"),
        r.get("lot_size"),
        r.get("dte"),
        r.get("expiry"),
        "Yes" if r.get("high_iv") else "No",
        r.get("data_source"),
        r.get("timestamp"),
    ]


def _write_scanner_sheet(
    ws,
    *,
    title: str,
    subtitle: str,
    rows: List[Dict[str, Any]],
) -> None:
    ws["A1"] = title
    ws["A1"].font = TITLE_FONT
    ws["A2"] = subtitle
    ws["A2"].font = META_FONT
    last_col = get_column_letter(len(SCANNER_HEADERS))
    ws.merge_cells(f"A1:{last_col}1")
    ws.merge_cells(f"A2:{last_col}2")

    _write_header(ws, SCANNER_HEADERS, row=4)
    for i, r in enumerate(rows, 1):
        values = _row_values(i, r)
        excel_row = 4 + i
        for col, val in enumerate(values, 1):
            cell = ws.cell(row=excel_row, column=col, value=val)
            cell.border = THIN
            cell.alignment = Alignment(vertical="center")
            if i % 2 == 0:
                cell.fill = ZEBRA

    _autosize(ws)
    ws.freeze_panes = "A5"
    ws.auto_filter.ref = f"A4:{last_col}{4 + max(len(rows), 1)}"


def build_scan_workbook(scan: Dict[str, Any]) -> BytesIO:
    """Market scanner workbook for the currently filtered rows (full columns)."""
    wb = Workbook()
    generated = datetime.now().strftime("%d-%b-%Y %H:%M")

    rows = scan.get("rows") or []
    source = scan.get("data_source") or scan.get("source") or "nse"
    live_count = scan.get("live_count")
    ts = scan.get("timestamp") or ""

    ws = wb.active
    ws.title = "Filtered Scanner"
    _write_scanner_sheet(
        ws,
        title="PremiaDesk — Filtered Market Scanner",
        subtitle=(
            f"Generated {generated} IST | Rows {len(rows)} | "
            f"Min IV ≥ {scan.get('threshold', 25)}% | Sort {scan.get('sort_by', 'best_iv')} | "
            f"Source {source}"
            + (f" | Live {live_count}" if live_count is not None else "")
            + (f" | As of {ts}" if ts else "")
            + " | Matches dashboard filters"
        ),
        rows=rows,
    )

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def build_chain_workbook(chain: Dict[str, Any]) -> BytesIO:
    wb = Workbook()
    ws = wb.active
    ws.title = "Strike High IV"

    generated = datetime.now().strftime("%d-%b-%Y %H:%M")
    symbol = chain.get("symbol", "")
    summary = chain.get("summary") or {}
    ws["A1"] = f"PremiaDesk — {symbol} High IV Strike Map"
    ws["A1"].font = TITLE_FONT
    ws["A2"] = (
        f"{chain.get('name', symbol)} | Spot {chain.get('spot')} | "
        f"Source {chain.get('source')} | As of {chain.get('timestamp') or generated} | "
        f"Max IV {summary.get('max_iv')}% | High-IV spots {summary.get('high_iv_spots', 0)}"
    )
    ws["A2"].font = META_FONT
    ws.merge_cells("A1:K1")
    ws.merge_cells("A2:K2")

    headers = [
        "Side",
        "Strike",
        "Expiry",
        "IV %",
        "Premium",
        "Premium / Lot",
        "Distance %",
        "Moneyness",
        "OI",
        "Volume",
        "Score",
    ]
    _write_header(ws, headers, row=4)

    opps = chain.get("opportunities") or []
    for i, o in enumerate(opps, 1):
        values = [
            o.get("side"),
            o.get("strike"),
            o.get("expiry"),
            o.get("iv"),
            o.get("premium"),
            o.get("premium_per_lot"),
            o.get("distance_pct"),
            o.get("moneyness"),
            o.get("oi"),
            o.get("volume"),
            o.get("score"),
        ]
        excel_row = 4 + i
        for col, val in enumerate(values, 1):
            cell = ws.cell(row=excel_row, column=col, value=val)
            cell.border = THIN
            if i % 2 == 0:
                cell.fill = ZEBRA

    ws2 = wb.create_sheet("Expiries")
    ws2["A1"] = "Available expiries"
    ws2["A1"].font = TITLE_FONT
    for i, exp in enumerate(chain.get("expiries") or [], 1):
        ws2.cell(row=1 + i, column=1, value=exp)

    _autosize(ws)
    _autosize(ws2, min_width=14, max_width=20)
    ws.freeze_panes = "A5"
    ws.auto_filter.ref = f"A4:K{4 + max(len(opps), 1)}"

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def filename_stamp(prefix: str) -> str:
    return f"{prefix}_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
