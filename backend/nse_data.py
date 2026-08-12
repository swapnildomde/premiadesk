"""NSE option-chain client with demo fallback for offline / blocked access."""

from __future__ import annotations

import hashlib
import math
import random
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

import httpx

from .universe import get_stock, load_universe
from .atr import enrich_rows_with_atr

NSE_HOME = "https://www.nseindia.com"
OPTION_CHAIN_PAGE = f"{NSE_HOME}/option-chain"
CONTRACT_INFO = f"{NSE_HOME}/api/option-chain-contract-info"
OPTION_CHAIN_V3 = f"{NSE_HOME}/api/option-chain-v3"
OPTION_CHAIN_EQ_LEGACY = f"{NSE_HOME}/api/option-chain-equities"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Connection": "keep-alive",
    "Referer": OPTION_CHAIN_PAGE,
}

# Shared cache of live NSE expiry strings (DD-Mon-YYYY), refreshed from contract-info
_LIVE_EXPIRY_CACHE: Dict[str, List[str]] = {}
_GLOBAL_EXPIRY_HINT: List[str] = []


def normalize_expiry(value: str) -> str:
    """Normalize NSE expiry strings to DD-Mon-YYYY (e.g. 25-Aug-2026)."""
    if not value:
        return value
    value = value.strip()
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%b-%y"):
        try:
            return datetime.strptime(value, fmt).strftime("%d-%b-%Y")
        except ValueError:
            continue
    return value


class NSEClient:
    def __init__(self, timeout: float = 25.0) -> None:
        self.timeout = timeout
        self._client: Optional[httpx.AsyncClient] = None
        self._warm = False

    async def _ensure(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                headers=HEADERS,
                timeout=self.timeout,
                follow_redirects=True,
            )
        if not self._warm:
            try:
                # Home often 403; option-chain page sets usable cookies.
                await self._client.get(OPTION_CHAIN_PAGE)
                self._warm = True
            except Exception:
                self._warm = False
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
            self._warm = False

    async def fetch_expiries(self, symbol: str) -> List[str]:
        global _GLOBAL_EXPIRY_HINT
        symbol = symbol.upper().strip()
        if symbol in _LIVE_EXPIRY_CACHE:
            return _LIVE_EXPIRY_CACHE[symbol]

        client = await self._ensure()
        try:
            resp = await client.get(CONTRACT_INFO, params={"symbol": symbol})
            if resp.status_code != 200:
                self._warm = False
                client = await self._ensure()
                resp = await client.get(CONTRACT_INFO, params={"symbol": symbol})
            if resp.status_code == 200:
                data = resp.json()
                expiries = [normalize_expiry(e) for e in (data.get("expiryDates") or [])]
                expiries = [e for e in expiries if e]
                if expiries:
                    _LIVE_EXPIRY_CACHE[symbol] = expiries
                    _GLOBAL_EXPIRY_HINT = expiries[:3]
                    return expiries
        except Exception:
            pass
        return []

    async def fetch_option_chain(
        self, symbol: str, max_expiries: int = 3
    ) -> Optional[Dict[str, Any]]:
        """Fetch live NSE equity option chain via v3 API (all near expiries)."""
        symbol = symbol.upper().strip()
        client = await self._ensure()
        expiries = await self.fetch_expiries(symbol)
        if not expiries:
            # Legacy fallback
            try:
                resp = await client.get(OPTION_CHAIN_EQ_LEGACY, params={"symbol": symbol})
                if resp.status_code == 200:
                    data = resp.json()
                    if data.get("records", {}).get("data"):
                        return self._normalize_chain(data)
            except Exception:
                return None
            return None

        merged_rows: List[Dict[str, Any]] = []
        spot = 0.0
        timestamp = ""
        for exp in expiries[:max_expiries]:
            try:
                resp = await client.get(
                    OPTION_CHAIN_V3,
                    params={"type": "Equity", "symbol": symbol, "expiry": exp},
                )
                if resp.status_code != 200:
                    continue
                payload = resp.json()
                records = payload.get("records") or {}
                if not records.get("data"):
                    continue
                spot = float(records.get("underlyingValue") or spot or 0)
                timestamp = records.get("timestamp") or timestamp
                for row in records["data"]:
                    merged_rows.append(self._normalize_row(row, fallback_expiry=exp, spot=spot))
            except Exception:
                continue

        if not merged_rows:
            return None

        return {
            "records": {
                "expiryDates": expiries,
                "underlyingValue": spot,
                "data": merged_rows,
                "timestamp": timestamp or datetime.now().strftime("%d-%b-%Y %H:%M:%S"),
            },
            "filtered": {"data": merged_rows},
        }

    async def fetch_near_expiry_chain(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Faster path: nearest expiry only (for market-wide scanner)."""
        return await self.fetch_option_chain(symbol, max_expiries=1)

    def _normalize_row(
        self, row: Dict[str, Any], fallback_expiry: str, spot: float
    ) -> Dict[str, Any]:
        strike = row.get("strikePrice")
        exp = normalize_expiry(
            row.get("expiryDates")
            or row.get("expiryDate")
            or fallback_expiry
        )
        out: Dict[str, Any] = {
            "strikePrice": strike,
            "expiryDate": exp,
        }
        for side in ("CE", "PE"):
            leg = row.get(side)
            if not isinstance(leg, dict):
                continue
            leg_exp = normalize_expiry(leg.get("expiryDate") or exp)
            out[side] = {
                **leg,
                "strikePrice": leg.get("strikePrice", strike),
                "expiryDate": leg_exp,
                "impliedVolatility": float(leg.get("impliedVolatility") or 0),
                "lastPrice": float(leg.get("lastPrice") or 0),
                "openInterest": int(leg.get("openInterest") or 0),
                "changeinOpenInterest": int(leg.get("changeinOpenInterest") or 0),
                "totalTradedVolume": int(leg.get("totalTradedVolume") or 0),
                "underlyingValue": float(leg.get("underlyingValue") or spot or 0),
                # map v3 bid/ask aliases used by analyzer/UI if present
                "bidprice": leg.get("bidprice") or leg.get("buyPrice1") or 0,
                "askPrice": leg.get("askPrice") or leg.get("sellPrice1") or 0,
            }
        return out

    def _normalize_chain(self, data: Dict[str, Any]) -> Dict[str, Any]:
        records = data.get("records") or {}
        rows = []
        spot = float(records.get("underlyingValue") or 0)
        for row in records.get("data") or []:
            rows.append(self._normalize_row(row, fallback_expiry="", spot=spot))
        expiries = [normalize_expiry(e) for e in (records.get("expiryDates") or [])]
        records = {
            **records,
            "expiryDates": expiries,
            "data": rows,
        }
        data["records"] = records
        data["filtered"] = {"data": rows}
        return data


def live_expiry_hint() -> List[str]:
    """Best-known live NSE expiries (from last successful contract-info call)."""
    return list(_GLOBAL_EXPIRY_HINT)


def _seed(symbol: str) -> int:
    return int(hashlib.md5(symbol.encode()).hexdigest()[:8], 16)


def _next_thursday(from_day: Optional[date] = None) -> date:
    d = from_day or date.today()
    days_ahead = (3 - d.weekday()) % 7
    if days_ahead == 0:
        days_ahead = 7
    return d + timedelta(days=days_ahead)


def _month_end_thursday(from_day: Optional[date] = None) -> date:
    d = from_day or date.today()
    if d.month == 12:
        last = date(d.year + 1, 1, 1) - timedelta(days=1)
    else:
        last = date(d.year, d.month + 1, 1) - timedelta(days=1)
    while last.weekday() != 3:
        last -= timedelta(days=1)
    if last <= d:
        if d.month == 12:
            nm = date(d.year + 1, 2, 1) - timedelta(days=1)
        elif d.month == 11:
            nm = date(d.year + 1, 1, 1) - timedelta(days=1)
        else:
            nm = date(d.year, d.month + 2, 1) - timedelta(days=1)
        while nm.weekday() != 3:
            nm -= timedelta(days=1)
        return nm
    return last


def _base_price(symbol: str) -> float:
    prices = {
        "RELIANCE": 1385, "TCS": 3120, "HDFCBANK": 1685, "BHARTIARTL": 1620,
        "ICICIBANK": 1225, "INFY": 1485, "SBIN": 810, "LICI": 920,
        "ITC": 445, "HINDUNILVR": 2480, "LT": 3450, "BAJFINANCE": 7250,
        "HCLTECH": 1580, "AXISBANK": 1120, "MARUTI": 11850, "SUNPHARMA": 1720,
        "TITAN": 3380, "NTPC": 355, "ULTRACEMCO": 11200, "ADANIENT": 2480,
        "POWERGRID": 310, "ONGC": 255, "M&M": 2680, "BAJAJFINSV": 1680,
        "WIPRO": 265, "COALINDIA": 410, "TATASTEEL": 145, "NESTLEIND": 2280,
        "JSWSTEEL": 980, "ASIANPAINT": 2350, "ADANIPORTS": 1180, "TECHM": 1480,
        "GRASIM": 2480, "HINDALCO": 650, "CIPLA": 1420, "DRREDDY": 1185,
        "TATAMOTORS": 685, "APOLLOHOSP": 6850, "EICHERMOT": 5120, "DIVISLAB": 4850,
        "BAJAJ-AUTO": 8450, "HEROMOTOCO": 4250, "INDUSINDBK": 1070, "BRITANNIA": 5250,
        "TATACONSUM": 1095, "BPCL": 310, "HDFCLIFE": 555, "SBILIFE": 1520,
        "PIDILITIND": 2980, "HAVELLS": 1680, "DLF": 780, "VEDL": 445,
        "AMBUJACEM": 550, "GODREJCP": 1180, "SIEMENS": 5850, "INDIGO": 5120,
        "LTIM": 5250, "BEL": 285, "HAL": 4180, "IOC": 145,
        "BANKBARODA": 245, "PNB": 108, "CANBK": 125, "IRFC": 145,
        "RECLTD": 480, "PFC": 445, "GAIL": 185, "NMDC": 72,
        "SAIL": 125, "ZYDUSLIFE": 980, "LUPIN": 1980, "AUROPHARMA": 1180,
        "BIOCON": 345, "TORNTPHARM": 3180, "ALKEM": 4980, "PERSISTENT": 5250,
        "COFORGE": 6850, "MPHASIS": 2275, "OFSS": 10850, "POLYCAB": 5850,
        "DIXON": 12850, "VOLTAS": 1480, "CROMPTON": 385, "TVSMOTOR": 2480,
        "ASHOKLEY": 225, "MOTHERSON": 155, "BOSCHLTD": 32500, "MRF": 128500,
        "BALKRISIND": 2680, "CHOLAFIN": 1480, "MUTHOOTFIN": 1980, "SRF": 2570,
        "PIIND": 3850, "UPL": 545, "DABUR": 525, "MARICO": 645,
        "COLPAL": 2680, "PAGEIND": 41500, "NAUKRI": 6850, "ZOMATO": 245,
    }
    if symbol in prices:
        return float(prices[symbol])
    rng = random.Random(_seed(symbol))
    return round(rng.uniform(200, 4000), 2)


def _base_iv(symbol: str) -> float:
    """
    Realistic ATM IV baselines for NSE F&O names (typical range ~12–45%).
    These are illustrative until live NSE chain is available.
    """
    # Explicit ATM IV anchors for common names (approx market levels)
    anchors = {
        "SRF": 31.5, "RELIANCE": 18.5, "TCS": 17.0, "INFY": 22.0, "HDFCBANK": 16.5,
        "ICICIBANK": 18.0, "SBIN": 20.5, "ITC": 15.5, "TATASTEEL": 28.0,
        "ADANIENT": 36.0, "INDUSINDBK": 34.0, "INDIGO": 32.0, "ZOMATO": 35.0,
        "OFSS": 38.0, "MPHASIS": 33.0, "DIXON": 36.0, "BIOCON": 34.0,
        "BAJFINANCE": 27.0, "HDFCLIFE": 28.0, "CIPLA": 26.0, "DRREDDY": 27.0,
        "BEL": 30.0, "HAL": 32.0, "PNB": 29.0, "CANBK": 28.5, "IRFC": 31.0,
        "POLYCAB": 29.0, "NMDC": 30.0, "VEDL": 29.5, "SAIL": 31.0,
        "UPL": 33.0, "BANKBARODA": 27.5, "RECLTD": 28.0, "PFC": 28.5,
    }
    high_iv = {
        "ADANIENT", "INDUSINDBK", "INDIGO", "OFSS", "MPHASIS", "DIXON",
        "ZOMATO", "IRFC", "PNB", "CANBK", "BIOCON", "VEDL", "SAIL",
        "TATASTEEL", "JSWSTEEL", "BANKBARODA", "RECLTD", "PFC", "BEL",
        "HAL", "ASHOKLEY", "MOTHERSON", "UPL", "NMDC", "IOC",
        "BAJFINANCE", "BAJAJFINSV", "CHOLAFIN", "MUTHOOTFIN", "DLF",
        "ADANIPORTS", "POLYCAB", "COFORGE", "PERSISTENT", "TVSMOTOR",
        "CIPLA", "DRREDDY", "HDFCLIFE",
    }
    mid_iv = {
        "INFY", "TCS", "WIPRO", "TECHM", "HCLTECH", "LTIM", "SBIN",
        "AXISBANK", "ICICIBANK", "TATAMOTORS", "M&M", "ONGC", "BPCL",
        "COALINDIA", "GAIL", "POWERGRID", "NTPC", "HINDALCO", "AUROPHARMA",
        "LUPIN", "ZYDUSLIFE", "VOLTAS", "CROMPTON", "MARICO", "DABUR", "SRF",
    }
    rng = random.Random(_seed(symbol) + 7)
    if symbol in anchors:
        return round(anchors[symbol] + rng.uniform(-1.2, 1.2), 2)
    if symbol in high_iv:
        return round(rng.uniform(27, 38), 2)
    if symbol in mid_iv:
        return round(rng.uniform(20, 30), 2)
    return round(rng.uniform(14, 24), 2)


def _smile_iv(atm_iv: float, spot: float, strike: float, is_call: bool, rng: random.Random) -> float:
    """
    Mild equity skew: OTM puts a few points richer, far wings capped.
    Real NSE stock IVs rarely print 80–100% away from events.
    """
    m = (strike - spot) / spot if spot else 0.0
    if is_call:
        # OTM calls (m > 0): slight wing; ITM calls: near ATM
        skew = 22.0 * max(m, 0.0)  # 10% OTM call ≈ +2.2 pts
    else:
        # OTM puts (m < 0): put skew
        skew = 45.0 * max(-m, 0.0)  # 10% OTM put ≈ +4.5 pts
    # Tiny convexity so deep wings don't stay flat
    wing = 18.0 * (abs(m) ** 1.6)
    iv = atm_iv + skew + wing + rng.uniform(-0.7, 0.7)
    return round(min(max(iv, 8.0), 55.0), 2)


def _strike_step(spot: float) -> float:
    if spot < 100:
        return 2.5
    if spot < 500:
        return 5
    if spot < 1000:
        return 10
    if spot < 2500:
        return 20
    if spot < 5000:
        return 50
    if spot < 15000:
        return 100
    return 500


def _bs_approx_premium(spot: float, strike: float, iv: float, dte: int, is_call: bool) -> float:
    """Rough Black-Scholes-ish premium for demo purposes."""
    t = max(dte, 1) / 365.0
    sigma = max(iv, 1.0) / 100.0
    moneyness = (spot - strike) / spot
    intrinsic = max(spot - strike, 0) if is_call else max(strike - spot, 0)
    time_value = spot * sigma * math.sqrt(t) * 0.4
    # OTM decay
    if is_call and moneyness < 0:
        time_value *= math.exp(moneyness * 8)
    if not is_call and moneyness > 0:
        time_value *= math.exp(-moneyness * 8)
    # IV boost on premium
    time_value *= 0.85 + (iv / 100.0) * 0.6
    return round(max(intrinsic + time_value, 0.05), 2)


def _resolve_demo_expiries() -> List[date]:
    """Prefer live NSE expiry calendar; fall back to near monthly Thursdays."""
    hint = live_expiry_hint()
    out: List[date] = []
    for raw in hint[:3]:
        try:
            out.append(datetime.strptime(normalize_expiry(raw), "%d-%b-%Y").date())
        except ValueError:
            continue
    out = [d for d in out if d >= date.today()]
    if out:
        return out
    # Equity F&O: current + next monthly (no weekly stock options)
    current = _month_end_thursday()
    # next month after current
    probe = current + timedelta(days=28)
    nxt = _month_end_thursday(probe)
    if nxt <= current:
        nxt = _month_end_thursday(current + timedelta(days=32))
    return [current, nxt]


def generate_demo_chain(symbol: str) -> Dict[str, Any]:
    """Realistic synthetic option chain so the dashboard always works."""
    stock = get_stock(symbol) or {"symbol": symbol, "name": symbol, "lot_size": 100, "sector": "Other"}
    rng = random.Random(_seed(symbol) + date.today().toordinal())
    spot = _base_price(symbol) * (1 + rng.uniform(-0.015, 0.015))
    spot = round(spot, 2)
    atm_iv = _base_iv(symbol)
    step = _strike_step(spot)
    atm = round(spot / step) * step

    expiry_dates = _resolve_demo_expiries()
    expiry_labels = [d.strftime("%d-%b-%Y") for d in expiry_dates]

    records_data: List[Dict[str, Any]] = []
    for exp_date in expiry_dates:
        dte = max((exp_date - date.today()).days, 1)
        exp_label = exp_date.strftime("%d-%b-%Y")
        strikes = [atm + i * step for i in range(-8, 9)]
        for strike in strikes:
            dist = abs(strike - spot) / spot
            ce_iv = _smile_iv(atm_iv, spot, strike, True, rng)
            pe_iv = _smile_iv(atm_iv, spot, strike, False, rng)

            ce_ltp = _bs_approx_premium(spot, strike, ce_iv, dte, True)
            pe_ltp = _bs_approx_premium(spot, strike, pe_iv, dte, False)
            ce_oi = int(rng.randint(500, 25000) * (1.4 - min(dist * 4, 1.2)))
            pe_oi = int(rng.randint(500, 25000) * (1.4 - min(dist * 4, 1.2)))
            ce_vol = int(ce_oi * rng.uniform(0.05, 0.45))
            pe_vol = int(pe_oi * rng.uniform(0.05, 0.45))

            records_data.append(
                {
                    "strikePrice": strike,
                    "expiryDate": exp_label,
                    "CE": {
                        "strikePrice": strike,
                        "expiryDate": exp_label,
                        "underlying": symbol,
                        "identifier": f"OPTSTK{symbol}{exp_label}CE{strike}",
                        "openInterest": ce_oi,
                        "changeinOpenInterest": rng.randint(-2000, 4000),
                        "totalTradedVolume": ce_vol,
                        "impliedVolatility": ce_iv,
                        "lastPrice": ce_ltp,
                        "bidprice": round(ce_ltp * 0.98, 2),
                        "askPrice": round(ce_ltp * 1.02, 2),
                        "underlyingValue": spot,
                    },
                    "PE": {
                        "strikePrice": strike,
                        "expiryDate": exp_label,
                        "underlying": symbol,
                        "identifier": f"OPTSTK{symbol}{exp_label}PE{strike}",
                        "openInterest": pe_oi,
                        "changeinOpenInterest": rng.randint(-2000, 4000),
                        "totalTradedVolume": pe_vol,
                        "impliedVolatility": pe_iv,
                        "lastPrice": pe_ltp,
                        "bidprice": round(pe_ltp * 0.98, 2),
                        "askPrice": round(pe_ltp * 1.02, 2),
                        "underlyingValue": spot,
                    },
                }
            )

    return {
        "records": {
            "expiryDates": expiry_labels,
            "underlyingValue": spot,
            "data": records_data,
            "timestamp": f"{date.today().isoformat()} demo",
        },
        "filtered": {"data": records_data},
        "_meta": {
            "source": "demo",
            "symbol": symbol,
            "name": stock.get("name", symbol),
            "lot_size": stock.get("lot_size", 100),
            "sector": stock.get("sector", "Other"),
            "atm_iv": atm_iv,
        },
    }


async def get_chain(client: NSEClient, symbol: str, prefer_live: bool = True) -> Dict[str, Any]:
    symbol = symbol.upper().strip()
    stock = get_stock(symbol)
    # Always refresh expiry calendar from NSE when possible (even if full chain fails later)
    try:
        await client.fetch_expiries(symbol)
    except Exception:
        pass
    if prefer_live:
        live = await client.fetch_option_chain(symbol)
        if live:
            live["_meta"] = {
                "source": "nse",
                "symbol": symbol,
                "name": (stock or {}).get("name", symbol),
                "lot_size": (stock or {}).get("lot_size", 100),
                "sector": (stock or {}).get("sector", "Other"),
                "timestamp": (live.get("records") or {}).get("timestamp"),
            }
            return live
    demo = generate_demo_chain(symbol)
    return demo


def universe_snapshot() -> List[Dict[str, Any]]:
    """Quick ATM IV snapshot across top 100 for the scanner table."""
    rows = []
    hint = live_expiry_hint()
    if hint:
        try:
            near = datetime.strptime(normalize_expiry(hint[0]), "%d-%b-%Y").date()
            dte_default = max((near - date.today()).days, 1)
        except ValueError:
            dte_default = max((_month_end_thursday() - date.today()).days, 7)
    else:
        dte_default = max((_month_end_thursday() - date.today()).days, 7)

    for stock in load_universe():
        sym = stock["symbol"]
        spot = _base_price(sym)
        atm_iv = _base_iv(sym)
        rng = random.Random(_seed(sym) + date.today().toordinal())
        spot = round(spot * (1 + rng.uniform(-0.01, 0.01)), 2)
        # Approximate near-OTM premiums for selling score
        step = _strike_step(spot)
        atm = round(spot / step) * step
        otm_call = atm + 2 * step
        otm_put = atm - 2 * step
        dte = dte_default
        ce_iv = _smile_iv(atm_iv, spot, otm_call, True, rng)
        pe_iv = _smile_iv(atm_iv, spot, otm_put, False, rng)
        ce_prem = _bs_approx_premium(spot, otm_call, ce_iv, dte, True)
        pe_prem = _bs_approx_premium(spot, otm_put, pe_iv, dte, False)
        lot = stock["lot_size"]
        best_side = "PE" if pe_iv >= ce_iv else "CE"
        best_iv = max(ce_iv, pe_iv)
        best_prem = pe_prem if best_side == "PE" else ce_prem
        premium_per_lot = round(best_prem * lot, 2)
        return_on_margin_proxy = round((best_prem / spot) * 100, 3)
        mcap = float(stock.get("market_cap_cr") or 0)
        rows.append(
            {
                "symbol": sym,
                "name": stock["name"],
                "sector": stock["sector"],
                "lot_size": lot,
                "market_cap_cr": mcap,
                "market_cap_bucket": stock.get("market_cap_bucket") or "Mid Cap",
                "spot": spot,
                "atm_iv": round(atm_iv, 2),
                "ce_iv_otm": ce_iv,
                "pe_iv_otm": pe_iv,
                "best_side": best_side,
                "best_iv": best_iv,
                "best_premium": best_prem,
                "premium_per_lot": premium_per_lot,
                "premium_yield_pct": return_on_margin_proxy,
                "high_iv": best_iv >= 25,
                "iv_bucket": (
                    "elevated" if best_iv >= 40 else "high" if best_iv >= 25 else "normal"
                ),
                "dte": dte,
                "otm_call_strike": otm_call,
                "otm_put_strike": otm_put,
                "data_source": "demo",
                "atr": None,
                "atr_pct": None,
                "atr_period": 21,
                "avg_daily_range_pct": None,
            }
        )
    rows.sort(key=lambda r: r["best_iv"], reverse=True)
    return rows


_SCAN_CACHE: Dict[str, Any] = {"ts": 0.0, "rows": [], "live_count": 0, "timestamp": ""}
_SCAN_CACHE_TTL = 10 * 60  # seconds


def _atm_otm_from_chain(chain: Dict[str, Any], stock: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Build one scanner row from a live NSE chain (nearest expiry preferred)."""
    records = chain.get("records") or {}
    data = records.get("data") or []
    spot = float(records.get("underlyingValue") or 0)
    if not spot or not data:
        return None

    expiries = records.get("expiryDates") or []
    near_exp = expiries[0] if expiries else None
    step = _strike_step(spot)
    atm = round(spot / step) * step
    # Prefer ~1–2 steps OTM for selling premium
    target_call = atm + 2 * step
    target_put = atm - 2 * step

    def _pick(side: str, target: float) -> Dict[str, Any]:
        best = None
        best_dist = 1e18
        for row in data:
            exp = row.get("expiryDate") or near_exp
            if near_exp and exp and normalize_expiry(str(exp)) != normalize_expiry(str(near_exp)):
                continue
            strike = float(row.get("strikePrice") or 0)
            leg = row.get(side) or {}
            iv = float(leg.get("impliedVolatility") or 0)
            ltp = float(leg.get("lastPrice") or 0)
            if iv <= 0 and ltp <= 0:
                continue
            dist = abs(strike - target)
            # Prefer strikes with real IV
            score = dist - (0.01 if iv > 0 else 0)
            if score < best_dist:
                best_dist = score
                best = {
                    "strike": strike,
                    "iv": iv if iv > 0 else 0.0,
                    "premium": ltp,
                    "oi": int(leg.get("openInterest") or 0),
                    "volume": int(leg.get("totalTradedVolume") or 0),
                    "expiry": normalize_expiry(str(exp or near_exp or "")),
                }
        return best or {}

    # ATM IV: closest strike with IV on either side
    atm_iv = 0.0
    atm_dist = 1e18
    for row in data:
        exp = row.get("expiryDate") or near_exp
        if near_exp and exp and normalize_expiry(str(exp)) != normalize_expiry(str(near_exp)):
            continue
        strike = float(row.get("strikePrice") or 0)
        for side in ("CE", "PE"):
            leg = row.get(side) or {}
            iv = float(leg.get("impliedVolatility") or 0)
            if iv <= 0:
                continue
            dist = abs(strike - atm)
            if dist < atm_dist:
                atm_dist = dist
                atm_iv = iv

    ce = _pick("CE", target_call)
    pe = _pick("PE", target_put)
    ce_iv = float(ce.get("iv") or 0)
    pe_iv = float(pe.get("iv") or 0)
    if atm_iv <= 0:
        atm_iv = max(ce_iv, pe_iv)
    if atm_iv <= 0 and ce_iv <= 0 and pe_iv <= 0:
        return None

    # Choose best selling side by IV among OTM legs with premium
    candidates = []
    if ce_iv > 0 and float(ce.get("premium") or 0) > 0:
        candidates.append(("CE", ce))
    if pe_iv > 0 and float(pe.get("premium") or 0) > 0:
        candidates.append(("PE", pe))
    if not candidates:
        # fall back to whichever has IV
        if ce_iv >= pe_iv and ce:
            candidates.append(("CE", ce))
        elif pe:
            candidates.append(("PE", pe))
    if not candidates:
        return None

    best_side, best_leg = max(candidates, key=lambda x: float(x[1].get("iv") or 0))
    best_iv = float(best_leg.get("iv") or 0)
    best_prem = float(best_leg.get("premium") or 0)
    lot = int(stock.get("lot_size") or 100)
    premium_per_lot = round(best_prem * lot, 2)
    yield_pct = round((best_prem / spot) * 100, 3) if spot else 0.0

    exp = best_leg.get("expiry") or (near_exp or "")
    try:
        dte = max((datetime.strptime(normalize_expiry(exp), "%d-%b-%Y").date() - date.today()).days, 0)
    except Exception:
        dte = 0

    return {
        "symbol": stock["symbol"],
        "name": stock.get("name", stock["symbol"]),
        "sector": stock.get("sector", "Other"),
        "lot_size": lot,
        "market_cap_cr": float(stock.get("market_cap_cr") or 0),
        "market_cap_bucket": stock.get("market_cap_bucket") or "Mid Cap",
        "spot": spot,
        "atm_iv": round(atm_iv, 2),
        "ce_iv_otm": round(ce_iv, 2),
        "pe_iv_otm": round(pe_iv, 2),
        "best_side": best_side,
        "best_iv": round(best_iv, 2),
        "best_premium": best_prem,
        "premium_per_lot": premium_per_lot,
        "premium_yield_pct": yield_pct,
        "high_iv": best_iv >= 25,
        "iv_bucket": (
            "elevated" if best_iv >= 40 else "high" if best_iv >= 25 else "normal"
        ),
        "dte": dte,
        "otm_call_strike": float(ce.get("strike") or target_call),
        "otm_put_strike": float(pe.get("strike") or target_put),
        "expiry": exp,
        "data_source": "nse",
        "timestamp": records.get("timestamp"),
        "atr": None,
        "atr_pct": None,
        "atr_period": 21,
        "avg_daily_range_pct": None,
    }


async def live_universe_snapshot(
    client: NSEClient,
    *,
    force: bool = False,
    concurrency: int = 6,
) -> Dict[str, Any]:
    """
    Pull nearest-expiry NSE chains for Top 100 and build scanner rows.
    Cached for a few minutes because a full scan is network-heavy.
    """
    import asyncio
    import time

    now = time.time()
    if (
        not force
        and _SCAN_CACHE["rows"]
        and now - float(_SCAN_CACHE["ts"]) < _SCAN_CACHE_TTL
    ):
        rows = list(_SCAN_CACHE["rows"])
        if any(r.get("atr_pct") is None for r in rows):
            await enrich_rows_with_atr(rows)
            _SCAN_CACHE["rows"] = rows
        return {
            "rows": rows,
            "live_count": _SCAN_CACHE["live_count"],
            "demo_count": len(rows) - int(_SCAN_CACHE["live_count"]),
            "source": "nse-cache",
            "timestamp": _SCAN_CACHE.get("timestamp") or "",
            "cached": True,
        }

    sem = asyncio.Semaphore(concurrency)
    universe = load_universe()
    live_rows: List[Dict[str, Any]] = []
    demo_needed: List[Dict[str, Any]] = []
    stamp = ""

    async def one(stock: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        nonlocal stamp
        async with sem:
            try:
                chain = await client.fetch_near_expiry_chain(stock["symbol"])
                if not chain:
                    return None
                row = _atm_otm_from_chain(chain, stock)
                if row and row.get("timestamp"):
                    stamp = row["timestamp"] or stamp
                return row
            except Exception:
                return None

    results = await asyncio.gather(*(one(s) for s in universe))
    for stock, row in zip(universe, results):
        if row:
            live_rows.append(row)
        else:
            demo_needed.append(stock)

    # Fill gaps with calibrated demo so UI still has 100 names
    if demo_needed:
        demo_map = {r["symbol"]: r for r in universe_snapshot()}
        for stock in demo_needed:
            fallback = demo_map.get(stock["symbol"])
            if fallback:
                live_rows.append(fallback)

    live_rows.sort(key=lambda r: r.get("best_iv", 0), reverse=True)
    # Monthly ATR% (21-day Wilder ATR / close)
    await enrich_rows_with_atr(live_rows)

    live_count = sum(1 for r in live_rows if r.get("data_source") == "nse")
    _SCAN_CACHE["ts"] = now
    _SCAN_CACHE["rows"] = live_rows
    _SCAN_CACHE["live_count"] = live_count
    _SCAN_CACHE["timestamp"] = stamp

    return {
        "rows": live_rows,
        "live_count": live_count,
        "demo_count": len(live_rows) - live_count,
        "source": "nse" if live_count else "demo",
        "timestamp": stamp,
        "cached": False,
    }
