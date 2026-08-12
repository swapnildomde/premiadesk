"""Top 100 F&O universe loader."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "fo_top100.json"


@lru_cache(maxsize=1)
def load_universe() -> List[Dict[str, Any]]:
    with DATA_PATH.open(encoding="utf-8") as f:
        return json.load(f)


def get_symbols() -> List[str]:
    return [row["symbol"] for row in load_universe()]


def get_stock(symbol: str) -> Optional[Dict[str, Any]]:
    key = symbol.upper().strip()
    for row in load_universe():
        if row["symbol"] == key:
            return row
    return None


def sectors() -> List[str]:
    return sorted({row["sector"] for row in load_universe()})


def market_cap_buckets() -> List[str]:
    order = ["Large Cap", "Mid Cap", "Small Cap"]
    present = {row.get("market_cap_bucket") for row in load_universe()}
    return [b for b in order if b in present]
