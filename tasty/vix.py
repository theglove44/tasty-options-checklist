from __future__ import annotations

import csv
import io
import os
import tempfile
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

CBOE_VIX_HISTORY_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
VIX_REGIME_ORDER = ("<15", "15-20", "20-25", "25+", "UNKNOWN")
VIX_REGIME_LABELS = {
    "<15": "VIX <15 (Calm)",
    "15-20": "VIX 15–20 (Normal)",
    "20-25": "VIX 20–25 (Elevated)",
    "25+": "VIX 25+ (High Vol)",
    "UNKNOWN": "VIX Unknown",
}
VIX_CHANGE_ORDER = ("CRUSH", "DOWN", "FLAT_UP", "SPIKE")
VIX_CHANGE_LABELS = {
    "CRUSH": "VIX crush ≤ -3",
    "DOWN": "VIX drift -3 to 0",
    "FLAT_UP": "VIX flat/up 0 to +3",
    "SPIKE": "VIX spike ≥ +3",
}


@dataclass(frozen=True)
class VixBar:
    day: date
    open: float | None
    high: float | None
    low: float | None
    close: float


def _parse_float(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return float(value.strip())
    except ValueError:
        return None


def _parse_vix_date(value: str | None) -> date | None:
    if not value:
        return None
    raw = value.strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def parse_vix_history_csv(text: str) -> dict[date, VixBar]:
    """Parse CBOE VIX_History.csv text into a date-keyed mapping of daily OHLC bars."""
    bars: dict[date, VixBar] = {}
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        day = _parse_vix_date(row.get("DATE") or row.get("Date") or row.get("date"))
        close = _parse_float(row.get("CLOSE") or row.get("Close") or row.get("close"))
        if day is None or close is None:
            continue
        bars[day] = VixBar(
            day=day,
            open=_parse_float(row.get("OPEN") or row.get("Open") or row.get("open")),
            high=_parse_float(row.get("HIGH") or row.get("High") or row.get("high")),
            low=_parse_float(row.get("LOW") or row.get("Low") or row.get("low")),
            close=close,
        )
    return bars


def load_vix_history(cache_path: Path) -> dict[date, VixBar]:
    """Read locally cached CBOE VIX history; returns empty dict if absent or unreadable."""
    if not cache_path.is_file():
        return {}
    try:
        return parse_vix_history_csv(cache_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return {}


def refresh_vix_history_cache(
    cache_path: Path,
    url: str = CBOE_VIX_HISTORY_URL,
    timeout: float = 15.0,
) -> dict[date, VixBar]:
    """Download CBOE VIX_History.csv, validate it, and atomically update cache_path."""
    request = urllib.request.Request(url, headers={"User-Agent": "tasty-options-checklist/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        text = response.read().decode("utf-8")
    bars = parse_vix_history_csv(text)
    if not bars:
        raise ValueError("CBOE VIX history CSV contained no valid daily rows.")
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".vix-history-", suffix=".csv", dir=str(cache_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, cache_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return bars


def vix_close_on_or_near(vix_map: dict[date, VixBar], target: date | None) -> float | None:
    """Return VIX close on target date, falling back across nearby trading days for holidays/weekends."""
    if target is None or not vix_map:
        return None
    for delta in (0, -1, -2, -3, -4, 1, 2):
        bar = vix_map.get(target + timedelta(days=delta))
        if bar is not None:
            return bar.close
    return None


def vix_regime(vix_value: float | None) -> str:
    if vix_value is None:
        return "UNKNOWN"
    if vix_value < 15.0:
        return "<15"
    if vix_value < 20.0:
        return "15-20"
    if vix_value < 25.0:
        return "20-25"
    return "25+"


def vix_change_bucket(entry_vix: float | None, close_vix: float | None) -> str | None:
    if entry_vix is None or close_vix is None:
        return None
    delta = close_vix - entry_vix
    if delta <= -3.0:
        return "CRUSH"
    if delta < 0.0:
        return "DOWN"
    if delta < 3.0:
        return "FLAT_UP"
    return "SPIKE"


def vix_series_for_range(
    vix_map: dict[date, VixBar],
    start: date,
    end: date,
    max_points: int = 180,
) -> list[list[object]]:
    """Return [[iso_date, close], ...] across [start, end], preserving peaks/troughs if downsampled."""
    if not vix_map or start > end:
        return []
    ordered = [bar for day, bar in sorted(vix_map.items()) if start <= day <= end]
    if not ordered:
        return []
    if len(ordered) <= max_points:
        return [[bar.day.isoformat(), round(bar.close, 2)] for bar in ordered]
    # Bucket downsampling: keep min and max close per bucket so VIX spikes are never smoothed away.
    bucket_count = max(1, max_points // 2)
    step = len(ordered) / bucket_count
    chosen: dict[date, VixBar] = {ordered[0].day: ordered[0], ordered[-1].day: ordered[-1]}
    for idx in range(bucket_count):
        lo = int(idx * step)
        hi = min(len(ordered), max(lo + 1, int((idx + 1) * step)))
        chunk = ordered[lo:hi]
        low_bar = min(chunk, key=lambda item: item.close)
        high_bar = max(chunk, key=lambda item: item.close)
        chosen[low_bar.day] = low_bar
        chosen[high_bar.day] = high_bar
    return [[bar.day.isoformat(), round(bar.close, 2)] for _, bar in sorted(chosen.items())]
