"""High-IV spot detection and option-selling opportunity scoring."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional


HIGH_IV_THRESHOLD = 25.0


def _parse_expiry(expiry: str) -> Optional[datetime]:
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d", "%d-%b-%y", "%d/%m/%Y"):
        try:
            return datetime.strptime(expiry, fmt)
        except ValueError:
            continue
    return None


def _norm_expiry(expiry: str) -> str:
    dt = _parse_expiry(expiry)
    return dt.strftime("%d-%b-%Y") if dt else (expiry or "")


def _leg(row: Dict[str, Any], side: str) -> Optional[Dict[str, Any]]:
    leg = row.get(side)
    if not leg or not isinstance(leg, dict):
        return None
    if leg.get("lastPrice") is None and leg.get("impliedVolatility") is None:
        return None
    return leg


def moneyness_label(spot: float, strike: float, side: str) -> str:
    if spot <= 0:
        return "NA"
    pct = ((strike - spot) / spot) * 100
    if side == "CE":
        if abs(pct) <= 1.0:
            return "ATM"
        return "OTM" if pct > 0 else "ITM"
    if abs(pct) <= 1.0:
        return "ATM"
    return "OTM" if pct < 0 else "ITM"


def distance_pct(spot: float, strike: float) -> float:
    if spot <= 0:
        return 0.0
    return round(abs(strike - spot) / spot * 100, 2)


def selling_score(
    iv: float,
    premium: float,
    spot: float,
    oi: int,
    volume: int,
    money: str,
    dist_pct: float,
) -> float:
    """
    Higher score = better short-premium candidate.
    Favours: high IV, decent premium yield, liquidity, OTM/ATM (not deep ITM).
    """
    if iv < HIGH_IV_THRESHOLD:
        return 0.0
    iv_pts = min((iv - HIGH_IV_THRESHOLD) / 35.0, 1.0) * 40
    yield_pct = (premium / spot * 100) if spot else 0
    yield_pts = min(yield_pct / 3.0, 1.0) * 25
    liq = min((oi / 8000) * 0.6 + (volume / 2000) * 0.4, 1.0) * 20
    if money == "ITM":
        money_pts = 2
    elif money == "ATM":
        money_pts = 10
    else:
        # Sweet spot ~2–8% OTM for credit spreads / naked selling
        if 1.5 <= dist_pct <= 8:
            money_pts = 15
        elif dist_pct < 1.5:
            money_pts = 11
        else:
            money_pts = 7
    return round(iv_pts + yield_pts + liq + money_pts, 1)


def extract_opportunities(
    chain: Dict[str, Any],
    *,
    min_iv: float = HIGH_IV_THRESHOLD,
    side: str = "ALL",
    moneyness: str = "ALL",
    min_premium: float = 0.0,
    max_distance_pct: float = 15.0,
    expiry: Optional[str] = None,
) -> Dict[str, Any]:
    records = chain.get("records", {})
    data = records.get("data") or chain.get("filtered", {}).get("data") or []
    spot = float(records.get("underlyingValue") or 0)
    meta = chain.get("_meta", {})
    lot = int(meta.get("lot_size") or 100)
    symbol = meta.get("symbol") or ""
    name = meta.get("name") or symbol
    sector = meta.get("sector") or ""

    # Infer spot from first leg if missing
    if not spot and data:
        for row in data:
            for s in ("CE", "PE"):
                leg = _leg(row, s)
                if leg and leg.get("underlyingValue"):
                    spot = float(leg["underlyingValue"])
                    break
            if spot:
                break

    expiries = [
        _norm_expiry(e)
        for e in (
            records.get("expiryDates")
            or sorted({r.get("expiryDate") for r in data if r.get("expiryDate")})
        )
        if e
    ]
    # unique preserve order
    seen = set()
    expiries_unique = []
    for e in expiries:
        if e not in seen:
            seen.add(e)
            expiries_unique.append(e)
    expiries = expiries_unique

    opportunities: List[Dict[str, Any]] = []
    ivs: List[float] = []

    for row in data:
        strike = float(row.get("strikePrice") or 0)
        exp = row.get("expiryDate") or ""
        exp_norm = _norm_expiry(exp)
        if expiry and expiry not in ("ALL", ""):
            if _norm_expiry(expiry) != exp_norm:
                continue
        dist = distance_pct(spot, strike)

        for s in ("CE", "PE"):
            if side not in ("ALL", s):
                continue
            leg = _leg(row, s)
            if not leg:
                continue
            iv = float(leg.get("impliedVolatility") or 0)
            if iv <= 0:
                continue
            ivs.append(iv)
            premium = float(leg.get("lastPrice") or 0)
            oi = int(leg.get("openInterest") or 0)
            volume = int(leg.get("totalTradedVolume") or 0)
            money = moneyness_label(spot, strike, s)

            if iv < min_iv:
                continue
            if premium < min_premium:
                continue
            if dist > max_distance_pct:
                continue
            if moneyness != "ALL" and money != moneyness:
                continue

            score = selling_score(iv, premium, spot, oi, volume, money, dist)
            premium_per_lot = round(premium * lot, 2)
            yield_pct = round((premium / spot) * 100, 3) if spot else 0.0

            opportunities.append(
                {
                    "symbol": symbol,
                    "name": name,
                    "sector": sector,
                    "side": s,
                    "strike": strike,
                    "expiry": exp_norm or exp,
                    "spot": spot,
                    "iv": round(iv, 2),
                    "premium": premium,
                    "premium_per_lot": premium_per_lot,
                    "premium_yield_pct": yield_pct,
                    "oi": oi,
                    "volume": volume,
                    "oi_change": int(leg.get("changeinOpenInterest") or 0),
                    "moneyness": money,
                    "distance_pct": dist,
                    "lot_size": lot,
                    "score": score,
                    "high_iv": iv >= HIGH_IV_THRESHOLD,
                    "iv_bucket": (
                        "elevated" if iv >= 40 else "high" if iv >= HIGH_IV_THRESHOLD else "normal"
                    ),
                }
            )

    opportunities.sort(key=lambda x: (x["score"], x["iv"], x["premium_yield_pct"]), reverse=True)

    avg_iv = round(sum(ivs) / len(ivs), 2) if ivs else 0.0
    max_iv = round(max(ivs), 2) if ivs else 0.0
    high_count = sum(1 for x in opportunities if x["high_iv"])

    return {
        "symbol": symbol,
        "name": name,
        "sector": sector,
        "spot": spot,
        "lot_size": lot,
        "source": meta.get("source", "unknown"),
        "timestamp": meta.get("timestamp") or records.get("timestamp"),
        "expiries": expiries,
        "summary": {
            "avg_iv": avg_iv,
            "max_iv": max_iv,
            "atm_iv_proxy": meta.get("atm_iv"),
            "high_iv_spots": high_count,
            "opportunities": len(opportunities),
            "threshold": min_iv,
        },
        "opportunities": opportunities,
    }


def filter_scanner(
    rows: List[Dict[str, Any]],
    *,
    min_iv: float = HIGH_IV_THRESHOLD,
    sector: Optional[str] = None,
    symbol: Optional[str] = None,
    side: Optional[str] = None,
    market_cap: Optional[str] = None,
    min_price: Optional[float] = None,
    max_price: Optional[float] = None,
    min_atr_pct: Optional[float] = None,
    max_atr_pct: Optional[float] = None,
    sort_by: str = "best_iv",
    only_high_iv: bool = True,
) -> List[Dict[str, Any]]:
    out = []
    for r in rows:
        if only_high_iv and not r.get("high_iv"):
            continue
        if r.get("best_iv", 0) < min_iv:
            continue
        if sector and sector != "ALL" and r.get("sector") != sector:
            continue
        if symbol and symbol != "ALL" and r.get("symbol") != symbol.upper():
            continue
        if side and side != "ALL" and r.get("best_side") != side:
            continue
        if market_cap and market_cap != "ALL" and r.get("market_cap_bucket") != market_cap:
            continue
        spot = float(r.get("spot") or 0)
        if min_price is not None and spot < min_price:
            continue
        if max_price is not None and max_price > 0 and spot > max_price:
            continue
        atr_pct = r.get("atr_pct")
        if atr_pct is not None:
            if min_atr_pct is not None and float(atr_pct) < min_atr_pct:
                continue
            if max_atr_pct is not None and max_atr_pct > 0 and float(atr_pct) > max_atr_pct:
                continue
        elif min_atr_pct is not None and min_atr_pct > 0:
            continue
        out.append(r)

    sort_key = (sort_by or "best_iv").lower()
    reverse = True
    if sort_key in ("price_asc", "spot_asc"):
        key_fn = lambda x: float(x.get("spot") or 0)
        reverse = False
    elif sort_key in ("price", "price_desc", "spot", "spot_desc"):
        key_fn = lambda x: float(x.get("spot") or 0)
        reverse = True
    elif sort_key in ("market_cap", "mcap", "market_cap_desc"):
        key_fn = lambda x: float(x.get("market_cap_cr") or 0)
        reverse = True
    elif sort_key in ("market_cap_asc", "mcap_asc"):
        key_fn = lambda x: float(x.get("market_cap_cr") or 0)
        reverse = False
    elif sort_key in ("yield", "premium_yield"):
        key_fn = lambda x: float(x.get("premium_yield_pct") or 0)
        reverse = True
    elif sort_key in ("premium", "premium_per_lot"):
        key_fn = lambda x: float(x.get("premium_per_lot") or 0)
        reverse = True
    elif sort_key in ("atr", "atr_pct", "atr_desc"):
        key_fn = lambda x: float(x.get("atr_pct") or -1)
        reverse = True
    elif sort_key in ("atr_asc",):
        key_fn = lambda x: float(x.get("atr_pct") or 1e9)
        reverse = False
    else:
        key_fn = lambda x: float(x.get("best_iv") or 0)
        reverse = True

    out.sort(key=key_fn, reverse=reverse)
    return out