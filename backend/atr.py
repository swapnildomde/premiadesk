"""Monthly ATR% from daily OHLC (Groww primary, Yahoo fallback)."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

# ~1 trading month
ATR_PERIOD = 21
CACHE_TTL = 6 * 60 * 60  # 6 hours

_ATR_CACHE: Dict[str, Dict[str, Any]] = {}
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}


def groww_symbol(nse_symbol: str) -> str:
    return nse_symbol.upper().strip()


def yahoo_symbol(nse_symbol: str) -> str:
    sym = nse_symbol.upper().strip()
    specials = {
        "M&M": "M&M.NS",
        "BAJAJ-AUTO": "BAJAJ-AUTO.NS",
        "L&TFH": "L&TFH.NS",
    }
    if sym in specials:
        return specials[sym]
    return f"{sym}.NS"


def _wilder_atr(highs: List[float], lows: List[float], closes: List[float], period: int = ATR_PERIOD) -> Optional[float]:
    n = len(closes)
    if n < period + 1 or len(highs) != n or len(lows) != n:
        return None

    trs: List[float] = []
    for i in range(1, n):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr)

    if len(trs) < period:
        return None

    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = ((atr * (period - 1)) + tr) / period
    return atr


async def _fetch_groww_ohlc(symbol: str, client: httpx.AsyncClient) -> List[Tuple[float, float, float]]:
    """Groww daily candles: [ts, o, h, l, c, v]."""
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - 150 * 86400 * 1000
    url = (
        "https://groww.in/v1/api/charting_service/v2/chart/exchange/NSE/"
        f"segment/CASH/{groww_symbol(symbol)}"
    )
    params = {
        "intervalInMinutes": 1440,
        "startTimeInMillis": start_ms,
        "endTimeInMillis": end_ms,
    }
    resp = await client.get(url, params=params)
    if resp.status_code != 200:
        return []
    try:
        payload = resp.json()
    except Exception:
        return []
    candles = payload.get("candles") or []
    out: List[Tuple[float, float, float]] = []
    for row in candles:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        # [ts, open, high, low, close, volume]
        h, l, c = row[2], row[3], row[4]
        if h is None or l is None or c is None:
            continue
        out.append((float(h), float(l), float(c)))
    return out


async def _fetch_yahoo_ohlc(symbol: str, client: httpx.AsyncClient) -> List[Tuple[float, float, float]]:
    ticker = yahoo_symbol(symbol)
    params = {"interval": "1d", "range": "3mo"}
    for host in ("https://query1.finance.yahoo.com", "https://query2.finance.yahoo.com"):
        url = f"{host}/v8/finance/chart/{ticker}"
        for attempt in range(2):
            resp = await client.get(url, params=params)
            if resp.status_code == 429:
                await asyncio.sleep(0.8 * (attempt + 1))
                continue
            if resp.status_code != 200:
                break
            try:
                payload = resp.json()
            except Exception:
                break
            result = (payload.get("chart") or {}).get("result") or []
            if not result:
                break
            q = (result[0].get("indicators") or {}).get("quote") or []
            if not q:
                break
            quote = q[0]
            highs = quote.get("high") or []
            lows = quote.get("low") or []
            closes = quote.get("close") or []
            out: List[Tuple[float, float, float]] = []
            for h, l, c in zip(highs, lows, closes):
                if h is None or l is None or c is None:
                    continue
                out.append((float(h), float(l), float(c)))
            if out:
                return out
            break
    return []


async def fetch_daily_ohlc(symbol: str, client: Optional[httpx.AsyncClient] = None) -> List[Tuple[float, float, float]]:
    own = client is None
    if own:
        client = httpx.AsyncClient(headers=_HEADERS, timeout=25.0, follow_redirects=True)
    try:
        out = await _fetch_groww_ohlc(symbol, client)
        if out:
            return out
        return await _fetch_yahoo_ohlc(symbol, client)
    except Exception:
        return []
    finally:
        if own and client is not None:
            await client.aclose()


def atr_pct_from_ohlc(ohlc: List[Tuple[float, float, float]], period: int = ATR_PERIOD) -> Optional[Dict[str, float]]:
    if not ohlc:
        return None
    highs = [x[0] for x in ohlc]
    lows = [x[1] for x in ohlc]
    closes = [x[2] for x in ohlc]
    atr = _wilder_atr(highs, lows, closes, period=period)
    if atr is None or closes[-1] <= 0:
        return None
    close = closes[-1]
    atr_pct = (atr / close) * 100.0
    window = ohlc[-period:] if len(ohlc) >= period else ohlc
    daily_ranges = [((h - l) / c) * 100.0 for h, l, c in window if c > 0]
    avg_daily_range_pct = sum(daily_ranges) / len(daily_ranges) if daily_ranges else 0.0
    return {
        "atr": round(atr, 2),
        "atr_pct": round(atr_pct, 2),
        "atr_period": float(period),
        "close": round(close, 2),
        "avg_daily_range_pct": round(avg_daily_range_pct, 2),
    }


async def get_monthly_atr_pct(symbol: str, client: Optional[httpx.AsyncClient] = None) -> Optional[Dict[str, float]]:
    sym = symbol.upper().strip()
    cached = _ATR_CACHE.get(sym)
    now = time.time()
    if cached and now - float(cached.get("_ts", 0)) < CACHE_TTL:
        return {k: v for k, v in cached.items() if not k.startswith("_")}

    ohlc = await fetch_daily_ohlc(sym, client=client)
    stats = atr_pct_from_ohlc(ohlc, period=ATR_PERIOD)
    if not stats:
        return None
    _ATR_CACHE[sym] = {**stats, "_ts": now}
    return stats


async def enrich_rows_with_atr(rows: List[Dict[str, Any]], concurrency: int = 6) -> List[Dict[str, Any]]:
    """Attach monthly ATR% fields onto scanner rows (in-place + return)."""
    sem = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient(headers=_HEADERS, timeout=25.0, follow_redirects=True) as client:

        async def one(row: Dict[str, Any]) -> None:
            async with sem:
                stats = await get_monthly_atr_pct(row["symbol"], client=client)
                if stats:
                    row["atr"] = stats["atr"]
                    row["atr_pct"] = stats["atr_pct"]
                    row["atr_period"] = int(stats["atr_period"])
                    row["avg_daily_range_pct"] = stats["avg_daily_range_pct"]
                else:
                    row.setdefault("atr", None)
                    row.setdefault("atr_pct", None)
                    row.setdefault("atr_period", ATR_PERIOD)
                    row.setdefault("avg_daily_range_pct", None)

        await asyncio.gather(*(one(r) for r in rows))
    return rows
