"""Option Selling Dashboard — Top 100 F&O High-IV scanner."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .analyzer import HIGH_IV_THRESHOLD, extract_opportunities, filter_scanner
from .email_report import DEFAULT_TO, email_status, send_report_email
from .excel_export import build_chain_workbook, build_scan_workbook, filename_stamp
from .nse_data import NSEClient, get_chain, live_universe_snapshot, universe_snapshot
from .universe import get_symbols, load_universe, market_cap_buckets, sectors
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
load_dotenv(ROOT / ".env")


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.nse = NSEClient()
    # Prime live NSE expiry calendar at startup
    try:
        await app.state.nse.fetch_expiries("SRF")
    except Exception:
        pass
    yield
    await app.state.nse.close()


app = FastAPI(
    title="Option Selling Dashboard",
    description="High-IV opportunity scanner for NSE Top 100 F&O",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "universe": len(load_universe()), "high_iv_threshold": HIGH_IV_THRESHOLD}


@app.get("/api/universe")
async def universe() -> dict[str, Any]:
    return {
        "count": len(load_universe()),
        "stocks": load_universe(),
        "symbols": get_symbols(),
        "sectors": sectors(),
        "market_cap_buckets": market_cap_buckets(),
        "high_iv_threshold": HIGH_IV_THRESHOLD,
    }


@app.get("/api/scan")
async def scan(
    min_iv: float = Query(HIGH_IV_THRESHOLD, ge=0, le=200),
    sector: str = Query("ALL"),
    symbol: str = Query("ALL"),
    side: str = Query("ALL", pattern="^(ALL|CE|PE)$"),
    market_cap: str = Query("ALL"),
    min_price: float = Query(0, ge=0),
    max_price: float = Query(0, ge=0, description="0 means no max"),
    min_atr_pct: float = Query(0, ge=0, description="Min monthly ATR%"),
    max_atr_pct: float = Query(0, ge=0, description="Max monthly ATR%; 0 = no max"),
    sort_by: str = Query(
        "best_iv",
        description="best_iv | price_desc | price_asc | market_cap | market_cap_asc | yield | premium | atr | atr_asc",
    ),
    only_high_iv: bool = Query(True),
    live: bool = Query(True, description="Pull live NSE ATM/OTM IV for Top 100"),
    refresh: bool = Query(False, description="Bypass scanner cache"),
) -> dict[str, Any]:
    if live:
        snap = await live_universe_snapshot(app.state.nse, force=refresh)
        rows = snap["rows"]
        meta = {
            "data_source": snap["source"],
            "live_count": snap["live_count"],
            "demo_count": snap["demo_count"],
            "timestamp": snap.get("timestamp"),
            "cached": snap.get("cached", False),
        }
    else:
        from .atr import enrich_rows_with_atr

        rows = universe_snapshot()
        await enrich_rows_with_atr(rows)
        meta = {
            "data_source": "demo",
            "live_count": 0,
            "demo_count": len(rows),
            "timestamp": None,
            "cached": False,
        }

    filtered = filter_scanner(
        rows,
        min_iv=min_iv,
        sector=sector,
        symbol=symbol,
        side=side,
        market_cap=market_cap,
        min_price=min_price if min_price > 0 else None,
        max_price=max_price if max_price > 0 else None,
        min_atr_pct=min_atr_pct if min_atr_pct > 0 else None,
        max_atr_pct=max_atr_pct if max_atr_pct > 0 else None,
        sort_by=sort_by,
        only_high_iv=only_high_iv,
    )
    return {
        "threshold": min_iv,
        "sort_by": sort_by,
        "min_price": min_price,
        "max_price": max_price,
        "total_universe": len(rows),
        "matched": len(filtered),
        "high_iv_count": sum(1 for r in rows if r["high_iv"]),
        "avg_iv": round(sum(r["atm_iv"] for r in rows) / len(rows), 2) if rows else 0,
        "rows": filtered,
        **meta,
    }


@app.get("/api/chain/{symbol}")
async def chain(
    symbol: str,
    min_iv: float = Query(HIGH_IV_THRESHOLD, ge=0, le=200),
    side: str = Query("ALL", pattern="^(ALL|CE|PE)$"),
    moneyness: str = Query("ALL", pattern="^(ALL|ATM|OTM|ITM)$"),
    min_premium: float = Query(0.0, ge=0),
    max_distance_pct: float = Query(15.0, ge=0.5, le=50),
    expiry: Optional[str] = Query(None),
    live: bool = Query(True, description="Try NSE live chain first; falls back to calibrated demo"),
) -> dict[str, Any]:
    raw = await get_chain(app.state.nse, symbol, prefer_live=live)
    result = extract_opportunities(
        raw,
        min_iv=min_iv,
        side=side,
        moneyness=moneyness,
        min_premium=min_premium,
        max_distance_pct=max_distance_pct,
        expiry=expiry,
    )
    result["timestamp"] = (raw.get("_meta") or {}).get("timestamp") or (
        (raw.get("records") or {}).get("timestamp")
    )
    return result


@app.get("/api/expiries/{symbol}")
async def expiries(symbol: str) -> dict[str, Any]:
    dates = await app.state.nse.fetch_expiries(symbol)
    return {"symbol": symbol.upper(), "expiries": dates, "source": "nse" if dates else "none"}


class EmailReportRequest(BaseModel):
    to: str = Field(default=DEFAULT_TO)
    min_iv: float = Field(default=HIGH_IV_THRESHOLD, ge=0, le=200)
    sector: str = "ALL"
    symbol: str = "ALL"
    side: str = "ALL"
    market_cap: str = "ALL"
    min_price: float = 0
    max_price: float = 0
    min_atr_pct: float = 0
    max_atr_pct: float = 0
    sort_by: str = "best_iv"
    only_high_iv: bool = True


@app.get("/api/email/status")
async def email_cfg() -> dict[str, Any]:
    return email_status()


@app.post("/api/email/report")
async def email_report(body: EmailReportRequest) -> dict[str, Any]:
    to = (body.to or DEFAULT_TO).strip()
    if "@" not in to:
        return {"ok": False, "error": "Invalid email address"}

    scan = await _scan_payload(
        min_iv=body.min_iv,
        sector=body.sector,
        symbol=body.symbol,
        side=body.side,
        market_cap=body.market_cap,
        min_price=body.min_price,
        max_price=body.max_price,
        min_atr_pct=body.min_atr_pct,
        max_atr_pct=body.max_atr_pct,
        sort_by=body.sort_by,
        only_high_iv=body.only_high_iv,
    )
    return send_report_email(scan, to_addr=to)


async def _scan_payload(
    *,
    min_iv: float,
    sector: str,
    symbol: str,
    side: str,
    market_cap: str,
    min_price: float,
    max_price: float,
    min_atr_pct: float = 0,
    max_atr_pct: float = 0,
    sort_by: str,
    only_high_iv: bool,
    live: bool = True,
    include_full: bool = False,
) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if live:
        snap = await live_universe_snapshot(app.state.nse, force=False)
        rows = snap["rows"]
        meta = {
            "data_source": snap.get("source"),
            "live_count": snap.get("live_count"),
            "demo_count": snap.get("demo_count"),
            "timestamp": snap.get("timestamp"),
            "cached": snap.get("cached", False),
        }
    else:
        from .atr import enrich_rows_with_atr

        rows = universe_snapshot()
        await enrich_rows_with_atr(rows)
        meta = {
            "data_source": "demo",
            "live_count": 0,
            "demo_count": len(rows),
            "timestamp": None,
            "cached": False,
        }

    # Full universe sorted the same way (no IV/sector filters) for complete Excel
    if include_full:
        full_rows = filter_scanner(
            rows,
            min_iv=0,
            sector="ALL",
            symbol="ALL",
            side="ALL",
            market_cap="ALL",
            min_price=None,
            max_price=None,
            min_atr_pct=None,
            max_atr_pct=None,
            sort_by=sort_by,
            only_high_iv=False,
        )
    else:
        full_rows = rows

    filtered = filter_scanner(
        rows,
        min_iv=min_iv,
        sector=sector,
        symbol=symbol,
        side=side,
        market_cap=market_cap,
        min_price=min_price if min_price > 0 else None,
        max_price=max_price if max_price > 0 else None,
        min_atr_pct=min_atr_pct if min_atr_pct > 0 else None,
        max_atr_pct=max_atr_pct if max_atr_pct > 0 else None,
        sort_by=sort_by,
        only_high_iv=only_high_iv,
    )
    return {
        "threshold": min_iv,
        "sort_by": sort_by,
        "total_universe": len(rows),
        "matched": len(filtered),
        "high_iv_count": sum(1 for r in rows if r["high_iv"]),
        "avg_iv": round(sum(r["atm_iv"] for r in rows) / len(rows), 2) if rows else 0,
        "rows": filtered,
        "full_rows": full_rows,
        "include_filtered_sheet": True,
        **meta,
    }


@app.get("/api/export/scan.xlsx")
async def export_scan_xlsx(
    min_iv: float = Query(HIGH_IV_THRESHOLD, ge=0, le=200),
    sector: str = Query("ALL"),
    symbol: str = Query("ALL"),
    side: str = Query("ALL", pattern="^(ALL|CE|PE)$"),
    market_cap: str = Query("ALL"),
    min_price: float = Query(0, ge=0),
    max_price: float = Query(0, ge=0),
    min_atr_pct: float = Query(0, ge=0),
    max_atr_pct: float = Query(0, ge=0),
    sort_by: str = Query("best_iv"),
    only_high_iv: bool = Query(True),
    live: bool = Query(True),
) -> StreamingResponse:
    """Export scanner rows matching current dashboard filters (full column set)."""
    scan = await _scan_payload(
        min_iv=min_iv,
        sector=sector,
        symbol=symbol,
        side=side,
        market_cap=market_cap,
        min_price=min_price,
        max_price=max_price,
        min_atr_pct=min_atr_pct,
        max_atr_pct=max_atr_pct,
        sort_by=sort_by,
        only_high_iv=only_high_iv,
        live=live,
        include_full=False,
    )
    buf = build_scan_workbook(scan)
    name = filename_stamp("PremiaDesk_Filtered_Scanner")
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@app.get("/api/export/chain/{symbol}.xlsx")
async def export_chain_xlsx(
    symbol: str,
    min_iv: float = Query(HIGH_IV_THRESHOLD, ge=0, le=200),
    side: str = Query("ALL", pattern="^(ALL|CE|PE)$"),
    moneyness: str = Query("ALL", pattern="^(ALL|ATM|OTM|ITM)$"),
    min_premium: float = Query(0.0, ge=0),
    max_distance_pct: float = Query(15.0, ge=0.5, le=50),
    expiry: Optional[str] = Query(None),
    live: bool = Query(True),
) -> StreamingResponse:
    raw = await get_chain(app.state.nse, symbol, prefer_live=live)
    result = extract_opportunities(
        raw,
        min_iv=min_iv,
        side=side,
        moneyness=moneyness,
        min_premium=min_premium,
        max_distance_pct=max_distance_pct,
        expiry=expiry,
    )
    result["timestamp"] = (raw.get("_meta") or {}).get("timestamp") or (
        (raw.get("records") or {}).get("timestamp")
    )
    buf = build_chain_workbook(result)
    name = filename_stamp(f"PremiaDesk_{symbol.upper()}_Strikes")
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(FRONTEND / "index.html")


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")
