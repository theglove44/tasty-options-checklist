from __future__ import annotations

import argparse
import asyncio
import calendar
import contextlib
import errno
import fcntl
import html
import inspect
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
from statistics import mean, median
from collections.abc import Callable
from typing import Any, Literal

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, computed_field
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from journal import db as journal_db
from journal.history_journal_audit import (
    AUDIT_STATUS_ORDER,
    build_history_journal_audit,
    normalize_history_journal_audit_status,
)
from journal.history_journal_apply import (
    build_history_journal_apply_plan,
    duplicate_history_import,
    find_suggestion,
    history_import_source_key,
    normalize_suggestion_id,
)
from journal.history_journal_repair_preview import (
    SUGGESTION_ACTION_ORDER,
    build_history_journal_suggestion_preview,
    normalize_suggestion_action,
)
from journal.history_lifecycle_matches_preview import (
    AMBIGUOUS,
    CLOSE_UNMATCHED,
    IGNORED_LOW_CONFIDENCE,
    MATCHED,
    OPEN_UNMATCHED,
    POSSIBLE_ADJUSTMENT,
    build_history_lifecycle_match_audit,
    normalize_match_status_filter,
)
from journal.history_lifecycle_preview import build_history_lifecycle_previews
from journal.models import AccountBalanceSnapshot, JournalTrade, TradeEvent
from journal.stats import (
    HOLDING_BUCKETS,
    LOSS_RISK_BUCKETS,
    PerformanceBlock,
    account_projection,
    close_date,
    dte_bucket,
    dte_remaining_at_close,
    entry_weekday,
    group_performance_by,
    has_unknown_adjustment_pnl,
    holding_bucket,
    is_marker_excluded,
    is_rolled_defined_risk,
    loss_risk_bucket,
    loss_risk_ratio,
    performance_block,
    realized_trades,
    close_order_key,
    premium_capture,
    stat_block,
    best_worst_setup,
    group_stats,
)
from tasty.history import (
    fetch_account_history,
    raw_history_external_id,
    raw_history_transaction_time,
    stock_option_history_records_from_csv,
)
from tasty.history_normalization import (
    MISSING_REQUIRED_FIELD,
    NON_TRADE,
    NORMALIZED,
    UNPARSEABLE_SYMBOL,
    UNSUPPORTED_INSTRUMENT,
    normalize_raw_account_transaction,
)
from tasty.dashboard_transactions import (
    DashboardTradeDetail,
    DashboardTransactionLeg,
    dashboard_trade_card_id,
    dashboard_trade_details_from_api_records,
    dashboard_trade_details_from_csv,
    format_strike,
    journal_trade_key,
    load_dashboard_trade_detail_cache,
    refresh_dashboard_trade_detail_pnl,
    write_dashboard_trade_detail_cache,
)
from tasty.dashboard_server import (
    DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER,
    DashboardSyncResult,
    SCREENSHOT_EXTENSIONS,
    create_dashboard_server,
)
from tasty.watchlists import list_watchlists as fetch_watchlists
from tasty.watchlists import resolve_symbols
from tasty.telegram_alerts import (
    TelegramConfigError,
    send_trade_alerts,
)
from tasty.vix import (
    VIX_CHANGE_LABELS,
    VIX_CHANGE_ORDER,
    VIX_REGIME_LABELS,
    VIX_REGIME_ORDER,
    VixBar,
    load_vix_history,
    refresh_vix_history_cache,
    vix_change_bucket,
    vix_close_on_or_near,
    vix_regime,
    vix_series_for_range,
)


PROJECT_ROOT = Path(__file__).resolve().parent


def _configure_data_paths() -> None:
    """Resolve runtime data paths after the local environment is available."""
    global PRIVATE_DATA_ROOT
    global ARTIFACTS_ROOT, DB_PATH
    global DEFAULT_INDEX_0DTE_DASHBOARD_PATH, DEFAULT_INDEX_0DTE_TRANSACTION_CACHE_PATH
    global DEFAULT_INDEX_0DTE_SCREENSHOT_DIR
    global DEFAULT_OTHER_TRADES_DASHBOARD_PATH, DEFAULT_OTHER_TRADES_SCREENSHOT_DIR
    global DEFAULT_VIX_HISTORY_PATH

    private_data_root = os.environ.get("TOC_PRIVATE_DATA_ROOT")
    if private_data_root:
        PRIVATE_DATA_ROOT = Path(private_data_root).expanduser()
        if not PRIVATE_DATA_ROOT.is_absolute():
            PRIVATE_DATA_ROOT = PROJECT_ROOT / PRIVATE_DATA_ROOT
        ARTIFACTS_ROOT = PRIVATE_DATA_ROOT / "artifacts"
        DB_PATH = PRIVATE_DATA_ROOT / "trades.sqlite3"
        DEFAULT_INDEX_0DTE_DASHBOARD_PATH = ARTIFACTS_ROOT / "index-0dte-dashboard.html"
        DEFAULT_INDEX_0DTE_TRANSACTION_CACHE_PATH = PRIVATE_DATA_ROOT / "index-0dte-transactions.json"
        DEFAULT_INDEX_0DTE_SCREENSHOT_DIR = PRIVATE_DATA_ROOT / "index-0dte-trade-images"
        DEFAULT_OTHER_TRADES_DASHBOARD_PATH = ARTIFACTS_ROOT / "other-trades-dashboard.html"
        DEFAULT_OTHER_TRADES_SCREENSHOT_DIR = PRIVATE_DATA_ROOT / "other-trades-trade-images"
        DEFAULT_VIX_HISTORY_PATH = PRIVATE_DATA_ROOT / "vix-history.csv"
    else:
        # Keep the historical relative paths for local commands without a root.
        PRIVATE_DATA_ROOT = PROJECT_ROOT
        ARTIFACTS_ROOT = PROJECT_ROOT
        DB_PATH = Path("trades.sqlite3")
        DEFAULT_INDEX_0DTE_DASHBOARD_PATH = Path("index-0dte-dashboard.html")
        DEFAULT_INDEX_0DTE_TRANSACTION_CACHE_PATH = Path("index-0dte-transactions.json")
        DEFAULT_INDEX_0DTE_SCREENSHOT_DIR = Path("index-0dte-trade-images")
        DEFAULT_OTHER_TRADES_DASHBOARD_PATH = Path("other-trades-dashboard.html")
        DEFAULT_OTHER_TRADES_SCREENSHOT_DIR = Path("other-trades-trade-images")
        DEFAULT_VIX_HISTORY_PATH = Path("vix-history.csv")


_configure_data_paths()
DEFAULT_HISTORY_NORMALIZE_LIMIT = 100
INDEX_0DTE_DASHBOARD_TITLE = "Anti-Vestor Premium Popper Trades"
INDEX_0DTE_DASHBOARD_REFRESH_SECONDS = 30
DASHBOARD_SYNC_LOCK_FILENAME = "dashboard-journal-sync.lock"
INDEX_0DTE_DASHBOARD_STRATEGIES = {"put-credit-spread", "call-credit-spread"}
OTHER_TRADES_DASHBOARD_TITLE = "All Other Trades"
# Index roots whose same-day two-leg spreads have their own importer and dashboard. Their multi-day trades,
# and all XSP trades, are imported and shown with the other trades.
OTHER_TRADES_EXCLUDED_ROOTS = {"SPX", "SPXW", "RUT", "RUTW"}
OTHER_TRADES_HISTORY_STRATEGIES = {
    "put-credit-spread",
    "call-credit-spread",
    "iron-condor",
    "long-call",
    "long-put",
    "short-call",
    "short-put",
    "short-strangle",
    "long-call-butterfly",
    "long-put-butterfly",
    "call-broken-wing-butterfly",
    "put-broken-wing-butterfly",
    "call-debit-spread",
    "put-debit-spread",
}
OTHER_HISTORY_SPLIT_ORDER_MAX_SECONDS = 60
OTHER_HISTORY_LIFECYCLE_TAG = "[MULTI-ORDER-LIFECYCLE]"
OTHER_HISTORY_COMPONENT_TIMES_NOTE = "lifecycle component close times:"
CONTRACT_MULTIPLIER = 100
AUTO_WIDTHS = [1.0, 2.0, 3.0, 5.0]
AUTO_WIDTH_BLOCK_REASON = "NO TRADE: smallest available spread still exceeds risk limit."
DTE_BUCKET_LABELS = ["0DTE", "1-7 DTE", "8-30 DTE", "31+ DTE"]
DEFAULT_TARGET_DTE = 45
DEFAULT_DTE_MIN = 30
DEFAULT_DTE_MAX = 60
DEFAULT_MIN_IVR = 30.0
DEFAULT_PREFERRED_IVR = 30.0
DXLINK_ATTEMPTS = 2
MAX_QUOTE_AGE_SECONDS = 30.0
MAX_GREEK_AGE_SECONDS = 120.0
DXLINK_CHUNK_SIZE = 50
DXLINK_RETRY_CHUNK_SIZE = 25
DXLINK_GREEK_TIMEOUT_SECONDS = 10.0
DXLINK_QUOTE_TIMEOUT_SECONDS = 10.0
ExpirationCycle = Literal["monthly", "weekly", "any"]
MarketDataSource = Literal["DXLINK", "REST", "CACHED", "UNKNOWN"]
DataConfidence = Literal["LIVE", "FALLBACK", "PARTIAL", "STALE", "MISSING"]
TrendState = Literal["BULLISH", "BEARISH", "NEUTRAL", "EXTENDED_UP", "EXTENDED_DOWN", "UNKNOWN"]
CatalystStatus = Literal["NONE", "EARNINGS_SOON", "UNKNOWN"]
ETF_SYMBOLS = {
    "DIA", "EEM", "EFA", "EWZ", "GLD", "HYG", "IBIT", "IWM", "KRE", "QQQ", "SLV",
    "SMH", "SPY", "TLT", "UNG", "USO", "VTI", "XBI", "XLE", "XLF", "XLK", "XLU",
}
console = Console()


@dataclass(frozen=True)
class JournalSyncOutcome:
    status: Literal["success", "warning", "error"]
    message: str


class StrategyType(str, Enum):
    IRON_CONDOR = "iron-condor"
    PUT_CREDIT_SPREAD = "put-credit-spread"
    CALL_CREDIT_SPREAD = "call-credit-spread"


ALL_STRATEGIES = {
    StrategyType.IRON_CONDOR,
    StrategyType.PUT_CREDIT_SPREAD,
    StrategyType.CALL_CREDIT_SPREAD,
}


class Settings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    client_secret: str = ""
    refresh_token: str = ""
    is_test: bool = False
    account_number: str | None = None
    fallback_net_liq: float = 25_000
    max_portfolio_risk_pct: float = 0.20
    max_trade_risk_pct: float = 0.02
    max_abs_delta_exposure: float = 250
    max_open_positions: int = 8
    max_contracts: int = 1

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        return cls(
            client_secret=os.getenv("TASTYTRADE_CLIENT_SECRET", ""),
            refresh_token=os.getenv("TASTYTRADE_REFRESH_TOKEN", ""),
            is_test=os.getenv("TASTYTRADE_IS_TEST", "false").lower() in {"1", "true", "yes"},
            account_number=os.getenv("TASTY_ACCOUNT_NUMBER") or None,
            fallback_net_liq=float(os.getenv("TRADING_NET_LIQ", "25000")),
            max_portfolio_risk_pct=float(os.getenv("MAX_PORTFOLIO_RISK_PCT", "0.20")),
            max_trade_risk_pct=float(os.getenv("MAX_TRADE_RISK_PCT", "0.02")),
            max_abs_delta_exposure=float(os.getenv("MAX_ABS_DELTA_EXPOSURE", "250")),
            max_open_positions=int(os.getenv("MAX_OPEN_POSITIONS", "8")),
            max_contracts=int(os.getenv("MAX_CONTRACTS", "1")),
        )


class QuotePoint(BaseModel):
    symbol: str
    bid: float | None = None
    ask: float | None = None
    last: float | None = None

    @computed_field
    @property
    def mid(self) -> float | None:
        if self.bid is not None and self.ask is not None and self.bid >= 0 and self.ask >= 0:
            return round((self.bid + self.ask) / 2, 4)
        return self.last


class OptionLeg(BaseModel):
    role: str
    occ_symbol: str
    streamer_symbol: str
    option_type: str
    strike: float
    expiration: date
    quantity: int
    delta: float | None = None
    quote: QuotePoint | None = None

    @computed_field
    @property
    def action(self) -> str:
        return "short" if self.quantity < 0 else "long"


class StrategyCandidate(BaseModel):
    strategy: StrategyType
    underlying: str
    expiration: date
    dte: int
    quantity: int = 1
    legs: list[OptionLeg]
    quote_source: str = "UNKNOWN"
    greek_source: str = "UNKNOWN"
    quote_freshness_seconds: float | None = None
    greek_freshness_seconds: float | None = None
    data_confidence: DataConfidence = "LIVE"

    @computed_field
    @property
    def credit_mid(self) -> float:
        total = 0.0
        for leg in self.legs:
            mid = leg.quote.mid if leg.quote else None
            if mid is None:
                return 0.0
            total += -leg.quantity * mid
        return round(total, 2)

    @computed_field
    @property
    def credit_natural(self) -> float:
        total = 0.0
        for leg in self.legs:
            if not leg.quote:
                return 0.0
            if leg.quantity < 0:
                price = leg.quote.bid
            else:
                price = leg.quote.ask
            if price is None:
                return 0.0
            total += -leg.quantity * price
        return round(total, 2)

    @computed_field
    @property
    def max_width(self) -> float:
        calls = sorted([l.strike for l in self.legs if l.option_type == "call"])
        puts = sorted([l.strike for l in self.legs if l.option_type == "put"])
        widths = []
        if len(calls) == 2:
            widths.append(abs(calls[1] - calls[0]))
        if len(puts) == 2:
            widths.append(abs(puts[1] - puts[0]))
        return max(widths) if widths else 0.0

    @computed_field
    @property
    def max_risk(self) -> float:
        risk = max(self.max_width - self.credit_mid, 0) * CONTRACT_MULTIPLIER * self.quantity
        return round(risk, 2)

    @computed_field
    @property
    def delta_exposure(self) -> float:
        exposure = 0.0
        for leg in self.legs:
            if leg.delta is not None:
                exposure += leg.quantity * leg.delta * CONTRACT_MULTIPLIER * self.quantity
        return round(exposure, 1)

    @computed_field
    @property
    def credit_to_width(self) -> float:
        if self.max_width <= 0:
            return 0.0
        return round(self.credit_mid / self.max_width, 4)

    @computed_field
    @property
    def credit_to_max_risk(self) -> float:
        if self.max_risk <= 0:
            return 0.0
        return round((self.credit_mid * CONTRACT_MULTIPLIER * self.quantity) / self.max_risk, 4)

    @computed_field
    @property
    def bid_ask_spread_quality(self) -> float:
        if self.credit_mid <= 0:
            return 0.0
        spread = max(self.credit_mid - self.credit_natural, 0)
        return round(spread / self.credit_mid, 4)

    @computed_field
    @property
    def short_strike_delta(self) -> float | None:
        short_deltas = [abs(leg.delta) for leg in self.legs if leg.quantity < 0 and leg.delta is not None]
        if not short_deltas:
            return None
        return round(max(short_deltas), 4)


class PortfolioState(BaseModel):
    net_liq: float
    open_positions: int
    open_risk: float
    open_strategy_symbols: list[str] = Field(default_factory=list)
    raw_option_legs: int = 0
    grouped_strategies: int = 0
    undefined_risk_count: int = 0
    review_required_count: int = 0
    portfolio_delta: float = 0.0
    portfolio_theta: float = 0.0
    buying_power_used: float | None = None
    short_premium_exposure: float = 0.0
    expiry_buckets: list["PortfolioBucket"] = Field(default_factory=list)
    health_status: str = "HEALTHY"
    health_warnings: list[str] = Field(default_factory=list)


class RiskDecision(BaseModel):
    allowed: bool
    reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class EntryQuality(BaseModel):
    status: str
    warnings: list[str] = Field(default_factory=list)
    fill_quality: str = "UNKNOWN"
    fill_efficiency: float | None = None
    liquidity_tags: list[str] = Field(default_factory=list)


class MarketContext(BaseModel):
    symbol: str
    current_price: float | None = None
    ma20: float | None = None
    ma50: float | None = None
    high20: float | None = None
    low20: float | None = None
    atr: float | None = None
    trend_state: TrendState = "UNKNOWN"
    support: float | None = None
    resistance: float | None = None
    earnings_date: date | None = None
    catalyst_status: CatalystStatus = "UNKNOWN"
    warnings: list[str] = Field(default_factory=list)


class SymbolScanResult(BaseModel):
    symbol: str
    status: str
    strategy: str = ""
    ivr: float | None = None
    credit_to_width: float = 0.0
    max_risk: float | None = None
    fill_quality: str = ""
    note: str = ""
    candidate: StrategyCandidate | None = None
    quality: EntryQuality | None = None
    decision: RiskDecision | None = None
    target_dte: int | None = None
    expiration_cycle: str = ""
    market_context: MarketContext | None = None


@dataclass(frozen=True)
class ExpirationSelection:
    expiration: date
    dte: int
    target_dte: int
    cycle: str


@dataclass(frozen=True)
class ExpirationInfo:
    expiration: date
    cycle: str
    metadata_cycle: str | None = None


class MarketDataStatus(BaseModel):
    dxlink_quotes_available: bool = True
    dxlink_greeks_available: bool = True
    fallback: str = "none"
    warnings: list[str] = Field(default_factory=list)
    debug: bool = False
    debug_dxlink: bool = False
    debug_lines: list[str] = Field(default_factory=list)
    quote_requested_symbols: set[str] = Field(default_factory=set)
    quote_received_symbols: set[str] = Field(default_factory=set)
    greek_requested_symbols: set[str] = Field(default_factory=set)
    greek_received_symbols: set[str] = Field(default_factory=set)
    stale_count: int = 0
    fallback_count: int = 0
    missing_count: int = 0
    fresh_quote_count: int = 0
    fresh_greek_count: int = 0

    def mark_quotes_unavailable(self, exc: Exception) -> None:
        self.dxlink_quotes_available = False
        self.fallback = "REST / cached / partial"
        self.warnings.append("Market data: DXLink timeout; using REST fallback where available.")
        if self.debug:
            self.debug_lines.append(f"DXLink quotes unavailable: {type(exc).__name__}: {exc}")
            if exc.__traceback__:
                self.debug_lines.append(traceback.format_exc())

    def mark_greeks_unavailable(self, exc: Exception) -> None:
        self.dxlink_greeks_available = False
        self.fallback = "REST / cached / partial"
        self.warnings.append("Market data: DXLink timeout; using REST fallback where available.")
        if self.debug:
            self.debug_lines.append(f"DXLink greeks unavailable: {type(exc).__name__}: {exc}")
            if exc.__traceback__:
                self.debug_lines.append(traceback.format_exc())

    def update_snapshot_counts(
        self,
        cache: MarketDataSnapshotCache,
        max_quote_age_seconds: float,
        max_greek_age_seconds: float,
    ) -> None:
        self.fresh_quote_count = sum(
            1 for symbol in self.quote_requested_symbols if cache.get_fresh_quote(symbol, max_quote_age_seconds) is not None
        )
        self.fresh_greek_count = sum(
            1 for symbol in self.greek_requested_symbols if cache.get_fresh_greeks(symbol, max_greek_age_seconds) is not None
        )
        quote_missing = self.quote_requested_symbols - self.quote_received_symbols
        greek_missing = self.greek_requested_symbols - self.greek_received_symbols
        stale_quotes = {
            symbol
            for symbol in self.quote_received_symbols
            if cache.get_fresh_quote(symbol, max_quote_age_seconds) is None
        }
        stale_greeks = {
            symbol
            for symbol in self.greek_received_symbols
            if cache.get_fresh_greeks(symbol, max_greek_age_seconds) is None
        }
        fallback_quotes = {
            symbol
            for symbol in self.quote_received_symbols
            if cache.quote_source(symbol) in {"REST", "CACHED"}
        }
        fallback_greeks = {
            symbol
            for symbol in self.greek_received_symbols
            if cache.greek_source(symbol) in {"REST", "CACHED"}
        }
        self.stale_count = len(stale_quotes | stale_greeks)
        self.fallback_count = len(fallback_quotes | fallback_greeks)
        self.missing_count = len(quote_missing | greek_missing)


@dataclass(frozen=True)
class ChainOption:
    occ_symbol: str
    streamer_symbol: str
    option_type: str
    strike: float
    expiration: date


class PositionLeg(BaseModel):
    symbol: str
    streamer_symbol: str | None = None
    underlying: str
    expiration: date
    option_type: str
    strike: float
    quantity: int
    average_open_price: float | None = None
    current_mark: float | None = None
    multiplier: int = CONTRACT_MULTIPLIER
    created_at: datetime | None = None


class OpenStrategy(BaseModel):
    strategy: str
    underlying: str
    expiration: date
    quantity: int
    legs: list[PositionLeg]
    max_loss: float | None = None
    max_profit: float | None = None
    net_credit: float = 0.0
    opening_side: str = "UNKNOWN"
    note: str = ""
    created_at: datetime | None = None


class MonitorRow(BaseModel):
    symbol: str
    strategy: str
    expiration: date
    dte: int
    strikes: str
    quantity: int
    entry_credit: float | None = None
    current_mark: float | None = None
    pnl: float | None = None
    pnl_pct: float | None = None
    max_risk: float | None = None
    underlying_price: float | None = None
    threat: str = "n/a"
    threat_detail: str = ""
    delta: float = 0.0
    theta: float = 0.0
    status: str = "HOLD"
    action: str = "Hold - no action"
    tags: list[str] = Field(default_factory=list)
    details: list[str] = Field(default_factory=list)
    legs: list[PositionLeg] = Field(default_factory=list)


class JournalLivePnl(BaseModel):
    trade_id: str
    symbol: str
    strategy: str
    quantity: int
    entry_credit: float | None
    entry_debit: float | None = None
    close_debit: float | None
    pnl: float | None
    pnl_pct: float | None
    debug_lines: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class ClosingFill:
    underlying: str
    expiration: date
    option_type: str
    strike: float
    action: str
    quantity: int
    price: float
    executed_at: datetime | None = None
    symbol: str | None = None
    streamer_symbol: str | None = None


@dataclass(frozen=True)
class ReconciledClose:
    closed_at: str
    net_closing_cashflow: float
    realised_pnl: float
    exit_credit: float | None
    exit_debit: float | None
    source: str = "FILL_RECONCILED"


@dataclass(frozen=True)
class HistoryOrderFills:
    order_id: str
    executed_at: datetime | None
    fills: tuple[ClosingFill, ...]


@dataclass(frozen=True)
class HistorySettlement:
    record_id: str
    underlying: str
    expiration: date
    option_type: str
    strike: float
    quantity: int
    net_value: float
    executed_at: datetime | None
    subtype: str


INDEX_0DTE_HISTORY_ROOTS = {"SPX", "SPXW", "RUT", "RUTW"}


class PortfolioBucket(BaseModel):
    label: str
    grouped_strategies: int = 0
    defined_risk: float = 0.0
    delta: float = 0.0
    theta: float = 0.0
    short_premium: float = 0.0


class GreekPoint(BaseModel):
    delta: float = 0.0
    theta: float = 0.0


@dataclass
class SnapshotValue:
    value: QuotePoint | GreekPoint
    received_at: float
    source: MarketDataSource


class MarketDataSnapshotCache:
    def __init__(self) -> None:
        self.quotes_by_symbol: dict[str, SnapshotValue] = {}
        self.greeks_by_symbol: dict[str, SnapshotValue] = {}

    def store_quote(self, symbol: str, quote: QuotePoint, source: MarketDataSource = "DXLINK") -> None:
        self.quotes_by_symbol[symbol] = SnapshotValue(quote, time.time(), source)

    def store_greeks(self, symbol: str, greeks: GreekPoint, source: MarketDataSource = "DXLINK") -> None:
        self.greeks_by_symbol[symbol] = SnapshotValue(greeks, time.time(), source)

    def quote_age(self, symbol: str) -> float | None:
        snapshot = self.quotes_by_symbol.get(symbol)
        return None if snapshot is None else time.time() - snapshot.received_at

    def greek_age(self, symbol: str) -> float | None:
        snapshot = self.greeks_by_symbol.get(symbol)
        return None if snapshot is None else time.time() - snapshot.received_at

    def get_quote(self, symbol: str) -> QuotePoint | None:
        snapshot = self.quotes_by_symbol.get(symbol)
        return snapshot.value if snapshot and isinstance(snapshot.value, QuotePoint) else None

    def get_greeks(self, symbol: str) -> GreekPoint | None:
        snapshot = self.greeks_by_symbol.get(symbol)
        return snapshot.value if snapshot and isinstance(snapshot.value, GreekPoint) else None

    def get_fresh_quote(self, symbol: str, max_age_seconds: float) -> QuotePoint | None:
        age = self.quote_age(symbol)
        if age is None or age > max_age_seconds:
            return None
        return self.get_quote(symbol)

    def get_fresh_greeks(self, symbol: str, max_age_seconds: float) -> GreekPoint | None:
        age = self.greek_age(symbol)
        if age is None or age > max_age_seconds:
            return None
        return self.get_greeks(symbol)

    def quote_source(self, symbol: str) -> MarketDataSource:
        snapshot = self.quotes_by_symbol.get(symbol)
        return snapshot.source if snapshot else "UNKNOWN"

    def greek_source(self, symbol: str) -> MarketDataSource:
        snapshot = self.greeks_by_symbol.get(symbol)
        return snapshot.source if snapshot else "UNKNOWN"


def init_db(path: Path = DB_PATH) -> None:
    journal_db.init_db(path)


def open_portfolio_state(net_liq: float, path: Path = DB_PATH) -> PortfolioState:
    init_db(path)
    with sqlite3.connect(path) as conn:
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(max_risk), 0) FROM trades WHERE status = 'OPEN'"
        ).fetchone()
    return PortfolioState(net_liq=net_liq, open_positions=int(row[0]), open_risk=float(row[1]))


def existing_position_reason(reason: str) -> bool:
    return reason == "existing open grouped strategy in symbol"


def risk_decision_without_existing_position(decision: RiskDecision) -> RiskDecision:
    reasons = [reason for reason in decision.reasons if not existing_position_reason(reason)]
    return RiskDecision(allowed=not reasons, reasons=reasons, warnings=decision.warnings)


def check_risk(candidate: StrategyCandidate, state: PortfolioState, settings: Settings) -> RiskDecision:
    reasons: list[str] = []
    warnings: list[str] = []
    if candidate.underlying.upper() in {symbol.upper() for symbol in state.open_strategy_symbols}:
        reasons.append("existing open grouped strategy in symbol")
    if state.health_status == "BLOCK NEW RISK":
        reasons.append("portfolio health blocks new risk")
    if candidate.quantity > settings.max_contracts:
        reasons.append(f"size {candidate.quantity} > max contracts {settings.max_contracts}")
    max_trade_risk = state.net_liq * settings.max_trade_risk_pct
    if candidate.max_risk > max_trade_risk:
        reasons.append(f"trade risk ${candidate.max_risk:.0f} > ${max_trade_risk:.0f} limit")
    max_portfolio_risk = state.net_liq * settings.max_portfolio_risk_pct
    if state.open_risk + candidate.max_risk > max_portfolio_risk:
        reasons.append(
            f"portfolio risk ${state.open_risk + candidate.max_risk:.0f} > ${max_portfolio_risk:.0f} limit"
        )
    if abs(candidate.delta_exposure) > settings.max_abs_delta_exposure:
        reasons.append(
            f"delta exposure {candidate.delta_exposure:+.0f} > +/-{settings.max_abs_delta_exposure:.0f}"
        )
    projected_delta = state.portfolio_delta + candidate.delta_exposure
    if (
        abs(state.portfolio_delta) >= settings.max_abs_delta_exposure * 0.75
        and abs(projected_delta) > abs(state.portfolio_delta)
        and state.portfolio_delta * candidate.delta_exposure > 0
    ):
        warnings.append("new trade increases concentrated directional delta")
    if state.open_positions + 1 > settings.max_open_positions:
        reasons.append(f"position count {state.open_positions + 1} > {settings.max_open_positions}")
    if candidate.credit_mid <= 0:
        reasons.append("no positive live mid credit")
    if candidate.credit_natural <= 0:
        reasons.append("no positive natural credit")
    return RiskDecision(allowed=not reasons, reasons=reasons, warnings=warnings)


def entry_quality(candidate: StrategyCandidate, risk_decision: RiskDecision) -> EntryQuality:
    warnings: list[str] = list(risk_decision.warnings)
    if candidate.bid_ask_spread_quality > 0.10:
        warnings.append("wide market")
    if not risk_decision.allowed or candidate.credit_to_width < 0.10:
        return EntryQuality(status="BLOCK", warnings=warnings)
    if candidate.credit_to_width < 0.15:
        return EntryQuality(status="PASS-BUT-SKINNY", warnings=warnings)
    return EntryQuality(status="PASS", warnings=warnings)


def leg_spread_pct(leg: OptionLeg) -> float | None:
    if not leg.quote or leg.quote.bid is None or leg.quote.ask is None:
        return None
    mid = leg.quote.mid
    if mid is None or mid <= 0:
        return None
    return (leg.quote.ask - leg.quote.bid) / mid


def leg_liquidity_grade(spread_pct: float | None) -> str:
    if spread_pct is None:
        return "ILLIQUID"
    if spread_pct <= 0.05:
        return "EXCELLENT"
    if spread_pct <= 0.10:
        return "GOOD"
    if spread_pct <= 0.20:
        return "WIDE"
    return "ILLIQUID"


def fill_efficiency(candidate: StrategyCandidate) -> float | None:
    if candidate.credit_mid <= 0:
        return None
    return max(candidate.credit_natural, 0) / candidate.credit_mid


def fill_quality(candidate: StrategyCandidate) -> str:
    efficiency = fill_efficiency(candidate)
    if efficiency is None:
        return "BAD"
    if efficiency >= 0.90:
        return "EXCELLENT"
    if efficiency >= 0.80:
        return "GOOD"
    if efficiency >= 0.70:
        return "CAUTION"
    return "BAD"


def liquidity_quality(candidate: StrategyCandidate, quality: EntryQuality, strict: bool = False) -> EntryQuality:
    efficiency = fill_efficiency(candidate)
    leg_spreads = [leg_spread_pct(leg) for leg in candidate.legs]
    leg_grades = [leg_liquidity_grade(spread) for spread in leg_spreads]
    tags: list[str] = []
    warnings = list(quality.warnings)
    status = quality.status
    fill = fill_quality(candidate)

    if "ILLIQUID" in leg_grades or (strict and any(spread is None or spread > 0.15 for spread in leg_spreads)):
        status = "BLOCK"
        tags.append("[ILLIQUID]")
    if efficiency is None or efficiency < 0.70:
        status = "BLOCK"
        tags.append("[BAD-FILL]")
    elif strict and efficiency < 0.80:
        status = "BLOCK"
        tags.append("[BAD-FILL]")
    elif efficiency < 0.80 and status == "PASS":
        status = "PASS-BUT-SKINNY"
        tags.append("[WIDE]")
    if fill == "CAUTION" and "[WIDE]" not in tags:
        tags.append("[WIDE]")
    return EntryQuality(
        status=status,
        warnings=warnings,
        fill_quality=fill,
        fill_efficiency=round(efficiency, 4) if efficiency is not None else None,
        liquidity_tags=list(dict.fromkeys(tags)),
    )


def verdict_line(candidate: StrategyCandidate, quality: EntryQuality) -> str:
    verdicts = {
        "PASS": "VALID - trade fits risk and quality rules",
        "PASS-BUT-SKINNY": "VALID BUT OPTIONAL - premium is thin for risk",
        "PASS-BUT-CONFIRM": "VALID BUT CONFIRM - market context needs review",
        "BLOCK": "NO TRADE - violates risk or quality rules",
    }
    minimum_credit = candidate.max_width * 0.10
    preferred_credit = candidate.max_width * 0.15
    max_risk_at_minimum = max(candidate.max_width - minimum_credit, 0) * CONTRACT_MULTIPLIER * candidate.quantity
    entry = (
        "ENTRY: OK - credit meets preferred"
        if candidate.credit_mid >= preferred_credit
        else "ENTRY: WAIT - current credit below preferred"
    )
    return (
        f"      {verdicts.get(quality.status, verdicts['BLOCK'])} | "
        f"min credit ${minimum_credit:.2f}, preferred ${preferred_credit:.2f}, "
        f"risk at min ${max_risk_at_minimum:.0f} | {entry}"
    )


def make_session(settings: Settings) -> Any:
    if not settings.client_secret or not settings.refresh_token:
        raise SystemExit("Missing TASTYTRADE_CLIENT_SECRET or TASTYTRADE_REFRESH_TOKEN.")
    from tastytrade import Session

    return Session(settings.client_secret, settings.refresh_token, is_test=settings.is_test)


async def unwrap_sdk(value: Any) -> Any:
    while inspect.isawaitable(value):
        value = await value
    return value


def option_kind(option: Any) -> str:
    raw = getattr(option, "option_type", "")
    value = getattr(raw, "value", raw)
    text = str(value).lower()
    if "call" in text:
        return "call"
    if "put" in text:
        return "put"
    parsed = parse_occ_option_type(str(getattr(option, "symbol", "")))
    if parsed:
        return parsed
    raise ValueError(f"Cannot determine option type for {getattr(option, 'symbol', '<unknown>')}")


def parse_occ_option_type(symbol: str) -> str | None:
    match = re.search(r"\d{6}([CP])\d{8}$", symbol.strip())
    if not match:
        return None
    return "call" if match.group(1) == "C" else "put"


def parse_occ_details(symbol: str) -> dict[str, Any] | None:
    match = re.match(r"^([A-Z/]+)\s+(\d{6})([CP])(\d{8})$", symbol.strip())
    if not match:
        return None
    root, expiration_raw, type_raw, strike_raw = match.groups()
    return {
        "underlying": root,
        "expiration": datetime.strptime(expiration_raw, "%y%m%d").date(),
        "option_type": "call" if type_raw == "C" else "put",
        "strike": float(strike_raw) / 1000,
    }


def signed_position_quantity(position: Any) -> int:
    quantity = int(abs(_float_or_none(getattr(position, "quantity", 0)) or 0))
    direction = str(getattr(getattr(position, "quantity_direction", ""), "value", getattr(position, "quantity_direction", ""))).lower()
    if "short" in direction:
        return -quantity
    raw_quantity = _float_or_none(getattr(position, "quantity", None))
    if raw_quantity is not None and raw_quantity < 0:
        return -quantity
    return quantity


def is_option_position(position: Any) -> bool:
    instrument_type = getattr(getattr(position, "instrument_type", ""), "value", getattr(position, "instrument_type", ""))
    return "option" in str(instrument_type).lower() and parse_occ_details(str(getattr(position, "symbol", ""))) is not None


def first_float_attr(obj: Any, names: list[str]) -> float | None:
    for name in names:
        value = _float_or_none(getattr(obj, name, None))
        if value is not None:
            return value
    return None


def position_to_leg(position: Any, streamer_symbol: str | None = None) -> PositionLeg | None:
    details = parse_occ_details(str(getattr(position, "symbol", "")))
    if not details:
        return None
    multiplier = first_float_attr(position, ["multiplier", "contract_multiplier", "option_multiplier"])
    created_at = getattr(position, "created_at", None)
    if isinstance(created_at, str):
        try:
            created_at = datetime.fromisoformat(created_at)
        except ValueError:
            created_at = None
    return PositionLeg(
        symbol=str(getattr(position, "symbol")),
        streamer_symbol=streamer_symbol,
        underlying=details["underlying"],
        expiration=details["expiration"],
        option_type=details["option_type"],
        strike=details["strike"],
        quantity=signed_position_quantity(position),
        average_open_price=_float_or_none(getattr(position, "average_open_price", None)),
        current_mark=first_float_attr(position, ["mark", "mark_price", "current_mark", "current_price"]),
        multiplier=int(multiplier) if multiplier else CONTRACT_MULTIPLIER,
        created_at=created_at,
    )


async def get_account(session: Any, settings: Settings, account_number: str | None) -> Any | None:
    from tastytrade import Account

    accounts = await unwrap_sdk(Account.get(session))
    target = account_number or settings.account_number
    if target:
        account = next((a for a in accounts if getattr(a, "account_number", None) == target), None)
        if account is None:
            available = ", ".join(getattr(a, "account_number", "?") for a in accounts)
            raise RuntimeError(f"account {target} not found. Available: {available}")
        return account
    if len(accounts) == 1:
        return accounts[0]
    if accounts:
        raise RuntimeError("Multiple accounts found. Set TASTY_ACCOUNT_NUMBER or pass --account.")
    return None


async def get_net_liq(session: Any, settings: Settings, account_number: str | None) -> float:
    try:
        account = await get_account(session, settings, account_number)
        if account:
            balances = await unwrap_sdk(account.get_balances(session))
            return float(balances.net_liquidating_value)
    except Exception as exc:
        print(f"Balance lookup skipped: {exc}")
    return settings.fallback_net_liq


async def resolve_position_streamers(session: Any, positions: list[Any]) -> dict[str, str]:
    from tastytrade.instruments import Option

    resolved: dict[str, str] = {}
    for position in positions:
        symbol = str(getattr(position, "symbol", ""))
        try:
            option = await unwrap_sdk(Option.get(session, symbol))
            streamer = getattr(option, "streamer_symbol", None)
            if streamer:
                resolved[symbol] = str(streamer)
        except Exception:
            continue
    return resolved


def calculate_defined_risk_max_loss(legs: list[PositionLeg]) -> float:
    return round(sum(strategy.max_loss or 0 for strategy in group_open_strategies(legs)), 2)


def leg_net_credit(leg: PositionLeg) -> float:
    if leg.average_open_price is None:
        return 0.0
    return -leg.quantity * leg.average_open_price * CONTRACT_MULTIPLIER


def strategy_net_credit(legs: list[PositionLeg]) -> float:
    return round(sum(leg_net_credit(leg) for leg in legs), 2)


def vertical_strategy(group_legs: list[PositionLeg], option_type: str) -> OpenStrategy | None:
    if len(group_legs) != 2 or any(leg.option_type != option_type for leg in group_legs):
        return None
    short = next((leg for leg in group_legs if leg.quantity < 0), None)
    long = next((leg for leg in group_legs if leg.quantity > 0), None)
    if not short or not long or abs(short.quantity) != abs(long.quantity):
        return None
    if option_type == "put" and not long.strike < short.strike:
        return None
    if option_type == "call" and not long.strike > short.strike:
        return None
    width = abs(short.strike - long.strike)
    net_credit = strategy_net_credit(group_legs)
    max_loss = max(width * CONTRACT_MULTIPLIER * abs(short.quantity) - net_credit, 0)
    return OpenStrategy(
        strategy=f"{option_type}-credit-spread",
        underlying=short.underlying,
        expiration=short.expiration,
        quantity=abs(short.quantity),
        legs=group_legs,
        max_loss=round(max_loss, 2),
        net_credit=net_credit,
        opening_side="CREDIT",
        created_at=_earliest_created_at(group_legs),
    )


def long_butterfly_strategy(group_legs: list[PositionLeg]) -> OpenStrategy | None:
    """Classify only a complete, symmetric long call/put butterfly."""
    if len(group_legs) != 3 or any(leg.average_open_price is None for leg in group_legs):
        return None
    if len({leg.underlying for leg in group_legs}) != 1 or len({leg.expiration for leg in group_legs}) != 1:
        return None
    option_types = {leg.option_type for leg in group_legs}
    if len(option_types) != 1 or next(iter(option_types)) not in {"call", "put"}:
        return None
    legs = sorted(group_legs, key=lambda leg: leg.strike)
    lower, middle, upper = legs
    quantity = abs(lower.quantity)
    if not quantity or (lower.quantity, middle.quantity, upper.quantity) != (quantity, -2 * quantity, quantity):
        return None
    if lower.strike >= middle.strike or middle.strike >= upper.strike:
        return None
    if not math.isclose(middle.strike - lower.strike, upper.strike - middle.strike):
        return None
    net_credit = strategy_net_credit(legs)
    if net_credit >= 0:
        return None
    debit = -net_credit
    width_value = middle.strike - lower.strike
    gross_width = width_value * CONTRACT_MULTIPLIER * quantity
    option_type = lower.option_type
    return OpenStrategy(
        strategy=f"long-{option_type}-butterfly",
        underlying=lower.underlying,
        expiration=lower.expiration,
        quantity=quantity,
        legs=legs,
        max_loss=round(debit, 2),
        max_profit=round(max(gross_width - debit, 0), 2),
        net_credit=net_credit,
        opening_side="DEBIT",
        created_at=_earliest_created_at(legs),
    )


def single_leg_strategy(leg: PositionLeg) -> OpenStrategy:
    side = "long" if leg.quantity > 0 else "short"
    strategy = f"{side}-{leg.option_type}"
    net_credit = strategy_net_credit([leg])
    opening_side = "CREDIT" if net_credit > 0 else "DEBIT" if net_credit < 0 else "UNKNOWN"
    max_loss: float | None = None
    note = ""
    if leg.quantity > 0:
        max_loss = abs(net_credit) if net_credit < 0 else (
            abs(leg.quantity) * (leg.average_open_price or 0) * leg.multiplier
        )
    else:
        note = "UNDEFINED RISK" if leg.option_type == "call" else "REVIEW REQUIRED"
    return OpenStrategy(
        strategy=strategy,
        underlying=leg.underlying,
        expiration=leg.expiration,
        quantity=abs(leg.quantity),
        legs=[leg],
        max_loss=round(max_loss, 2) if max_loss is not None else None,
        max_profit=None,
        net_credit=net_credit,
        opening_side=opening_side,
        note=note,
        created_at=leg.created_at,
    )


def group_open_strategies(legs: list[PositionLeg]) -> list[OpenStrategy]:
    strategies: list[OpenStrategy] = []
    grouped: dict[tuple[str, date], list[PositionLeg]] = {}
    for leg in legs:
        grouped.setdefault((leg.underlying, leg.expiration), []).append(leg)

    for (underlying, expiration), group_legs in grouped.items():
        group_legs = sorted(group_legs, key=lambda leg: (leg.option_type, leg.strike, leg.quantity))
        abs_quantities = {abs(leg.quantity) for leg in group_legs}
        quantity = min(abs_quantities) if abs_quantities else 0

        if len(group_legs) == 1:
            strategies.append(single_leg_strategy(group_legs[0]))
            continue

        put_vertical = vertical_strategy(group_legs, "put")
        if put_vertical:
            strategies.append(put_vertical)
            continue

        call_vertical = vertical_strategy(group_legs, "call")
        if call_vertical:
            strategies.append(call_vertical)
            continue

        puts = [leg for leg in group_legs if leg.option_type == "put"]
        calls = [leg for leg in group_legs if leg.option_type == "call"]
        put_vertical = vertical_strategy(puts, "put") if len(puts) == 2 else None
        call_vertical = vertical_strategy(calls, "call") if len(calls) == 2 else None
        if (
            len(group_legs) == 4
            and put_vertical
            and call_vertical
            and {abs(leg.quantity) for leg in group_legs} == {quantity}
        ):
            net_credit = strategy_net_credit(group_legs)
            put_width = max(leg.strike for leg in puts) - min(leg.strike for leg in puts)
            call_width = max(leg.strike for leg in calls) - min(leg.strike for leg in calls)
            max_loss = max(put_width, call_width) * CONTRACT_MULTIPLIER * quantity - net_credit
            strategies.append(
                OpenStrategy(
                    strategy="iron-condor",
                    underlying=underlying,
                    expiration=expiration,
                    quantity=quantity,
                    legs=group_legs,
                    max_loss=round(max(max_loss, 0), 2),
                    net_credit=net_credit,
                    opening_side="CREDIT" if net_credit > 0 else "DEBIT" if net_credit < 0 else "UNKNOWN",
                    created_at=_earliest_created_at(group_legs),
                )
            )
            continue

        butterfly = long_butterfly_strategy(group_legs)
        if butterfly:
            strategies.append(butterfly)
            continue

        if (
            len(group_legs) == 2
            and len(puts) == 1
            and len(calls) == 1
            and all(leg.quantity < 0 for leg in group_legs)
            and abs(puts[0].quantity) == abs(calls[0].quantity)
        ):
            strategies.append(
                OpenStrategy(
                    strategy="short-strangle",
                    underlying=underlying,
                    expiration=expiration,
                    quantity=abs(puts[0].quantity),
                    legs=group_legs,
                    max_loss=None,
                    net_credit=strategy_net_credit(group_legs),
                    opening_side="CREDIT",
                    note="UNDEFINED RISK",
                    created_at=_earliest_created_at(group_legs),
                )
            )
            continue

        strategies.append(
            OpenStrategy(
                strategy="unknown-complex",
                underlying=underlying,
                expiration=expiration,
                quantity=quantity,
                legs=group_legs,
                max_loss=None,
                net_credit=strategy_net_credit(group_legs),
                opening_side="CREDIT" if strategy_net_credit(group_legs) > 0 else "DEBIT" if strategy_net_credit(group_legs) < 0 else "UNKNOWN",
                note="REVIEW REQUIRED",
                created_at=_earliest_created_at(group_legs),
            )
        )
    return strategies


def _earliest_created_at(legs: list[PositionLeg]) -> datetime | None:
    """Return the earliest position created_at timestamp among a strategy's legs."""
    timestamps = [leg.created_at for leg in legs if leg.created_at is not None]
    if not timestamps:
        return None
    return min(timestamps)


def strategy_entry_credit(strategy: OpenStrategy) -> float | None:
    # TODO: Integrate journaled opening credits for broker payloads that omit average open price.
    if not strategy.legs or any(leg.average_open_price is None for leg in strategy.legs):
        return None
    credit = strategy_net_credit(strategy.legs)
    return round(credit, 2) if credit > 0 else None


def strategy_entry_debit(strategy: OpenStrategy) -> float | None:
    if not strategy.legs or any(leg.average_open_price is None for leg in strategy.legs):
        return None
    debit = -strategy_net_credit(strategy.legs)
    return round(debit, 2) if debit > 0 else None


def is_long_option_strategy(strategy: OpenStrategy) -> bool:
    return strategy.strategy in {"long-call", "long-put"}


def is_credit_strategy(strategy_type: str) -> bool:
    return strategy_type in {"put-credit-spread", "call-credit-spread", "iron-condor", "iron-fly", "short-call", "short-put", "short-strangle"}


def strategy_width_risk(strategy: OpenStrategy, entry_credit: float | None) -> float | None:
    if is_long_option_strategy(strategy):
        return strategy.max_loss
    if strategy.strategy in {"short-strangle", "short-call", "short-put", "unknown-complex"} and strategy.max_loss is None:
        return None
    puts = [leg for leg in strategy.legs if leg.option_type == "put"]
    calls = [leg for leg in strategy.legs if leg.option_type == "call"]
    widths: list[float] = []
    if len(puts) == 2:
        widths.append(max(leg.strike for leg in puts) - min(leg.strike for leg in puts))
    if len(calls) == 2:
        widths.append(max(leg.strike for leg in calls) - min(leg.strike for leg in calls))
    if not widths:
        return strategy.max_loss
    gross_width_risk = max(widths) * CONTRACT_MULTIPLIER * strategy.quantity
    if entry_credit is None:
        return round(gross_width_risk, 2)
    return round(max(gross_width_risk - entry_credit, 0), 2)


def history_strategy_type(strategy: OpenStrategy) -> str:
    """Journal label for an imported strategy: an iron condor whose short put and short call share a strike is an iron fly."""
    if strategy.strategy == "iron-condor":
        short_puts = {leg.strike for leg in strategy.legs if leg.option_type == "put" and leg.quantity < 0}
        short_calls = {leg.strike for leg in strategy.legs if leg.option_type == "call" and leg.quantity < 0}
        if len(short_puts) == 1 and short_puts == short_calls:
            return "iron-fly"
    return strategy.strategy


def strategy_strikes(strategy: OpenStrategy) -> str:
    puts = sorted([leg for leg in strategy.legs if leg.option_type == "put"], key=lambda leg: leg.strike, reverse=True)
    calls = sorted([leg for leg in strategy.legs if leg.option_type == "call"], key=lambda leg: leg.strike)
    parts: list[str] = []
    if puts:
        parts.append("/".join(f"{leg.strike:g}" for leg in puts) + "P")
    if calls:
        parts.append("/".join(f"{leg.strike:g}" for leg in calls) + "C")
    return " ".join(parts) if parts else "mixed"


def closing_mark_value(strategy: OpenStrategy, quotes: dict[str, QuotePoint]) -> float | None:
    if is_long_option_strategy(strategy):
        total = 0.0
        for leg in strategy.legs:
            mark = leg_current_mark(leg, quotes)
            if mark is None:
                return None
            total += mark * abs(leg.quantity) * leg.multiplier
        return round(total, 2)
    total = 0.0
    for leg in strategy.legs:
        quote = quotes.get(leg.streamer_symbol or "")
        if not quote:
            return None
        price = quote.ask if leg.quantity < 0 else quote.bid
        if price is None:
            return None
        total += -leg.quantity * price * CONTRACT_MULTIPLIER
    return round(total, 2)


def quote_price_for_close(leg: PositionLeg, quote: QuotePoint) -> float | None:
    preferred = quote.ask if leg.quantity < 0 else quote.bid
    return preferred if preferred is not None else quote.mid


def live_close_debit(strategy: OpenStrategy, quotes: dict[str, QuotePoint], entry_credit: float | None = None) -> float | None:
    if strategy.strategy not in {"put-credit-spread", "call-credit-spread", "iron-condor"}:
        return None
    natural_debit = 0.0
    mid_debit = 0.0
    has_mid = True
    for leg in strategy.legs:
        quote = quotes.get(leg.streamer_symbol or "")
        if not quote:
            return None
        price = quote_price_for_close(leg, quote)
        if price is None:
            return None
        signed_unit = -1 if leg.quantity > 0 else 1
        natural_debit += signed_unit * price
        if quote.mid is None:
            has_mid = False
        else:
            mid_debit += signed_unit * quote.mid
    if entry_credit and has_mid and abs(natural_debit - mid_debit) > entry_credit * 0.10:
        return round(mid_debit, 2)
    return round(natural_debit, 2)


def live_pnl_dollars(entry_credit: float | None, close_debit: float | None, quantity: int) -> float | None:
    if entry_credit is None or close_debit is None:
        return None
    return round((entry_credit - close_debit) * abs(quantity) * CONTRACT_MULTIPLIER, 2)


def leg_current_mark(leg: PositionLeg, quotes: dict[str, QuotePoint]) -> float | None:
    if leg.current_mark is not None:
        return leg.current_mark
    quote = quotes.get(leg.streamer_symbol or "")
    return quote.mid if quote else None


def leg_live_pnl(leg: PositionLeg, quotes: dict[str, QuotePoint]) -> float | None:
    mark = leg_current_mark(leg, quotes)
    if leg.average_open_price is None or mark is None:
        return None
    return round((mark - leg.average_open_price) * leg.quantity * leg.multiplier, 2)


def strategy_live_pnl(strategy: OpenStrategy, quotes: dict[str, QuotePoint]) -> float | None:
    total = 0.0
    for leg in strategy.legs:
        pnl = leg_live_pnl(leg, quotes)
        if pnl is None:
            return None
        total += pnl
    return round(total, 2)


def leg_live_pnl_natural(leg: PositionLeg, quotes: dict[str, QuotePoint]) -> float | None:
    """Leg P/L using natural close prices: bid for longs, ask for shorts.

    This reflects the realistic cash flow if the leg were closed at the
    current inside market, unlike ``leg_live_pnl`` which uses the mid price.
    """
    if leg.average_open_price is None:
        return None
    quote = quotes.get(leg.streamer_symbol or "")
    if not quote:
        return None
    price = quote.bid if leg.quantity > 0 else quote.ask
    if price is None:
        return None
    return round((price - leg.average_open_price) * leg.quantity * leg.multiplier, 2)


def strategy_live_pnl_natural(strategy: OpenStrategy, quotes: dict[str, QuotePoint]) -> float | None:
    """Strategy P/L using natural close prices for every leg."""
    total = 0.0
    for leg in strategy.legs:
        pnl = leg_live_pnl_natural(leg, quotes)
        if pnl is None:
            return None
        total += pnl
    return round(total, 2)


def strategy_pnl_pct_natural(strategy: OpenStrategy, quotes: dict[str, QuotePoint]) -> float | None:
    """P/L percentage based on natural close prices.

    Uses the same base as the monitor (entry credit for credit strategies,
    entry debit for long options) but the numerator is the natural P/L.
    """
    pnl = strategy_live_pnl_natural(strategy, quotes)
    if pnl is None:
        return None
    credit = strategy_entry_credit(strategy)
    if credit is not None and credit > 0:
        return round(pnl / credit, 4)
    debit = strategy_entry_debit(strategy)
    if debit is not None and debit > 0:
        return round(pnl / debit, 4)
    net_credit = getattr(strategy, "net_credit", None)
    if isinstance(net_credit, (int, float)) and net_credit != 0:
        return round(pnl / abs(net_credit), 4)
    return None


def quote_debug(leg: PositionLeg, quote: QuotePoint | None) -> str:
    side = "short" if leg.quantity < 0 else "long"
    suffix = "P" if leg.option_type == "put" else "C"
    if not quote:
        return f"{side} {leg.strike:g}{suffix}: no quote"
    return (
        f"{side} {leg.strike:g}{suffix}: "
        f"bid {quote.bid if quote.bid is not None else 'n/a'} "
        f"ask {quote.ask if quote.ask is not None else 'n/a'} "
        f"mid {quote.mid if quote.mid is not None else 'n/a'}"
    )


def leg_live_pnl_debug(leg: PositionLeg, quotes: dict[str, QuotePoint]) -> str:
    quote = quotes.get(leg.streamer_symbol or "")
    mark = leg_current_mark(leg, quotes)
    pnl = leg_live_pnl(leg, quotes)
    direction = "short" if leg.quantity < 0 else "long"
    return (
        f"{leg.symbol} qty {abs(leg.quantity)} {direction} | "
        f"avg {leg.average_open_price if leg.average_open_price is not None else 'UNKNOWN'} | "
        f"mark {mark if mark is not None else 'UNKNOWN'} | "
        f"bid {quote.bid if quote and quote.bid is not None else 'n/a'} | "
        f"ask {quote.ask if quote and quote.ask is not None else 'n/a'} | "
        f"multiplier {leg.multiplier} | "
        f"pnl {format_money(pnl)}"
    )


def monitor_live_pnl_debug(
    strategies: list[OpenStrategy],
    quotes: dict[str, QuotePoint],
    source_account: str | None,
    journal_estimates: dict[str, JournalLivePnl] | None = None,
) -> str:
    journal_estimates = journal_estimates or {}
    lines: list[str] = []
    for strategy in strategies:
        total = strategy_live_pnl(strategy, quotes)
        journal = journal_estimates.get(journal_trade_id(strategy, source_account))
        journal_pnl = journal.pnl if journal else None
        lines.append(f"{strategy.underlying} {strategy.strategy} total {format_money(total)}")
        for leg in sorted(strategy.legs, key=lambda item: (item.option_type, item.strike, item.quantity)):
            lines.append("  " + leg_live_pnl_debug(leg, quotes))
        lines.append(f"  grouped strategy total {format_money(total)}")
        lines.append(f"  journal estimate {format_money(journal_pnl)}")
        if total is not None and journal_pnl is not None:
            lines.append(f"  difference {format_money(total - journal_pnl)}")
        else:
            lines.append("  difference UNKNOWN")
        lines.append("")
    return "\n".join(lines).strip()


def strategy_greeks(strategy: OpenStrategy, greeks: dict[str, GreekPoint]) -> tuple[float, float]:
    delta = 0.0
    theta = 0.0
    for leg in strategy.legs:
        point = greeks.get(leg.streamer_symbol or "")
        if point:
            delta += leg.quantity * point.delta * CONTRACT_MULTIPLIER
            theta += leg.quantity * point.theta * CONTRACT_MULTIPLIER
    return round(delta, 1), round(theta, 2)


def wing_width_for_short(strategy: OpenStrategy, short_leg: PositionLeg) -> float | None:
    same_type_longs = [
        leg for leg in strategy.legs if leg.option_type == short_leg.option_type and leg.quantity > 0
    ]
    if not same_type_longs:
        return None
    if short_leg.option_type == "put":
        protected = [leg for leg in same_type_longs if leg.strike < short_leg.strike]
    else:
        protected = [leg for leg in same_type_longs if leg.strike > short_leg.strike]
    if not protected:
        return None
    return min(abs(short_leg.strike - leg.strike) for leg in protected)


def side_threat_label(option_type: str, state: str, distance: float, underlying_price: float) -> str:
    proximity = distance / underlying_price if underlying_price > 0 else 0.0
    if state == "defend":
        side = "lower-side" if option_type == "put" else "upper-side"
        return f"{side} threatened ({proximity:.0%})"
    side = "put-side" if option_type == "put" else "call-side"
    return f"{side} {state} ({proximity:.0%})"


def short_strike_threat(strategy: OpenStrategy, underlying_price: float | None, proximity_pct: float) -> tuple[str, str, list[str]]:
    if underlying_price is None or underlying_price <= 0:
        return "n/a", "", []
    tags: list[str] = []
    checks: list[tuple[str, PositionLeg, float, bool, bool]] = []
    for leg in strategy.legs:
        if leg.quantity >= 0:
            continue
        distance = abs(underlying_price - leg.strike)
        width = wing_width_for_short(strategy, leg)
        if width:
            defend_zone = width * 0.30
            watch_zone = width * 0.60
        else:
            defend_zone = underlying_price * proximity_pct
            watch_zone = defend_zone * 2
        if leg.option_type == "put":
            defend = underlying_price <= leg.strike + defend_zone
            watch = underlying_price <= leg.strike + watch_zone
        else:
            defend = underlying_price >= leg.strike - defend_zone
            watch = underlying_price >= leg.strike - watch_zone
        checks.append(("put side" if leg.option_type == "put" else "call side", leg, distance, defend, watch))
    if not checks:
        return "n/a", "", []
    side, leg, distance, defend, watch = min(checks, key=lambda item: item[2])
    suffix = "P" if leg.option_type == "put" else "C"
    detail = f"{side}: short {leg.strike:g}{suffix} ${distance:.2f} away"
    if defend:
        tags.append("[DEFEND]")
        return side_threat_label(leg.option_type, "defend", distance, underlying_price), detail, tags
    if watch:
        return side_threat_label(leg.option_type, "watch", distance, underlying_price), detail, tags
    return side_threat_label(leg.option_type, "safe", distance, underlying_price), detail, tags


def monitor_status_and_action(
    strategy: OpenStrategy,
    dte: int,
    entry_credit: float | None,
    current_mark: float | None,
    pnl: float | None,
    pnl_pct: float | None,
    threat: str,
    threat_detail: str,
) -> tuple[str, str, list[str], list[str]]:
    tags: list[str] = []
    details: list[str] = []
    if strategy.strategy in {"unknown-complex", "short-strangle", "short-call", "short-put"} or strategy.note in {"REVIEW REQUIRED", "UNDEFINED RISK"}:
        return "REVIEW", "Review manually in tastytrade", ["[REVIEW]"], ["Strategy cannot be safely classified."]
    if is_long_option_strategy(strategy):
        if dte <= 0:
            tags.append("[0DTE]")
            return "EXPIRY RISK", "Manage before close", tags, details + ["Long option expires today."]
        if dte <= 7:
            tags.append("[DTE]")
            return "EXPIRY RISK", "Review long option expiry risk", tags, details + [f"{dte} DTE long option needs closer monitoring."]
        if pnl_pct is not None and pnl_pct >= 0.50:
            tags.append("[PROFIT]")
            return "TAKE PROFIT", "Review long option profit", tags, details + ["Long option is up at least 50% of debit paid."]
        if pnl_pct is not None and pnl_pct <= -0.50:
            tags.append("[LOSS]")
            return "WATCH", "Review long option loss", tags, details + ["Long option is down at least 50% of debit paid."]
        return "HOLD", "Hold / review manually", tags, details
    if entry_credit is None:
        tags.append("[UNKNOWN-CREDIT]")
        details.append("Entry credit unknown; risk, proximity, and DTE checks still apply.")
    if dte <= 0:
        tags.append("[0DTE]")
        return (
            "EXPIRY RISK",
            "Manage before close",
            tags,
            details + ["0DTE defined-risk position. Avoid letting max-risk spreads drift unmanaged into close."],
        )
    if "threatened" in threat:
        tags.append("[DEFEND]")
        return "DEFEND", "Review threatened short strikes", tags, details + [f"Underlying within adjustment zone of {threat_detail}."]
    if pnl is not None and entry_credit is not None and current_mark is not None and current_mark >= entry_credit * 2:
        return "LOSS WARNING", "Review spread expansion", tags, details + ["Spread value is at least 2x original credit."]
    if pnl_pct is not None and pnl_pct >= 0.50:
        tags.append("[PROFIT]")
        return "TAKE PROFIT", "Close or work order near target", tags, details + ["Close or work order near 50% max profit target."]
    if pnl_pct is not None and pnl_pct >= 0.35:
        tags.append("[PROFIT]")
        return "WATCH", "Watch - nearing profit target", tags, details + ["Position is nearing the profit management zone."]
    if dte <= 7:
        tags.append("[0DTE]" if dte == 0 else "[DTE]")
        return "DTE WARNING", "Watch expiration risk", tags, details + [f"{dte} DTE position needs closer monitoring."]
    return "HOLD", "Hold - no action", tags, details


def monitor_row(
    strategy: OpenStrategy,
    quotes: dict[str, QuotePoint],
    greeks: dict[str, GreekPoint],
    underlying_prices: dict[str, float],
    today: date,
    proximity_pct: float = 0.02,
) -> MonitorRow:
    dte = (strategy.expiration - today).days
    entry_credit = strategy_entry_credit(strategy)
    entry_debit = strategy_entry_debit(strategy)
    current_mark = closing_mark_value(strategy, quotes)
    pnl = strategy_live_pnl(strategy, quotes)
    pnl_base = entry_debit if is_long_option_strategy(strategy) else entry_credit
    pnl_pct = round(pnl / pnl_base, 4) if pnl is not None and pnl_base and pnl_base > 0 else None
    underlying_price = underlying_prices.get(strategy.underlying)
    if is_long_option_strategy(strategy):
        threat, threat_detail, threat_tags = "n/a", "", []
    else:
        threat, threat_detail, threat_tags = short_strike_threat(strategy, underlying_price, proximity_pct)
    status, action, tags, details = monitor_status_and_action(
        strategy, dte, entry_credit, current_mark, pnl, pnl_pct, threat, threat_detail
    )
    delta, theta = strategy_greeks(strategy, greeks)
    max_risk = strategy_width_risk(strategy, entry_credit)
    return MonitorRow(
        symbol=strategy.underlying,
        strategy=strategy.strategy,
        expiration=strategy.expiration,
        dte=dte,
        strikes=strategy_strikes(strategy),
        quantity=strategy.quantity,
        entry_credit=entry_credit,
        current_mark=current_mark,
        pnl=pnl,
        pnl_pct=pnl_pct,
        max_risk=max_risk,
        underlying_price=underlying_price,
        threat=threat,
        threat_detail=threat_detail,
        delta=delta,
        theta=theta,
        status=status,
        action=action,
        tags=list(dict.fromkeys(tags + threat_tags)),
        details=details,
        legs=strategy.legs,
    )


def dte_bucket_label(expiration: date, today: date) -> str:
    dte = (expiration - today).days
    if dte <= 0:
        return "0DTE"
    if dte <= 7:
        return "1-7 DTE"
    if dte <= 30:
        return "8-30 DTE"
    return "31+ DTE"


def _alert_row_dict(strategy: OpenStrategy, row: MonitorRow) -> dict[str, Any]:
    """Build a plain dict for Telegram alert evaluation, preserving created_at."""
    data = row.model_dump()
    created_at = strategy.created_at
    data["created_at"] = created_at.isoformat() if created_at is not None else None
    return data
    dte = (expiration - today).days
    if dte <= 0:
        return "0DTE"
    if dte <= 7:
        return "1-7 DTE"
    if dte <= 30:
        return "8-30 DTE"
    return "31+ DTE"


def bucket_open_strategies(
    strategies: list[OpenStrategy],
    greeks: dict[str, GreekPoint],
    quotes: dict[str, QuotePoint],
    today: date,
) -> list[PortfolioBucket]:
    buckets = {label: PortfolioBucket(label=label) for label in DTE_BUCKET_LABELS}
    for strategy in strategies:
        bucket = buckets[dte_bucket_label(strategy.expiration, today)]
        bucket.grouped_strategies += 1
        bucket.defined_risk = round(bucket.defined_risk + (strategy.max_loss or 0), 2)
        for leg in strategy.legs:
            point = greeks.get(leg.streamer_symbol or "")
            if point:
                bucket.delta += leg.quantity * point.delta * CONTRACT_MULTIPLIER
                bucket.theta += leg.quantity * point.theta * CONTRACT_MULTIPLIER
            if leg.quantity < 0:
                quote = quotes.get(leg.streamer_symbol or "")
                mark = quote.mid if quote else leg.average_open_price
                if mark is not None:
                    bucket.short_premium += abs(leg.quantity) * mark * CONTRACT_MULTIPLIER
    for bucket in buckets.values():
        bucket.delta = round(bucket.delta, 1)
        bucket.theta = round(bucket.theta, 2)
        bucket.short_premium = round(bucket.short_premium, 2)
    return [buckets[label] for label in DTE_BUCKET_LABELS]


def theta_health_warning(state: PortfolioState) -> str | None:
    if state.portfolio_theta >= 0 or state.open_positions <= 0:
        return None
    bucket_by_label = {bucket.label: bucket for bucket in state.expiry_buckets}
    zero_dte_theta = bucket_by_label.get("0DTE", PortfolioBucket(label="0DTE")).theta
    non_zero_dte_theta = sum(bucket.theta for bucket in state.expiry_buckets if bucket.label != "0DTE")
    if abs(zero_dte_theta) > abs(state.portfolio_theta) * 0.75:
        return "0DTE position dominates portfolio theta"
    if non_zero_dte_theta < 0:
        return "theta is low or negative for premium selling"
    if not state.expiry_buckets:
        return "theta is low or negative for premium selling"
    return None


def classify_portfolio_health(state: PortfolioState, settings: Settings) -> PortfolioState:
    warnings: list[str] = []
    max_portfolio_risk = state.net_liq * settings.max_portfolio_risk_pct
    status = "HEALTHY"
    if state.open_risk > max_portfolio_risk:
        status = "BLOCK NEW RISK"
        warnings.append("open risk exceeds configured portfolio max risk")
    if state.open_positions > settings.max_open_positions:
        status = "CAUTION" if status == "HEALTHY" else status
        warnings.append("position count exceeds configured max")
    if state.undefined_risk_count:
        status = "CAUTION" if status == "HEALTHY" else status
        warnings.append("undefined-risk strategy present")
    if state.review_required_count:
        status = "CAUTION" if status == "HEALTHY" else status
        warnings.append("complex strategy requires review")
    if abs(state.portfolio_delta) >= settings.max_abs_delta_exposure * 0.75:
        status = "CAUTION" if status == "HEALTHY" else status
        warnings.append("directional delta is concentrated")
    theta_warning = theta_health_warning(state)
    if theta_warning:
        status = "CAUTION" if status == "HEALTHY" else status
        warnings.append(theta_warning)
    state.health_status = status
    state.health_warnings = warnings
    return state


async def live_portfolio_state(
    session: Any,
    settings: Settings,
    account_number: str | None,
    quote_timeout: float,
) -> PortfolioState:
    try:
        account = await get_account(session, settings, account_number)
        if not account:
            return open_portfolio_state(settings.fallback_net_liq)
        balances = await unwrap_sdk(account.get_balances(session))
        positions = await unwrap_sdk(account.get_positions(session))
    except Exception as exc:
        print(f"Portfolio lookup skipped: {exc}")
        return classify_portfolio_health(open_portfolio_state(settings.fallback_net_liq), settings)

    net_liq = float(balances.net_liquidating_value)
    option_positions = [position for position in positions if is_option_position(position)]
    streamers = await resolve_position_streamers(session, option_positions)
    legs = [
        leg
        for leg in (position_to_leg(position, streamers.get(str(getattr(position, "symbol", "")))) for position in option_positions)
        if leg is not None
    ]
    streamer_symbols = [leg.streamer_symbol for leg in legs if leg.streamer_symbol]
    greeks = await collect_greek_points(session, streamer_symbols, min(quote_timeout, 4.0)) if streamer_symbols else {}
    quotes = await collect_quotes(session, streamer_symbols, min(quote_timeout, 4.0)) if streamer_symbols else {}

    portfolio_delta = 0.0
    portfolio_theta = 0.0
    short_premium = 0.0
    for leg in legs:
        point = greeks.get(leg.streamer_symbol or "")
        if point:
            portfolio_delta += leg.quantity * point.delta * CONTRACT_MULTIPLIER
            portfolio_theta += leg.quantity * point.theta * CONTRACT_MULTIPLIER
        if leg.quantity < 0:
            quote = quotes.get(leg.streamer_symbol or "")
            mark = quote.mid if quote else leg.average_open_price
            if mark is not None:
                short_premium += abs(leg.quantity) * mark * CONTRACT_MULTIPLIER

    buying_power_used = _float_or_none(getattr(balances, "maintenance_requirement", None))
    if buying_power_used is None:
        equity_bp = _float_or_none(getattr(balances, "equity_buying_power", None))
        if equity_bp is not None:
            buying_power_used = max(net_liq - equity_bp, 0)

    strategies = group_open_strategies(legs)
    defined_risk = sum(strategy.max_loss or 0 for strategy in strategies)
    undefined_count = sum(1 for strategy in strategies if strategy.note == "UNDEFINED RISK")
    review_count = sum(1 for strategy in strategies if strategy.note == "REVIEW REQUIRED")

    state = PortfolioState(
        net_liq=net_liq,
        open_positions=len(strategies),
        open_risk=round(defined_risk, 2),
        raw_option_legs=len(option_positions),
        grouped_strategies=len(strategies),
        open_strategy_symbols=sorted({strategy.underlying.upper() for strategy in strategies}),
        undefined_risk_count=undefined_count,
        review_required_count=review_count,
        portfolio_delta=round(portfolio_delta, 1),
        portfolio_theta=round(portfolio_theta, 2),
        buying_power_used=buying_power_used,
        short_premium_exposure=round(short_premium, 2),
        expiry_buckets=bucket_open_strategies(strategies, greeks, quotes, date.today()),
    )
    return classify_portfolio_health(state, settings)


async def live_open_strategy_context(
    session: Any,
    settings: Settings,
    account_number: str | None,
    quote_timeout: float,
) -> tuple[PortfolioState, list[OpenStrategy], dict[str, QuotePoint], dict[str, GreekPoint], dict[str, float]]:
    account = await get_account(session, settings, account_number)
    if not account:
        state = classify_portfolio_health(open_portfolio_state(settings.fallback_net_liq), settings)
        return state, [], {}, {}, {}
    balances = await unwrap_sdk(account.get_balances(session))
    positions = await unwrap_sdk(account.get_positions(session))
    net_liq = float(balances.net_liquidating_value)
    option_positions = [position for position in positions if is_option_position(position)]
    streamers = await resolve_position_streamers(session, option_positions)
    legs = [
        leg
        for leg in (position_to_leg(position, streamers.get(str(getattr(position, "symbol", "")))) for position in option_positions)
        if leg is not None
    ]
    strategies = group_open_strategies(legs)
    streamer_symbols = sorted({leg.streamer_symbol for leg in legs if leg.streamer_symbol})
    underlying_symbols = sorted({strategy.underlying for strategy in strategies})
    quote_symbols = sorted(set(streamer_symbols + underlying_symbols))
    quotes = await collect_quotes(session, quote_symbols, min(quote_timeout, 6.0)) if quote_symbols else {}
    greeks = await collect_greek_points(session, streamer_symbols, min(quote_timeout, 6.0)) if streamer_symbols else {}
    underlying_prices = {
        symbol: quote.mid
        for symbol in underlying_symbols
        if (quote := quotes.get(symbol)) and quote.mid is not None
    }

    portfolio_delta = 0.0
    portfolio_theta = 0.0
    short_premium = 0.0
    for leg in legs:
        point = greeks.get(leg.streamer_symbol or "")
        if point:
            portfolio_delta += leg.quantity * point.delta * CONTRACT_MULTIPLIER
            portfolio_theta += leg.quantity * point.theta * CONTRACT_MULTIPLIER
        if leg.quantity < 0:
            quote = quotes.get(leg.streamer_symbol or "")
            mark = quote.mid if quote else leg.average_open_price
            if mark is not None:
                short_premium += abs(leg.quantity) * mark * CONTRACT_MULTIPLIER

    buying_power_used = _float_or_none(getattr(balances, "maintenance_requirement", None))
    if buying_power_used is None:
        equity_bp = _float_or_none(getattr(balances, "equity_buying_power", None))
        if equity_bp is not None:
            buying_power_used = max(net_liq - equity_bp, 0)

    defined_risk = sum(strategy_width_risk(strategy, strategy_entry_credit(strategy)) or 0 for strategy in strategies)
    undefined_count = sum(1 for strategy in strategies if strategy.note == "UNDEFINED RISK")
    review_count = sum(1 for strategy in strategies if strategy.note == "REVIEW REQUIRED")
    state = PortfolioState(
        net_liq=net_liq,
        open_positions=len(strategies),
        open_risk=round(defined_risk, 2),
        raw_option_legs=len(option_positions),
        grouped_strategies=len(strategies),
        open_strategy_symbols=sorted({strategy.underlying.upper() for strategy in strategies}),
        undefined_risk_count=undefined_count,
        review_required_count=review_count,
        portfolio_delta=round(portfolio_delta, 1),
        portfolio_theta=round(portfolio_theta, 2),
        buying_power_used=buying_power_used,
        short_premium_exposure=round(short_premium, 2),
        expiry_buckets=bucket_open_strategies(strategies, greeks, quotes, date.today()),
    )
    return classify_portfolio_health(state, settings), strategies, quotes, greeks, underlying_prices


def normalize_chain(chain: Any, expiration: date) -> list[ChainOption]:
    options = chain.get(expiration, []) if isinstance(chain, dict) else []
    normalized = []
    for opt in options:
        streamer_symbol = getattr(opt, "streamer_symbol", None)
        occ_symbol = getattr(opt, "symbol", None)
        strike = getattr(opt, "strike_price", None)
        if streamer_symbol and occ_symbol and strike is not None:
            try:
                kind = option_kind(opt)
            except ValueError:
                continue
            parsed_kind = parse_occ_option_type(str(occ_symbol))
            normalized.append(
                ChainOption(
                    occ_symbol=str(occ_symbol),
                    streamer_symbol=str(streamer_symbol),
                    option_type=parsed_kind or kind,
                    strike=float(strike),
                    expiration=expiration,
                )
            )
    return normalized


def third_friday(year: int, month: int) -> date:
    day = date(year, month, 1)
    while day.weekday() != 4:
        day = day.replace(day=day.day + 1)
    return day.replace(day=day.day + 14)


def is_fallback_monthly_expiration(expiration: date) -> bool:
    standard = third_friday(expiration.year, expiration.month)
    return expiration in {standard, standard.replace(day=standard.day - 1)}


def expiration_metadata_value(option: Any, name: str) -> Any:
    if isinstance(option, dict):
        return option.get(name) or option.get(name.replace("_", "-"))
    return getattr(option, name, None)


def normalize_expiration_cycle(value: Any) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip().lower().replace("_", "-")
    if normalized in {"regular", "monthly", "monthlies", "monthly-expiration"}:
        return "monthly"
    if normalized in {"weekly", "weeklys", "weekly-expiration"}:
        return "weekly"
    return None


def infer_expiration_infos(chain: Any) -> list[ExpirationInfo]:
    if not isinstance(chain, dict):
        return []
    infos: list[ExpirationInfo] = []
    for expiration, options in chain.items():
        if not isinstance(expiration, date):
            continue
        metadata_cycle = None
        for option in options or []:
            for field_name in ("expiration_type", "option_chain_type"):
                metadata_cycle = normalize_expiration_cycle(expiration_metadata_value(option, field_name))
                if metadata_cycle:
                    break
            if metadata_cycle:
                break
        cycle = metadata_cycle or ("monthly" if is_fallback_monthly_expiration(expiration) else "weekly")
        infos.append(ExpirationInfo(expiration=expiration, cycle=cycle, metadata_cycle=metadata_cycle))
    return infos


def cycle_no_exp_tag(expiration_cycle: ExpirationCycle) -> str:
    return {
        "monthly": "[NO-MONTHLY-EXP]",
        "weekly": "[NO-WEEKLY-EXP]",
        "any": "[NO-EXP]",
    }[expiration_cycle]


def cycle_expiration_label(expiration_cycle: ExpirationCycle) -> str:
    return "expiration" if expiration_cycle == "any" else f"{expiration_cycle} expiration"


def select_target_expiration(
    chain_or_expirations: Any,
    today: date,
    dte_min: int,
    dte_max: int,
    target_dte: int,
    expiration_cycle: ExpirationCycle = "any",
) -> ExpirationSelection | None:
    if isinstance(chain_or_expirations, dict):
        expiration_infos = infer_expiration_infos(chain_or_expirations)
    else:
        expiration_infos = [
            ExpirationInfo(
                expiration=expiration,
                cycle="monthly" if is_fallback_monthly_expiration(expiration) else "weekly",
            )
            for expiration in chain_or_expirations
            if isinstance(expiration, date)
        ]
    in_range = [
        ExpirationSelection(
            expiration=info.expiration,
            dte=(info.expiration - today).days,
            target_dte=target_dte,
            cycle=info.cycle,
        )
        for info in expiration_infos
        if (expiration_cycle == "any" or info.cycle == expiration_cycle)
        and dte_min <= (info.expiration - today).days <= dte_max
    ]
    if not in_range:
        return None
    return min(in_range, key=lambda selection: (abs(selection.dte - target_dte), selection.expiration))


def nearest_expiration_summary(chain_or_expirations: Any, today: date, expiration_cycle: ExpirationCycle = "any") -> str:
    if isinstance(chain_or_expirations, dict):
        expiration_infos = infer_expiration_infos(chain_or_expirations)
    else:
        expiration_infos = [
            ExpirationInfo(
                expiration=expiration,
                cycle="monthly" if is_fallback_monthly_expiration(expiration) else "weekly",
            )
            for expiration in chain_or_expirations
            if isinstance(expiration, date)
        ]
    future_expirations = [
        info.expiration
        for info in expiration_infos
        if (expiration_cycle == "any" or info.cycle == expiration_cycle) and (info.expiration - today).days >= 0
    ]
    if not future_expirations:
        return ""
    nearest = min(future_expirations, key=lambda expiration: (expiration - today).days)
    cycle_text = "" if expiration_cycle == "any" else f" {expiration_cycle}"
    return f"; nearest{cycle_text} expiry: {nearest.isoformat()} ({(nearest - today).days} DTE)"


async def collect_greeks(session: Any, symbols: list[str], timeout: float, data_status: MarketDataStatus | None = None) -> dict[str, float]:
    points = await collect_greek_points(session, symbols, timeout, data_status)
    return {symbol: point.delta for symbol, point in points.items()}


async def collect_greek_points_from_streamer(
    streamer: Any,
    event_type: Any,
    symbols: list[str],
    timeout: float,
) -> dict[str, GreekPoint]:
    greeks: dict[str, GreekPoint] = {}
    await streamer.subscribe(event_type, symbols)
    end = asyncio.get_running_loop().time() + timeout
    while len(greeks) < len(symbols) and asyncio.get_running_loop().time() < end:
        try:
            event = await asyncio.wait_for(streamer.get_event(event_type), timeout=0.75)
        except asyncio.TimeoutError:
            continue
        symbol = getattr(event, "event_symbol", None)
        delta = getattr(event, "delta", None)
        if symbol:
            greeks[str(symbol)] = GreekPoint(
                delta=_float_or_none(delta) or 0.0,
                theta=_float_or_none(getattr(event, "theta", None)) or 0.0,
            )
    return greeks


async def collect_quote_points_from_streamer(
    streamer: Any,
    event_type: Any,
    symbols: list[str],
    timeout: float,
) -> dict[str, QuotePoint]:
    quotes: dict[str, QuotePoint] = {}
    await streamer.subscribe(event_type, symbols)
    end = asyncio.get_running_loop().time() + timeout
    while len(quotes) < len(symbols) and asyncio.get_running_loop().time() < end:
        try:
            event = await asyncio.wait_for(streamer.get_event(event_type), timeout=0.75)
        except asyncio.TimeoutError:
            continue
        symbol = getattr(event, "event_symbol", None)
        if symbol:
            quotes[str(symbol)] = QuotePoint(
                symbol=str(symbol),
                bid=_float_or_none(getattr(event, "bid_price", None)),
                ask=_float_or_none(getattr(event, "ask_price", None)),
                last=_float_or_none(getattr(event, "price", None)),
            )
    return quotes


async def collect_greek_points(
    session: Any,
    symbols: list[str],
    timeout: float,
    data_status: MarketDataStatus | None = None,
) -> dict[str, GreekPoint]:
    from tastytrade import DXLinkStreamer
    from tastytrade.dxfeed import Greeks

    greeks: dict[str, GreekPoint] = {}
    if not symbols:
        return greeks
    last_exc: Exception | None = None
    for attempt in range(DXLINK_ATTEMPTS):
        try:
            async with DXLinkStreamer(session) as streamer:
                greeks = await collect_greek_points_from_streamer(streamer, Greeks, symbols, timeout)
            last_exc = None
            break
        except Exception as exc:
            last_exc = exc
            if attempt + 1 < DXLINK_ATTEMPTS:
                await asyncio.sleep(0.5)
                continue
            if data_status:
                data_status.mark_greeks_unavailable(exc)
    if data_status and symbols and len(greeks) < len(symbols) and data_status.dxlink_greeks_available:
        data_status.mark_greeks_unavailable(last_exc or asyncio.TimeoutError("partial or missing DXLink greeks"))
    return greeks


async def collect_quotes(
    session: Any,
    symbols: list[str],
    timeout: float,
    data_status: MarketDataStatus | None = None,
) -> dict[str, QuotePoint]:
    from tastytrade import DXLinkStreamer
    from tastytrade.dxfeed import Quote

    quotes: dict[str, QuotePoint] = {}
    if not symbols:
        return quotes
    last_exc: Exception | None = None
    for attempt in range(DXLINK_ATTEMPTS):
        try:
            async with DXLinkStreamer(session) as streamer:
                quotes = await collect_quote_points_from_streamer(streamer, Quote, symbols, timeout)
            last_exc = None
            break
        except Exception as exc:
            last_exc = exc
            if attempt + 1 < DXLINK_ATTEMPTS:
                await asyncio.sleep(0.5)
                continue
            if data_status:
                data_status.mark_quotes_unavailable(exc)
    if data_status and symbols and len(quotes) < len(symbols) and data_status.dxlink_quotes_available:
        data_status.mark_quotes_unavailable(last_exc or asyncio.TimeoutError("partial or missing DXLink quotes"))
    return quotes


async def collect_scan_market_data(
    session: Any,
    underlying: str,
    expiration: date,
    dte: int,
    options: list[ChainOption],
    widths: list[float],
    target_delta: float,
    greeks_timeout: float,
    quote_timeout: float,
    data_status: MarketDataStatus | None = None,
    allowed_strategies: set[StrategyType] | None = None,
) -> tuple[dict[str, float], dict[str, QuotePoint]]:
    from tastytrade import DXLinkStreamer
    from tastytrade.dxfeed import Greeks, Quote

    greek_symbols = [option.streamer_symbol for option in options]
    if not greek_symbols:
        return {}, {}

    greek_points: dict[str, GreekPoint] = {}
    quotes: dict[str, QuotePoint] = {}
    quote_symbols: list[str] = []
    last_exc: Exception | None = None
    failed_stage = "greeks"
    for attempt in range(DXLINK_ATTEMPTS):
        try:
            async with DXLinkStreamer(session) as streamer:
                failed_stage = "greeks"
                greek_points = await collect_greek_points_from_streamer(streamer, Greeks, greek_symbols, greeks_timeout)
                greeks = {symbol: point.delta for symbol, point in greek_points.items()}
                if not greeks:
                    last_exc = asyncio.TimeoutError("missing DXLink greeks")
                    break
                preview: list[StrategyCandidate] = []
                for width in widths:
                    preview.extend(
                        build_candidates(
                            underlying,
                            expiration,
                            dte,
                            options,
                            greeks,
                            {},
                            width,
                            target_delta,
                            require_quotes=False,
                            allowed_strategies=allowed_strategies,
                        )
                    )
                quote_symbols = sorted({leg.streamer_symbol for candidate in preview for leg in candidate.legs})
                failed_stage = "quotes"
                quotes = await collect_quote_points_from_streamer(streamer, Quote, quote_symbols, quote_timeout) if quote_symbols else {}
            last_exc = None
            break
        except Exception as exc:
            last_exc = exc
            if attempt + 1 < DXLINK_ATTEMPTS:
                await asyncio.sleep(0.5)
                continue
            if data_status:
                if failed_stage == "quotes":
                    data_status.mark_quotes_unavailable(exc)
                else:
                    data_status.mark_greeks_unavailable(exc)

    if data_status and greek_symbols and not greek_points and data_status.dxlink_greeks_available:
        data_status.mark_greeks_unavailable(last_exc or asyncio.TimeoutError("partial or missing DXLink greeks"))
    if data_status and quote_symbols and len(quotes) < len(quote_symbols) and data_status.dxlink_quotes_available:
        data_status.mark_quotes_unavailable(last_exc or asyncio.TimeoutError("partial or missing DXLink quotes"))
    return {symbol: point.delta for symbol, point in greek_points.items()}, quotes


async def collect_underlying_mark(session: Any, symbol: str, timeout: float) -> float | None:
    quotes = await collect_quotes(session, [symbol], timeout)
    quote = quotes.get(symbol)
    return quote.mid if quote else None


def _float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        if isinstance(value, Decimal):
            value = float(value)
        if isinstance(value, str):
            value = value.strip().rstrip("%")
        result = float(value)
        if result != result:
            return None
        return result
    except (TypeError, ValueError):
        return None


def unique_symbols(symbols: list[str]) -> list[str]:
    return list(dict.fromkeys(symbol for symbol in symbols if symbol))


def symbol_chunks(symbols: list[str], chunk_size: int) -> list[list[str]]:
    size = max(int(chunk_size), 1)
    deduped = unique_symbols(symbols)
    return [deduped[index:index + size] for index in range(0, len(deduped), size)]


def data_event_symbol(event: Any) -> str | None:
    symbol = getattr(event, "event_symbol", None)
    return str(symbol) if symbol else None


class DXLinkScanMarketData:
    def __init__(
        self,
        streamer: Any,
        cache: MarketDataSnapshotCache,
        status: MarketDataStatus,
        chunk_size: int = DXLINK_CHUNK_SIZE,
        retry_chunk_size: int = DXLINK_RETRY_CHUNK_SIZE,
        greek_timeout_seconds: float = DXLINK_GREEK_TIMEOUT_SECONDS,
        quote_timeout_seconds: float = DXLINK_QUOTE_TIMEOUT_SECONDS,
    ) -> None:
        self.streamer = streamer
        self.cache = cache
        self.status = status
        self.chunk_size = chunk_size
        self.retry_chunk_size = retry_chunk_size
        self.greek_timeout_seconds = greek_timeout_seconds
        self.quote_timeout_seconds = quote_timeout_seconds

    async def collect_greeks(self, symbols: list[str]) -> None:
        from tastytrade.dxfeed import Greeks

        await self._collect_chunks("Greeks", Greeks, unique_symbols(symbols), self.greek_timeout_seconds)

    async def collect_quotes(self, symbols: list[str]) -> None:
        from tastytrade.dxfeed import Quote

        await self._collect_chunks("Quote", Quote, unique_symbols(symbols), self.quote_timeout_seconds)

    async def _collect_chunks(self, label: str, event_type: Any, symbols: list[str], timeout: float) -> None:
        if not symbols:
            return
        requested = self.status.greek_requested_symbols if label == "Greeks" else self.status.quote_requested_symbols
        requested.update(symbols)
        if self.status.debug_dxlink:
            self.status.debug_lines.append(f"{label} requested {len(symbols)} symbols")
            self.status.debug_lines.append(f"{label} sample subscription symbols: {', '.join(symbols[:5])}")
        missing: set[str] = set()
        chunks = symbol_chunks(symbols, self.chunk_size)
        for index, chunk in enumerate(chunks, start=1):
            if self.status.debug_dxlink:
                self.status.debug_lines.append(f"{label} chunk {index}/{len(chunks)} size {len(chunk)}")
            missing.update(await self._collect_chunk(label, event_type, chunk, timeout))
            await asyncio.sleep(0.05)
        if missing:
            retry_chunks = symbol_chunks(sorted(missing), self.retry_chunk_size)
            if self.status.debug_dxlink:
                self.status.debug_lines.append(f"{label} retry missing {len(missing)} symbols in {len(retry_chunks)} chunks")
            retry_missing: set[str] = set()
            for index, chunk in enumerate(retry_chunks, start=1):
                if self.status.debug_dxlink:
                    self.status.debug_lines.append(f"{label} retry chunk {index}/{len(retry_chunks)} size {len(chunk)}")
                retry_missing.update(await self._collect_chunk(label, event_type, chunk, timeout))
                await asyncio.sleep(0.05)
            missing = retry_missing
        if self.status.debug_dxlink:
            received = self.status.greek_received_symbols if label == "Greeks" else self.status.quote_received_symbols
            self.status.debug_lines.append(f"{label} received {len(set(symbols) & received)}/{len(set(symbols))}; missing {len(missing)}")

    async def _collect_chunk(self, label: str, event_type: Any, symbols: list[str], timeout: float) -> set[str]:
        missing = set(symbols)
        try:
            await self.streamer.subscribe(event_type, symbols)
        except Exception as exc:
            if label == "Greeks":
                self.status.mark_greeks_unavailable(exc)
            else:
                self.status.mark_quotes_unavailable(exc)
            return missing
        end = asyncio.get_running_loop().time() + timeout
        while missing and asyncio.get_running_loop().time() < end:
            try:
                event = await asyncio.wait_for(self.streamer.get_event(event_type), timeout=0.75)
            except asyncio.TimeoutError:
                continue
            symbol = data_event_symbol(event)
            if not symbol:
                continue
            if label == "Greeks":
                point = GreekPoint(
                    delta=_float_or_none(getattr(event, "delta", None)) or 0.0,
                    theta=_float_or_none(getattr(event, "theta", None)) or 0.0,
                )
                self.cache.store_greeks(symbol, point, "DXLINK")
                self.status.greek_received_symbols.add(symbol)
            else:
                quote = QuotePoint(
                    symbol=symbol,
                    bid=_float_or_none(getattr(event, "bid_price", None)),
                    ask=_float_or_none(getattr(event, "ask_price", None)),
                    last=_float_or_none(getattr(event, "price", None)),
                )
                self.cache.store_quote(symbol, quote, "DXLINK")
                self.status.quote_received_symbols.add(symbol)
            missing.discard(symbol)
        return missing


def _ivr_from_metric(metric: Any) -> float | None:
    for attr in ("tw_implied_volatility_index_rank", "tos_implied_volatility_index_rank", "implied_volatility_index_rank"):
        value = getattr(metric, attr, None)
        parsed = _float_or_none(value)
        if parsed is not None:
            if 0 <= parsed <= 1:
                parsed *= 100
            return round(parsed, 2)
    return None


async def collect_ivrs(session: Any, symbols: list[str]) -> dict[str, float | None]:
    metrics = await collect_market_metrics(session, symbols)
    return {symbol.upper(): _ivr_from_metric(metrics.get(symbol.upper())) if metrics.get(symbol.upper()) else None for symbol in symbols}


async def collect_market_metrics(session: Any, symbols: list[str]) -> dict[str, Any]:
    from tastytrade.metrics import get_market_metrics

    metrics_by_symbol: dict[str, Any] = {symbol.upper(): None for symbol in symbols}
    if not symbols:
        return metrics_by_symbol
    try:
        metrics = await unwrap_sdk(get_market_metrics(session, symbols))
    except Exception:
        return metrics_by_symbol
    for metric in metrics:
        symbol = str(getattr(metric, "symbol", "")).upper()
        if symbol:
            metrics_by_symbol[symbol] = metric
    return metrics_by_symbol


def ivrs_from_metrics(symbols: list[str], metrics: dict[str, Any]) -> dict[str, float | None]:
    ivrs = {symbol.upper(): None for symbol in symbols}
    for symbol in symbols:
        metric = metrics.get(symbol.upper())
        if metric:
            ivrs[symbol.upper()] = _ivr_from_metric(metric)
    return ivrs


def yahoo_symbol(symbol: str) -> str:
    return symbol.upper().replace("/", "-")


def fetch_daily_bars(symbol: str, days: int = 90) -> list[dict[str, float]]:
    params = urllib.parse.urlencode({"range": "6mo", "interval": "1d"})
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(yahoo_symbol(symbol))}?{params}"
    request = urllib.request.Request(url, headers={"User-Agent": "tasty-options-checklist/1.0"})
    with urllib.request.urlopen(request, timeout=5) as response:
        payload = json.loads(response.read().decode("utf-8", errors="replace"))
    result = (payload.get("chart", {}).get("result") or [None])[0]
    if not result:
        return []
    quote = (result.get("indicators", {}).get("quote") or [None])[0] or {}
    bars: list[dict[str, float]] = []
    for open_, high, low, close in zip(
        quote.get("open") or [],
        quote.get("high") or [],
        quote.get("low") or [],
        quote.get("close") or [],
    ):
        if None in {open_, high, low, close}:
            continue
        bars.append({"open": float(open_), "high": float(high), "low": float(low), "close": float(close)})
    return bars[-days:]


def average(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 2) if values else None


def average_true_range(bars: list[dict[str, float]], period: int = 14) -> float | None:
    if len(bars) < 2:
        return None
    ranges: list[float] = []
    for idx in range(1, len(bars)):
        high = bars[idx]["high"]
        low = bars[idx]["low"]
        previous_close = bars[idx - 1]["close"]
        ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    return average(ranges[-period:])


def trend_state(
    current: float | None,
    ma20: float | None,
    ma50: float | None,
    high20: float | None,
    low20: float | None,
    atr: float | None,
) -> TrendState:
    if current is None or ma20 is None or ma50 is None:
        return "UNKNOWN"
    extended = atr is not None and atr > 0 and abs(current - ma20) >= 1.5 * atr
    if current > ma20 > ma50:
        if extended or (high20 is not None and current >= high20 * 0.995):
            return "EXTENDED_UP"
        return "BULLISH"
    if current < ma20 < ma50:
        if extended or (low20 is not None and current <= low20 * 1.005):
            return "EXTENDED_DOWN"
        return "BEARISH"
    return "NEUTRAL"


def metric_earnings_date(metric: Any) -> date | None:
    earnings = getattr(metric, "earnings", None)
    value = getattr(earnings, "expected_report_date", None) if earnings else None
    return value if isinstance(value, date) else None


def catalyst_status(symbol: str, expiration: date, earnings_date: date | None) -> CatalystStatus:
    if symbol.upper() in ETF_SYMBOLS:
        return "NONE"
    if earnings_date is None:
        return "UNKNOWN"
    today = date.today()
    return "EARNINGS_SOON" if today <= earnings_date <= expiration else "NONE"


async def collect_market_context(session: Any, symbol: str, expiration: date, metric: Any | None = None) -> MarketContext:
    symbol = symbol.upper()
    current_price: float | None = None
    warnings: list[str] = []
    try:
        from tastytrade.market_data import get_market_data
        from tastytrade.order import InstrumentType

        market_data = await unwrap_sdk(get_market_data(session, symbol, InstrumentType.EQUITY))
        current_price = _float_or_none(getattr(market_data, "mark", None)) or _float_or_none(getattr(market_data, "last", None))
    except Exception:
        warnings.append("[CONTEXT-PRICE-UNKNOWN]")
    try:
        bars = await asyncio.to_thread(fetch_daily_bars, symbol, 70)
    except Exception:
        bars = []
        warnings.append("[CONTEXT-HISTORY-UNKNOWN]")
    closes = [bar["close"] for bar in bars]
    recent20 = bars[-20:]
    if current_price is None and closes:
        current_price = closes[-1]
    ma20 = average(closes[-20:])
    ma50 = average(closes[-50:])
    high20 = round(max((bar["high"] for bar in recent20), default=0), 2) if recent20 else None
    low20 = round(min((bar["low"] for bar in recent20), default=0), 2) if recent20 else None
    atr = average_true_range(bars)
    earnings_date = metric_earnings_date(metric)
    catalyst = catalyst_status(symbol, expiration, earnings_date)
    if catalyst == "UNKNOWN":
        warnings.append("[Catalyst unknown]")
    return MarketContext(
        symbol=symbol,
        current_price=round(current_price, 2) if current_price is not None else None,
        ma20=ma20,
        ma50=ma50,
        high20=high20,
        low20=low20,
        atr=atr,
        trend_state=trend_state(current_price, ma20, ma50, high20, low20, atr),
        support=low20,
        resistance=high20,
        earnings_date=earnings_date,
        catalyst_status=catalyst,
        warnings=warnings,
    )


def passes_ivr_filter(ivr: float | None, min_ivr: float, include_no_ivr: bool) -> bool:
    if min_ivr <= 0:
        return True
    if ivr is None:
        return include_no_ivr
    return ivr >= min_ivr


def ivr_skip_result(symbol: str, ivr: float | None, min_ivr: float) -> SymbolScanResult:
    if ivr is None:
        return SymbolScanResult(symbol=symbol, status="NO-TRADE", ivr=None, note="[NO-IVR]")
    return SymbolScanResult(symbol=symbol, status="NO-TRADE", ivr=ivr, note=f"[LOW-IVR] IVR {ivr:g} < {min_ivr:g}")


def prefilter_symbols_by_ivr(
    symbols: list[str],
    ivrs: dict[str, float | None],
    min_ivr: float,
    include_no_ivr: bool,
) -> tuple[list[str], list[SymbolScanResult]]:
    passing: list[str] = []
    skipped: list[SymbolScanResult] = []
    for symbol in symbols:
        ivr = ivrs.get(symbol.upper())
        if passes_ivr_filter(ivr, min_ivr, include_no_ivr):
            passing.append(symbol)
        else:
            skipped.append(ivr_skip_result(symbol, ivr, min_ivr))
    return passing, skipped


def nearest(options: list[ChainOption], target: float, greeks: dict[str, float]) -> ChainOption | None:
    with_delta = [o for o in options if o.streamer_symbol in greeks]
    if not with_delta:
        return None
    return min(with_delta, key=lambda o: abs(greeks[o.streamer_symbol] - target))


def find_exact_by_strike(options: list[ChainOption], strike: float) -> ChainOption | None:
    for option in options:
        if abs(option.strike - strike) < 0.0001:
            return option
    return None


def build_leg(role: str, option: ChainOption, quantity: int, greeks: dict[str, float], quotes: dict[str, QuotePoint]) -> OptionLeg:
    return OptionLeg(
        role=role,
        occ_symbol=option.occ_symbol,
        streamer_symbol=option.streamer_symbol,
        option_type=option.option_type,
        strike=option.strike,
        expiration=option.expiration,
        quantity=quantity,
        delta=greeks.get(option.streamer_symbol),
        quote=quotes.get(option.streamer_symbol),
    )


def validate_candidate_structure(candidate: StrategyCandidate, requested_width: float) -> tuple[bool, str]:
    by_role = {leg.role: leg for leg in candidate.legs}

    for leg in candidate.legs:
        parsed_type = parse_occ_option_type(leg.occ_symbol)
        if parsed_type and parsed_type != leg.option_type:
            return False, f"{leg.role} OCC symbol is {parsed_type}, leg says {leg.option_type}"

    def require(role: str, expected_type: str, expected_qty: int) -> OptionLeg | None:
        leg = by_role.get(role)
        if leg is None:
            return None
        if leg.option_type != expected_type:
            return None
        if leg.quantity != expected_qty:
            return None
        return leg

    def width_ok(short: OptionLeg, long: OptionLeg) -> bool:
        return abs(abs(short.strike - long.strike) - requested_width) < 0.0001

    if candidate.strategy == StrategyType.PUT_CREDIT_SPREAD:
        short = require("short_put", "put", -1)
        long = require("long_put", "put", 1)
        if not short or not long:
            return False, "put credit spread requires one short put and one long put"
        if not long.strike < short.strike:
            return False, "long put strike must be below short put strike"
        if not width_ok(short, long):
            return False, "put spread width does not match requested width"

    elif candidate.strategy == StrategyType.CALL_CREDIT_SPREAD:
        short = require("short_call", "call", -1)
        long = require("long_call", "call", 1)
        if not short or not long:
            return False, "call credit spread requires one short call and one long call"
        if not long.strike > short.strike:
            return False, "long call strike must be above short call strike"
        if not width_ok(short, long):
            return False, "call spread width does not match requested width"

    elif candidate.strategy == StrategyType.IRON_CONDOR:
        short_put = require("short_put", "put", -1)
        long_put = require("long_put", "put", 1)
        short_call = require("short_call", "call", -1)
        long_call = require("long_call", "call", 1)
        if not short_put or not long_put or not short_call or not long_call:
            return False, "iron condor requires put spread and call spread legs"
        if not long_put.strike < short_put.strike:
            return False, "long put strike must be below short put strike"
        if not long_call.strike > short_call.strike:
            return False, "long call strike must be above short call strike"
        if not width_ok(short_put, long_put) or not width_ok(short_call, long_call):
            return False, "iron condor wing width does not match requested width"
        if not short_put.strike < short_call.strike:
            return False, "short put strike must be below short call strike"

    return True, "OK"


def build_candidates(
    underlying: str,
    expiration: date,
    dte: int,
    options: list[ChainOption],
    greeks: dict[str, float],
    quotes: dict[str, QuotePoint],
    width: float,
    target_delta: float,
    require_quotes: bool = True,
    allowed_strategies: set[StrategyType] | None = None,
) -> list[StrategyCandidate]:
    allowed = allowed_strategies or ALL_STRATEGIES
    calls = sorted([o for o in options if o.option_type == "call"], key=lambda o: o.strike)
    puts = sorted([o for o in options if o.option_type == "put"], key=lambda o: o.strike)
    short_call = nearest(calls, target_delta, greeks)
    short_put = nearest(puts, -target_delta, greeks)
    candidates: list[StrategyCandidate] = []

    if StrategyType.PUT_CREDIT_SPREAD in allowed and short_put:
        long_put = find_exact_by_strike([p for p in puts if p.strike < short_put.strike], short_put.strike - width)
        if long_put:
            candidate = StrategyCandidate(
                strategy=StrategyType.PUT_CREDIT_SPREAD,
                underlying=underlying,
                expiration=expiration,
                dte=dte,
                legs=[
                    build_leg("short_put", short_put, -1, greeks, quotes),
                    build_leg("long_put", long_put, 1, greeks, quotes),
                ],
            )
            if validate_candidate_structure(candidate, width)[0]:
                candidates.append(candidate)

    if StrategyType.CALL_CREDIT_SPREAD in allowed and short_call:
        long_call = find_exact_by_strike([c for c in calls if c.strike > short_call.strike], short_call.strike + width)
        if long_call:
            candidate = StrategyCandidate(
                strategy=StrategyType.CALL_CREDIT_SPREAD,
                underlying=underlying,
                expiration=expiration,
                dte=dte,
                legs=[
                    build_leg("short_call", short_call, -1, greeks, quotes),
                    build_leg("long_call", long_call, 1, greeks, quotes),
                ],
            )
            if validate_candidate_structure(candidate, width)[0]:
                candidates.append(candidate)

    if StrategyType.IRON_CONDOR in allowed and short_put and short_call:
        long_put = find_exact_by_strike([p for p in puts if p.strike < short_put.strike], short_put.strike - width)
        long_call = find_exact_by_strike([c for c in calls if c.strike > short_call.strike], short_call.strike + width)
        if long_put and long_call and short_put.strike < short_call.strike:
            candidate = StrategyCandidate(
                strategy=StrategyType.IRON_CONDOR,
                underlying=underlying,
                expiration=expiration,
                dte=dte,
                legs=[
                    build_leg("short_put", short_put, -1, greeks, quotes),
                    build_leg("long_put", long_put, 1, greeks, quotes),
                    build_leg("short_call", short_call, -1, greeks, quotes),
                    build_leg("long_call", long_call, 1, greeks, quotes),
                ],
            )
            if validate_candidate_structure(candidate, width)[0]:
                candidates.append(candidate)
    if not require_quotes:
        return candidates
    return [c for c in candidates if all(l.quote and l.quote.mid is not None for l in c.legs)]


def reasonable_greek_options(options: list[ChainOption], max_contracts: int = 160) -> list[ChainOption]:
    if len(options) <= max_contracts:
        return options
    strikes = sorted({option.strike for option in options})
    if not strikes:
        return options[:max_contracts]
    center = strikes[len(strikes) // 2]
    selected_strikes = {
        strike
        for strike in sorted(strikes, key=lambda strike: (abs(strike - center), strike))[: max_contracts // 2]
    }
    selected = [option for option in options if option.strike in selected_strikes]
    return selected[:max_contracts] if len(selected) > max_contracts else selected


def cache_greeks(cache: MarketDataSnapshotCache, symbols: list[str], max_age_seconds: float, include_stale: bool = True) -> dict[str, float]:
    values: dict[str, float] = {}
    for symbol in unique_symbols(symbols):
        point = cache.get_greeks(symbol) if include_stale else cache.get_fresh_greeks(symbol, max_age_seconds)
        if point is not None:
            values[symbol] = point.delta
    return values


def cache_quotes(cache: MarketDataSnapshotCache, symbols: list[str], max_age_seconds: float, include_stale: bool = True) -> dict[str, QuotePoint]:
    values: dict[str, QuotePoint] = {}
    for symbol in unique_symbols(symbols):
        quote = cache.get_quote(symbol) if include_stale else cache.get_fresh_quote(symbol, max_age_seconds)
        if quote is not None:
            values[symbol] = quote
    return values


def valid_bid_ask(quote: QuotePoint | None) -> bool:
    return bool(
        quote
        and quote.bid is not None
        and quote.ask is not None
        and quote.bid >= 0
        and quote.ask >= 0
        and quote.bid <= quote.ask
        and quote.mid is not None
    )


def annotate_candidate_market_data(
    candidate: StrategyCandidate,
    cache: MarketDataSnapshotCache,
    max_quote_age_seconds: float,
    max_greek_age_seconds: float,
) -> StrategyCandidate:
    quote_ages = [cache.quote_age(leg.streamer_symbol) for leg in candidate.legs]
    greek_ages = [cache.greek_age(leg.streamer_symbol) for leg in candidate.legs]
    quote_sources = {cache.quote_source(leg.streamer_symbol) for leg in candidate.legs}
    greek_sources = {cache.greek_source(leg.streamer_symbol) for leg in candidate.legs}
    missing_quote = any(cache.get_quote(leg.streamer_symbol) is None or not valid_bid_ask(leg.quote) for leg in candidate.legs)
    missing_greek = any(cache.get_greeks(leg.streamer_symbol) is None or leg.delta is None for leg in candidate.legs)
    stale_quote = any(age is not None and age > max_quote_age_seconds for age in quote_ages)
    stale_greek = any(age is not None and age > max_greek_age_seconds for age in greek_ages)
    fallback = any(source in {"REST", "CACHED"} for source in quote_sources | greek_sources)
    candidate.quote_source = "/".join(sorted(quote_sources)) if quote_sources else "UNKNOWN"
    candidate.greek_source = "/".join(sorted(greek_sources)) if greek_sources else "UNKNOWN"
    candidate.quote_freshness_seconds = round(max(age for age in quote_ages if age is not None), 2) if any(age is not None for age in quote_ages) else None
    candidate.greek_freshness_seconds = round(max(age for age in greek_ages if age is not None), 2) if any(age is not None for age in greek_ages) else None
    if missing_quote or missing_greek:
        candidate.data_confidence = "MISSING"
    elif stale_quote or stale_greek:
        candidate.data_confidence = "STALE"
    elif fallback:
        candidate.data_confidence = "FALLBACK"
    else:
        candidate.data_confidence = "LIVE"
    return candidate


def mark_candidate_live_dxlink(candidate: StrategyCandidate) -> StrategyCandidate:
    candidate.quote_source = "DXLINK"
    candidate.greek_source = "DXLINK"
    candidate.quote_freshness_seconds = 0.0
    candidate.greek_freshness_seconds = 0.0
    candidate.data_confidence = "LIVE"
    return candidate


def candidate_data_tags(candidate: StrategyCandidate) -> list[str]:
    tags: list[str] = []
    if candidate.data_confidence == "MISSING":
        tags.append("[MISSING-DATA]")
    if candidate.data_confidence == "STALE":
        tags.append("[STALE-DATA]")
    if candidate.data_confidence == "FALLBACK":
        tags.append("[FALLBACK-DATA]")
    if candidate.quote_freshness_seconds is not None and candidate.quote_freshness_seconds > MAX_QUOTE_AGE_SECONDS:
        tags.append("[STALE-QUOTE]")
    if candidate.greek_freshness_seconds is not None and candidate.greek_freshness_seconds > MAX_GREEK_AGE_SECONDS:
        tags.append("[STALE-GREEK]")
    return tags


def short_leg(candidate: StrategyCandidate, option_type: str) -> OptionLeg | None:
    return next((leg for leg in candidate.legs if leg.option_type == option_type and leg.quantity < 0), None)


def market_range_buffer(context: MarketContext) -> float:
    if context.atr is not None and context.atr > 0:
        return context.atr * 0.25
    if context.current_price is not None and context.current_price > 0:
        return context.current_price * 0.01
    return 0.0


def context_is_neutral_range_enough(context: MarketContext | None) -> bool:
    if context is None:
        return False
    if context.trend_state == "NEUTRAL":
        return True
    if context.trend_state in {"EXTENDED_UP", "EXTENDED_DOWN"}:
        return False
    if context.current_price is None or context.support is None or context.resistance is None:
        return False
    range_width = context.resistance - context.support
    if range_width <= 0:
        return False
    distance_from_mid = abs(context.current_price - ((context.support + context.resistance) / 2))
    return distance_from_mid <= range_width * 0.20


def allowed_strategies_for_context(
    context: MarketContext | None,
    requested_strategy: StrategyType | None = None,
    ignore_thesis_filter: bool = False,
) -> set[StrategyType]:
    if requested_strategy is not None or ignore_thesis_filter or context is None:
        return {requested_strategy} if requested_strategy is not None else set(ALL_STRATEGIES)
    if context.trend_state == "BULLISH":
        allowed = {StrategyType.PUT_CREDIT_SPREAD}
        if context_is_neutral_range_enough(context):
            allowed.add(StrategyType.IRON_CONDOR)
        return allowed
    if context.trend_state == "EXTENDED_UP":
        return {StrategyType.PUT_CREDIT_SPREAD}
    if context.trend_state == "BEARISH":
        allowed = {StrategyType.CALL_CREDIT_SPREAD}
        if context_is_neutral_range_enough(context):
            allowed.add(StrategyType.IRON_CONDOR)
        return allowed
    if context.trend_state == "EXTENDED_DOWN":
        return {StrategyType.CALL_CREDIT_SPREAD}
    if context.trend_state == "NEUTRAL":
        return set(ALL_STRATEGIES)
    return set(ALL_STRATEGIES)


def thesis_excluded_strategies(allowed: set[StrategyType]) -> set[StrategyType]:
    return set(ALL_STRATEGIES) - allowed


def strategy_names(strategies: set[StrategyType]) -> str:
    return ", ".join(strategy.value for strategy in sorted(strategies, key=lambda item: item.value)) or "none"


def requested_strategy_conflict_reason(strategy: StrategyType | None, context: MarketContext | None) -> str | None:
    if strategy is None or context is None:
        return None
    default_allowed = allowed_strategies_for_context(context)
    if strategy in default_allowed:
        return None
    return f"Requested strategy conflicts with {context.trend_state.lower()} thesis."


def market_context_tags(candidate: StrategyCandidate, context: MarketContext | None) -> list[str]:
    if context is None:
        return []
    tags: list[str] = []
    buffer = market_range_buffer(context)
    short_put = short_leg(candidate, "put")
    short_call = short_leg(candidate, "call")
    put_outside_range = short_put is not None and (
        (context.support is None or short_put.strike < context.support - buffer)
        and (context.low20 is None or short_put.strike < context.low20 - buffer)
    )
    call_outside_range = short_call is not None and (
        (context.resistance is None or short_call.strike > context.resistance + buffer)
        and (context.high20 is None or short_call.strike > context.high20 + buffer)
    )
    condor_outside_range = put_outside_range and call_outside_range
    if context.catalyst_status == "EARNINGS_SOON":
        tags.append("[EARNINGS-RISK]")
    elif context.catalyst_status == "UNKNOWN":
        tags.append("[CATALYST-UNKNOWN]")
    if context.trend_state in {"BULLISH", "EXTENDED_UP"} and candidate.strategy == StrategyType.CALL_CREDIT_SPREAD:
        tags.append("[THESIS-MISMATCH]")
    if context.trend_state in {"BEARISH", "EXTENDED_DOWN"} and candidate.strategy == StrategyType.PUT_CREDIT_SPREAD:
        tags.append("[THESIS-MISMATCH]")
    if context.trend_state == "EXTENDED_UP" and candidate.strategy == StrategyType.PUT_CREDIT_SPREAD and not put_outside_range:
        tags.append("[TREND-RISK]")
    if context.trend_state == "EXTENDED_DOWN" and candidate.strategy == StrategyType.CALL_CREDIT_SPREAD and not call_outside_range:
        tags.append("[TREND-RISK]")
    if candidate.strategy == StrategyType.IRON_CONDOR and context.trend_state in {"EXTENDED_UP", "EXTENDED_DOWN"} and not condor_outside_range:
        tags.append("[TREND-RISK]")
    if short_put and context.support is not None and short_put.strike >= context.support - buffer:
        tags.append("[RANGE-RISK]")
    if short_call and context.resistance is not None and short_call.strike <= context.resistance + buffer:
        tags.append("[RANGE-RISK]")
    return list(dict.fromkeys(tags))


def market_preference_rank(candidate: StrategyCandidate, context: MarketContext | None) -> int:
    if context is None:
        return 1
    if context.trend_state in {"BULLISH", "EXTENDED_UP"}:
        return 0 if candidate.strategy == StrategyType.PUT_CREDIT_SPREAD else 1 if candidate.strategy == StrategyType.IRON_CONDOR else 2
    if context.trend_state in {"BEARISH", "EXTENDED_DOWN"}:
        return 0 if candidate.strategy == StrategyType.CALL_CREDIT_SPREAD else 1 if candidate.strategy == StrategyType.IRON_CONDOR else 2
    if context.trend_state == "NEUTRAL":
        return 0 if candidate.strategy == StrategyType.IRON_CONDOR else 1
    return 1


def apply_market_context_quality(candidate: StrategyCandidate, quality: EntryQuality, context: MarketContext | None) -> EntryQuality:
    if context is None:
        return quality
    tags = market_context_tags(candidate, context)
    for tag in tags:
        if tag not in quality.liquidity_tags:
            quality.liquidity_tags.append(tag)
    if "[EARNINGS-RISK]" in tags:
        quality.status = "BLOCK"
    elif "[THESIS-MISMATCH]" in tags:
        quality.status = "BLOCK"
    elif "[TREND-RISK]" in tags and quality.status in {"PASS", "PASS-BUT-SKINNY"}:
        quality.status = "PASS-BUT-CONFIRM"
    elif "[RANGE-RISK]" in tags and quality.status == "PASS":
        quality.status = "PASS-BUT-CONFIRM"
    if "[THESIS-MISMATCH]" in tags and "strategy conflicts with market thesis" not in quality.warnings:
        quality.warnings.append("strategy conflicts with market thesis")
    if "[RANGE-RISK]" in tags and "short strike near recent range" not in quality.warnings:
        quality.warnings.append("short strike near recent range")
    return quality


def parse_widths(width_arg: str) -> tuple[bool, list[float]]:
    if width_arg.lower() == "auto":
        return True, AUTO_WIDTHS
    try:
        width = float(width_arg)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--width must be a number or auto") from exc
    if width <= 0:
        raise argparse.ArgumentTypeError("--width must be greater than zero")
    return False, [width]


def parse_strategy(strategy: str | None) -> StrategyType | None:
    if not strategy:
        return None
    try:
        return StrategyType(strategy)
    except ValueError as exc:
        choices = ", ".join(item.value for item in StrategyType)
        raise argparse.ArgumentTypeError(f"--strategy must be one of: {choices}") from exc


def select_auto_width_candidates(
    candidates: list[StrategyCandidate],
    state: PortfolioState,
    settings: Settings,
) -> list[StrategyCandidate]:
    per_trade_risk_limit = state.net_liq * settings.max_trade_risk_pct
    passing_by_strategy: dict[StrategyType, StrategyCandidate] = {}
    for candidate in sorted(candidates, key=lambda c: c.max_width):
        risk_decision = check_risk(candidate, state, settings)
        quality = entry_quality(candidate, risk_decision_without_existing_position(risk_decision))
        if candidate.max_risk <= per_trade_risk_limit and quality.status != "BLOCK":
            current = passing_by_strategy.get(candidate.strategy)
            if current is None or candidate.max_width > current.max_width:
                passing_by_strategy[candidate.strategy] = candidate
    return list(passing_by_strategy.values())


def smallest_available_candidate(candidates: list[StrategyCandidate]) -> StrategyCandidate | None:
    if not candidates:
        return None
    return min(candidates, key=lambda c: (c.max_width, c.max_risk))


def minimum_account_size_for(candidate: StrategyCandidate, settings: Settings) -> float:
    if settings.max_trade_risk_pct <= 0:
        return 0.0
    return candidate.max_risk / settings.max_trade_risk_pct


def print_portfolio_snapshot(state: PortfolioState, settings: Settings) -> None:
    max_portfolio_risk = state.net_liq * settings.max_portfolio_risk_pct
    bp_used = f"${state.buying_power_used:,.0f}" if state.buying_power_used is not None else "n/a"
    status_style = {
        "HEALTHY": "bold green",
        "CAUTION": "bold yellow",
        "BLOCK NEW RISK": "bold red",
    }.get(state.health_status, "bold")
    summary = Table.grid(expand=True)
    summary.add_column()
    summary.add_column(justify="right")
    summary.add_row("Status", Text(state.health_status, style=status_style))
    summary.add_row("Net liq", f"${state.net_liq:,.0f}")
    summary.add_row("Open risk", f"${state.open_risk:,.0f} / ${max_portfolio_risk:,.0f}")
    summary.add_row("Grouped strategies", f"{state.grouped_strategies} / {settings.max_open_positions}")
    summary.add_row("Raw option legs", str(state.raw_option_legs))
    summary.add_row("Delta / theta", f"{state.portfolio_delta:+.0f} / {state.portfolio_theta:+.2f}")
    summary.add_row("BP used", bp_used)
    summary.add_row("Short premium", f"${state.short_premium_exposure:,.0f}")
    summary.add_row("Undefined / review", f"{state.undefined_risk_count} / {state.review_required_count}")
    console.print(Panel(summary, title="Portfolio Health", border_style=status_style, box=box.ROUNDED))

    if state.expiry_buckets:
        buckets = Table(title="Expiry Buckets", box=box.SIMPLE_HEAVY, show_lines=False)
        buckets.add_column("Bucket", style="bold")
        buckets.add_column("Strategies", justify="right")
        buckets.add_column("Risk", justify="right")
        buckets.add_column("Delta", justify="right")
        buckets.add_column("Theta", justify="right")
        buckets.add_column("Short premium", justify="right")
        for bucket in state.expiry_buckets:
            theta_style = "red" if bucket.theta < 0 else "green" if bucket.theta > 0 else "dim"
            buckets.add_row(
                bucket.label,
                str(bucket.grouped_strategies),
                f"${bucket.defined_risk:,.0f}",
                f"{bucket.delta:+.0f}",
                Text(f"{bucket.theta:+.2f}", style=theta_style),
                f"${bucket.short_premium:,.0f}",
            )
        console.print(buckets)
    if state.health_warnings:
        console.print(
            Panel(
                "\n".join(f"- {warning}" for warning in state.health_warnings),
                title="Warnings",
                border_style="yellow",
                box=box.ROUNDED,
            )
        )


def status_style(status: str) -> str:
    return {
        "PASS": "bold green",
        "PASS-BUT-SKINNY": "bold yellow",
        "PASS-BUT-CONFIRM": "bold yellow",
        "PORTFOLIO-BLOCK": "bold magenta",
        "SETUP-BLOCK": "bold red",
        "NO-TRADE": "dim",
        "NO TRADE": "dim",
        "BLOCK": "bold red",
        "TAKE PROFIT": "bold cyan",
        "DEFEND": "bold red",
        "WATCH": "bold yellow",
        "DTE WARNING": "bold yellow",
        "LOSS WARNING": "bold red",
        "EXPIRY RISK": "bold magenta",
        "REVIEW": "bold magenta",
        "HOLD": "dim",
    }.get(status, "bold")


def print_candidate_panels(
    candidates: list[StrategyCandidate],
    state: PortfolioState,
    settings: Settings,
    strict_liquidity: bool = False,
    target_dte: int | None = None,
    expiration_cycle: str = "",
    market_context: MarketContext | None = None,
    explain_all: bool = False,
    verbose_explain: bool = False,
) -> None:
    console.print(Text("Candidates", style="bold"))
    best = best_candidate_for_symbol(candidates, state, settings, strict_liquidity, market_context=market_context)
    best_candidate = best[0] if best else None
    for candidate in sorted(candidates, key=lambda c: (market_preference_rank(c, market_context), not c.strategy == StrategyType.IRON_CONDOR, -c.credit_mid)):
        decision = check_risk(candidate, state, settings)
        quality = scored_entry_quality(candidate, decision, strict_liquidity, market_context=market_context)
        status = watchlist_status(candidate, quality, decision)
        if status == "SETUP-BLOCK" and any(existing_position_reason(reason) for reason in decision.reasons):
            quality.liquidity_tags.append("[EXISTING-POSITION]")
        shorts = ", ".join(f"{l.role} {l.strike:g} {l.option_type[0].upper()}" for l in candidate.legs if l.quantity < 0)
        short_delta = candidate.short_strike_delta if candidate.short_strike_delta is not None else 0.0
        lines = [
            (
                f"expiry {candidate.expiration.isoformat()} "
                f"({candidate.dte} DTE{f', target {target_dte}' if target_dte is not None else ''}"
                f"{f', {expiration_cycle}' if expiration_cycle else ''})"
            ),
            candidate_legs_line(candidate),
            (
                f"credit ${candidate.credit_mid:.2f} | risk ${candidate.max_risk:,.0f} | "
                f"cr/w {candidate.credit_to_width:.1%} | cr/risk {candidate.credit_to_max_risk:.1%} | "
                f"fill {quality.fill_quality} | ba {candidate.bid_ask_spread_quality:.0%} | short delta {short_delta:.2f} | DTE {candidate.dte}"
            ),
            (
                f"data {candidate.data_confidence} | quotes {candidate.quote_source}"
                f"{f' {candidate.quote_freshness_seconds:.0f}s' if candidate.quote_freshness_seconds is not None else ''} | "
                f"greeks {candidate.greek_source}"
                f"{f' {candidate.greek_freshness_seconds:.0f}s' if candidate.greek_freshness_seconds is not None else ''}"
            ),
            f"shorts: {shorts}",
        ]
        if quality.warnings:
            lines.append("WARNING: " + ", ".join(quality.warnings))
        if quality.liquidity_tags:
            lines.append("LIQUIDITY: " + " ".join(quality.liquidity_tags))
        if decision.reasons:
            lines.append("BLOCK: " + ", ".join(decision.reasons))
        lines.append(verdict_line(candidate, quality).strip())
        if market_context and (explain_all or candidate == best_candidate):
            lines.extend(candidate_explanation_lines(candidate, quality, decision, market_context, target_dte, expiration_cycle, verbose_explain))
        console.print(
            Panel(
                "\n".join(lines),
                title=f"{status} | {candidate.strategy.value}",
                border_style=status_style(status).replace("bold ", ""),
                box=box.ROUNDED,
            )
        )


def print_no_trade(auto_width: bool, max_trade_risk: float, smallest_candidate: StrategyCandidate | None, settings: Settings) -> None:
    if auto_width:
        lines = [AUTO_WIDTH_BLOCK_REASON, f"Account risk limit: ${max_trade_risk:,.2f}"]
        if smallest_candidate:
            lines.append(f"Smallest spread risk: ${smallest_candidate.max_risk:,.2f}")
            lines.append(f"Minimum account size required: ${minimum_account_size_for(smallest_candidate, settings):,.2f}")
        else:
            lines.append("Smallest spread risk: unavailable - no complete quoted spreads")
            lines.append("Minimum account size required: unavailable")
        console.print(Panel("\n".join(lines), title="No Trade", border_style="red", box=box.ROUNDED))
    else:
        console.print(Panel("No mechanically valid candidates had complete live quotes.", title="No Candidates", border_style="yellow"))


def result_rank(status: str) -> int:
    return {
        "PASS": 0,
        "PASS-BUT-SKINNY": 1,
        "PASS-BUT-CONFIRM": 2,
        "PORTFOLIO-BLOCK": 3,
        "SETUP-BLOCK": 4,
        "NO-TRADE": 5,
        "NO TRADE": 5,
        "BLOCK": 6,
        "EXPIRY RISK": 0,
        "TAKE PROFIT": 1,
        "DEFEND": 2,
        "WATCH": 3,
        "DTE WARNING": 3,
        "LOSS WARNING": 3,
        "REVIEW": 4,
        "HOLD": 5,
    }.get(status, 6)


def monitor_result_rank(status: str) -> int:
    return {
        "EXPIRY RISK": 0,
        "DEFEND": 1,
        "WATCH": 2,
        "DTE WARNING": 2,
        "LOSS WARNING": 2,
        "TAKE PROFIT": 3,
        "REVIEW": 4,
        "HOLD": 5,
    }.get(status, 6)


def sort_symbol_results(results: list[SymbolScanResult]) -> list[SymbolScanResult]:
    fill_rank = {"EXCELLENT": 0, "GOOD": 1, "CAUTION": 2, "POOR": 3, "UNKNOWN": 4}
    return sorted(
        results,
        key=lambda item: (
            result_rank(item.status),
            -(item.ivr if item.ivr is not None else -1),
            market_preference_rank(item.candidate, item.market_context) if item.candidate else 1,
            fill_rank.get(item.fill_quality, 5),
            -(item.credit_to_width or 0),
            item.max_risk if item.max_risk is not None else float("inf"),
            item.symbol,
        ),
    )


def existing_position_blocked(result: SymbolScanResult) -> bool:
    return result.status == "SETUP-BLOCK" and "[EXISTING-POSITION]" in result.note


def best_existing_position_blocked_setup(results: list[SymbolScanResult]) -> SymbolScanResult | None:
    raw_setups = [result for result in results if result.candidate]
    if not raw_setups:
        return None
    best_raw = min(raw_setups, key=lambda item: (-(item.credit_to_width or 0), item.symbol))
    return best_raw if existing_position_blocked(best_raw) else None


def entry_is_ok(candidate: StrategyCandidate) -> bool:
    return candidate.credit_mid >= candidate.max_width * 0.15


def result_tags(result: SymbolScanResult) -> set[str]:
    tags = set(re.findall(r"\[[A-Z0-9-]+\]", result.note or ""))
    if result.quality:
        tags.update(result.quality.liquidity_tags)
    if result.candidate:
        tags.update(candidate_data_tags(result.candidate))
    return tags


def is_clean_actionable(result: SymbolScanResult) -> bool:
    if result.status != "PASS" or not result.candidate:
        return False
    if not entry_is_ok(result.candidate):
        return False
    if result.candidate.data_confidence != "LIVE":
        return False
    blocked_tags = {"[RANGE-RISK]", "[LOW-CR]", "[WIDE]", "[FALLBACK-DATA]", "[EXISTING-POSITION]", "[THESIS-MISMATCH]"}
    return not (result_tags(result) & blocked_tags)


def best_actionable_setup(results: list[SymbolScanResult], allow_fallback_actionable: bool = False) -> SymbolScanResult | None:
    return next(
        (result for result in sort_symbol_results(results) if is_clean_actionable(result)),
        None,
    )


def best_candidate_setup(results: list[SymbolScanResult]) -> SymbolScanResult | None:
    candidate_statuses = {"PASS", "PASS-BUT-SKINNY", "PASS-BUT-CONFIRM", "PORTFOLIO-BLOCK"}
    return next(
        (result for result in sort_symbol_results(results) if result.status in candidate_statuses and result.candidate and "[THESIS-MISMATCH]" not in result_tags(result)),
        None,
    )


def best_rejected_candidate_setup(results: list[SymbolScanResult]) -> SymbolScanResult | None:
    return next(
        (result for result in sort_symbol_results(results) if result.candidate and "[THESIS-MISMATCH]" in result_tags(result)),
        None,
    )


def best_candidate_reason(result: SymbolScanResult | None) -> str:
    if not result or not result.candidate:
        return "none"
    reasons: list[str] = []
    if not entry_is_ok(result.candidate):
        reasons.append("entry optional")
    tags = result_tags(result)
    if "[RANGE-RISK]" in tags:
        reasons.append("range-risk")
    if "[LOW-CR]" in tags:
        reasons.append("low credit")
    if "[WIDE]" in tags:
        reasons.append("wide market")
    if "[THESIS-MISMATCH]" in tags:
        reasons.append("thesis mismatch")
    if result.candidate.data_confidence != "LIVE":
        reasons.append(result.candidate.data_confidence.lower() + " data")
    if result.status == "PORTFOLIO-BLOCK":
        reasons.append("portfolio risk")
    return " / ".join(reasons) if reasons else "clean"


def best_setup_actionability_line(result: SymbolScanResult | None, actionable: bool) -> str:
    if not result or not result.candidate:
        return "Best setup status: none"
    if actionable:
        return "Actionable because: risk fits, live data, fill clean, thesis compatible"
    return f"Non-actionable because: {best_candidate_reason(result)}"


def scored_entry_quality(
    candidate: StrategyCandidate,
    decision: RiskDecision,
    strict_liquidity: bool = False,
    require_live_data: bool = False,
    allow_fallback_actionable: bool = False,
    market_context: MarketContext | None = None,
) -> EntryQuality:
    quality = liquidity_quality(candidate, entry_quality(candidate, decision), strict_liquidity)
    for tag in candidate_data_tags(candidate):
        if tag not in quality.liquidity_tags:
            quality.liquidity_tags.append(tag)
    if candidate.data_confidence in {"MISSING", "STALE"}:
        quality.status = "BLOCK"
    elif require_live_data and candidate.data_confidence != "LIVE":
        quality.status = "BLOCK"
    elif candidate.data_confidence == "FALLBACK" and not allow_fallback_actionable and quality.status in {"PASS", "PASS-BUT-SKINNY"}:
        quality.status = "PASS-BUT-CONFIRM"
    return apply_market_context_quality(candidate, quality, market_context)


def best_candidate_for_symbol(
    candidates: list[StrategyCandidate],
    state: PortfolioState,
    settings: Settings,
    strict_liquidity: bool = False,
    require_live_data: bool = False,
    allow_fallback_actionable: bool = False,
    market_context: MarketContext | None = None,
) -> tuple[StrategyCandidate, EntryQuality, RiskDecision] | None:
    scored: list[tuple[StrategyCandidate, EntryQuality, RiskDecision]] = []
    for candidate in candidates:
        decision = check_risk(candidate, state, settings)
        scored.append((candidate, scored_entry_quality(candidate, decision, strict_liquidity, require_live_data, allow_fallback_actionable, market_context), decision))
    if not scored:
        return None
    return min(scored, key=lambda item: (result_rank(item[1].status), market_preference_rank(item[0], market_context), -item[0].credit_to_width, item[0].max_risk))


def is_portfolio_block_reason(reason: str) -> bool:
    return (
        reason == "portfolio health blocks new risk"
        or reason.startswith("portfolio risk ")
        or reason.startswith("position count ")
    )


def setup_reasons(decision: RiskDecision) -> list[str]:
    return [reason for reason in decision.reasons if not is_portfolio_block_reason(reason)]


def compact_tags(candidate: StrategyCandidate | None, quality: EntryQuality | None, decision: RiskDecision | None, note: str = "") -> list[str]:
    tags: list[str] = []
    warnings = quality.warnings if quality else []
    reasons = decision.reasons if decision else []
    if quality:
        tags.extend(quality.liquidity_tags)
    if "wide market" in warnings:
        tags.append("[WIDE]")
    if "new trade increases concentrated directional delta" in warnings:
        tags.append("[DELTA]")
    if "no positive natural credit" in reasons:
        tags.append("[NO-NAT]")
    if "no positive live mid credit" in reasons:
        tags.append("[NO-MID]")
    if any(reason.startswith("trade risk ") for reason in reasons):
        tags.append("[ACCT-SIZE]")
    if any(reason.startswith("delta exposure ") for reason in reasons):
        tags.append("[DELTA]")
    if any(existing_position_reason(reason) for reason in reasons):
        tags.append("[EXISTING-POSITION]")
    if candidate and candidate.credit_to_width < 0.15:
        tags.append("[LOW-CR]")
    if "minimum account required" in note:
        tags.append("[ACCT-SIZE]")
    return tags


def watchlist_status(candidate: StrategyCandidate | None, quality: EntryQuality | None, decision: RiskDecision | None) -> str:
    if decision and any(existing_position_reason(reason) for reason in decision.reasons):
        return "SETUP-BLOCK"
    if quality and quality.status in {"PASS", "PASS-BUT-SKINNY", "PASS-BUT-CONFIRM"}:
        return quality.status
    if quality and any(tag in quality.liquidity_tags for tag in {"[ILLIQUID]", "[BAD-FILL]"}):
        return "SETUP-BLOCK"
    if decision and decision.reasons:
        return "PORTFOLIO-BLOCK" if not setup_reasons(decision) else "SETUP-BLOCK"
    if candidate and quality and quality.status == "BLOCK":
        return "SETUP-BLOCK"
    return "NO-TRADE"


def quality_if_portfolio_risk_allowed(result: SymbolScanResult, strict_liquidity: bool = False) -> EntryQuality | None:
    if not result.candidate or not result.decision:
        return None
    remaining_reasons = setup_reasons(result.decision)
    adjusted = RiskDecision(
        allowed=not remaining_reasons,
        reasons=remaining_reasons,
        warnings=result.decision.warnings,
    )
    return liquidity_quality(result.candidate, entry_quality(result.candidate, adjusted), strict_liquidity)


def main_no_trade_reason(results: list[SymbolScanResult]) -> str:
    if best_actionable_setup(results):
        return "trade passed"
    if any(result.candidate for result in results):
        return "no clean actionable setup passed"
    if any("no thesis-compatible setup passed" in result.note for result in results):
        return "no thesis-compatible setup passed"
    if any(result.status == "PASS-BUT-SKINNY" for result in results):
        return "only thin premium passed"
    counts: dict[str, int] = {}
    for result in results:
        if result.status in {"PORTFOLIO-BLOCK", "SETUP-BLOCK", "NO-TRADE"}:
            counts[result.status] = counts.get(result.status, 0) + 1
    if not counts:
        return "none"
    status = max(counts, key=counts.get)
    return {
        "PORTFOLIO-BLOCK": "portfolio risk guardrails",
        "SETUP-BLOCK": "setup quality or trade risk",
        "NO-TRADE": "no mechanically valid quoted setup",
    }.get(status, status.lower())


def portfolio_scan_notes(state: PortfolioState, results: list[SymbolScanResult]) -> list[str]:
    notes = list(state.health_warnings)
    has_portfolio_result_block = any(result.status == "PORTFOLIO-BLOCK" for result in results)
    if has_portfolio_result_block and not any("portfolio risk" in note for note in notes):
        notes.append("adding new risk would exceed portfolio limit")
    return notes


def monitor_summary_counts(rows: list[MonitorRow]) -> dict[str, int]:
    counts = {status: 0 for status in ["TAKE PROFIT", "DEFEND", "WATCH", "HOLD", "EXPIRY RISK", "REVIEW"]}
    for row in rows:
        key = "WATCH" if row.status in {"WATCH", "DTE WARNING", "LOSS WARNING"} else row.status
        if key in counts:
            counts[key] += 1
    return counts


def monitor_next_action(rows: list[MonitorRow], state: PortfolioState) -> str:
    statuses = {row.status for row in rows}
    if "EXPIRY RISK" in statuses:
        return "Manage 0DTE/expiry-risk positions first."
    if "TAKE PROFIT" in statuses:
        return "Consider closing profit targets first."
    if "DEFEND" in statuses:
        return "Review threatened short strikes."
    if state.health_status == "BLOCK NEW RISK":
        return "Do not add new risk. Monitor existing positions."
    return "No urgent action."


def money_or_unknown(value: float | None) -> str:
    return "unknown" if value is None else f"${value:,.0f}"


def pnl_text(row: MonitorRow) -> str:
    if row.pnl is None:
        return "unknown"
    pct = f" ({row.pnl_pct:+.0%})" if row.pnl_pct is not None else ""
    sign = "+" if row.pnl >= 0 else "-"
    return f"{sign}${abs(row.pnl):,.0f}{pct}"


def portfolio_monitor_line(state: PortfolioState, settings: Settings) -> str:
    bp = f" | BP ${state.buying_power_used:,.0f}" if state.buying_power_used is not None else ""
    return (
        f"{state.health_status} | net liq ${state.net_liq:,.0f} | "
        f"risk ${state.open_risk:,.0f}/${state.net_liq * settings.max_portfolio_risk_pct:,.0f} | "
        f"strategies {state.grouped_strategies}/{settings.max_open_positions} | "
        f"delta {state.portfolio_delta:+.0f} | theta {state.portfolio_theta:+.0f}{bp}"
    )


def print_monitor_plain(rows: list[MonitorRow], state: PortfolioState, settings: Settings, include_legs: bool, only_alerts: bool) -> None:
    shown = [row for row in rows if not (only_alerts and row.status == "HOLD")]
    counts = monitor_summary_counts(rows)
    print("Position Monitor")
    print()
    print("Portfolio")
    print(portfolio_monitor_line(state, settings))
    if state.health_warnings:
        print("warning: " + "; ".join(state.health_warnings))
    print()
    print("Monitor Summary")
    print(
        f"TAKE PROFIT {counts['TAKE PROFIT']} | DEFEND {counts['DEFEND']} | WATCH {counts['WATCH']} | "
        f"HOLD {counts['HOLD']} | EXPIRY {counts['EXPIRY RISK']} | REVIEW {counts['REVIEW']}"
    )
    print()
    print("Symbol | Strategy | Exp | DTE | Strikes | Status | P/L | Risk | Threat | Action")
    for row in shown:
        tags = " ".join(row.tags)
        action = f"{row.action} {tags}".strip()
        print(
            f"{row.symbol} | {row.strategy} | {row.expiration.isoformat()} | {row.dte} | {row.strikes} | "
            f"{row.status} | {pnl_text(row)} | {money_or_unknown(row.max_risk)} | {row.threat} | {action}"
        )
    details = [row for row in shown if row.status != "HOLD" or include_legs]
    if details:
        print()
        for row in details:
            for detail in row.details:
                print(f"- {row.symbol} {row.status}: {detail}")
            if include_legs:
                print(f"  {position_legs_line(row.legs)}")
                for leg in row.legs:
                    print(f"  leg: {leg.quantity:+d} {leg.strike:g}{leg.option_type[0].upper()} {leg.symbol}")
    print()
    print("Next")
    print(monitor_next_action(rows, state))


def print_monitor_rich(rows: list[MonitorRow], state: PortfolioState, settings: Settings, include_legs: bool, only_alerts: bool) -> None:
    shown = [row for row in rows if not (only_alerts and row.status == "HOLD")]
    console.print(Panel("Position Monitor", border_style="cyan", box=box.ROUNDED))
    portfolio_lines = [portfolio_monitor_line(state, settings)]
    if state.health_warnings:
        portfolio_lines.append("warning: " + "; ".join(state.health_warnings))
    console.print(
        Panel(
            "\n".join(portfolio_lines),
            title="Portfolio",
            border_style="red" if state.health_status == "BLOCK NEW RISK" else "yellow" if state.health_status == "CAUTION" else "green",
            box=box.ROUNDED,
        )
    )
    counts = monitor_summary_counts(rows)
    summary = (
        f"TAKE PROFIT {counts['TAKE PROFIT']} | DEFEND {counts['DEFEND']} | WATCH {counts['WATCH']} | "
        f"HOLD {counts['HOLD']} | EXPIRY {counts['EXPIRY RISK']} | REVIEW {counts['REVIEW']}"
    )
    console.print(Panel(summary, title="Monitor Summary", border_style="cyan", box=box.ROUNDED))
    table = Table(box=box.SIMPLE_HEAVY)
    table.add_column("Symbol", style="bold")
    table.add_column("Strategy")
    table.add_column("Exp")
    table.add_column("DTE", justify="right")
    table.add_column("Strikes")
    table.add_column("Status")
    table.add_column("P/L", justify="right")
    table.add_column("Risk", justify="right")
    table.add_column("Threat")
    table.add_column("Action")
    for row in shown:
        action = f"{row.action} {' '.join(row.tags)}".strip()
        table.add_row(
            row.symbol,
            row.strategy,
            row.expiration.isoformat(),
            str(row.dte),
            row.strikes,
            Text(row.status, style=status_style(row.status)),
            pnl_text(row),
            money_or_unknown(row.max_risk) if row.max_risk is not None else "n/a",
            row.threat,
            action,
        )
    console.print(table)
    if not shown:
        console.print(Panel("No rows to show after filters.", border_style="yellow", box=box.ROUNDED))
    detail_rows = [row for row in shown if row.status != "HOLD" or include_legs]
    if detail_rows:
        detail_lines: list[str] = []
        for row in detail_rows:
            for detail in row.details:
                detail_lines.append(f"- {row.symbol} {row.status}: {detail}")
            if include_legs:
                detail_lines.append(f"  {position_legs_line(row.legs)}")
                for leg in row.legs:
                    detail_lines.append(f"  leg: {leg.quantity:+d} {leg.strike:g}{leg.option_type[0].upper()} {leg.symbol}")
        console.print(Panel("\n".join(detail_lines), title="Details", border_style="blue", box=box.ROUNDED))
    console.print(Panel(monitor_next_action(rows, state), title="Next", border_style="green", box=box.ROUNDED))


async def evaluate_symbol_scan(
    session: Any,
    symbol: str,
    state: PortfolioState,
    settings: Settings,
    dte_min: int,
    dte_max: int,
    target_dte: int,
    expiration_cycle: ExpirationCycle,
    width_arg: str,
    target_delta: float,
    greeks_timeout: float,
    quote_timeout: float,
    data_status: MarketDataStatus | None = None,
    strict_liquidity: bool = False,
    ivr: float | None = None,
    market_data: DXLinkScanMarketData | None = None,
    max_quote_age_seconds: float = MAX_QUOTE_AGE_SECONDS,
    max_greek_age_seconds: float = MAX_GREEK_AGE_SECONDS,
    require_live_data: bool = False,
    allow_fallback_actionable: bool = False,
    market_metric: Any | None = None,
    requested_strategy: StrategyType | None = None,
    ignore_thesis_filter: bool = False,
) -> SymbolScanResult:
    from tastytrade.instruments import get_option_chain

    symbol = symbol.upper()
    try:
        chain = await unwrap_sdk(get_option_chain(session, symbol))
    except Exception as exc:
        return SymbolScanResult(
            symbol=symbol,
            status="NO-TRADE",
            note=f"chain unavailable: {type(exc).__name__}",
            ivr=ivr,
            target_dte=target_dte,
            expiration_cycle=expiration_cycle,
        )

    today = date.today()
    selected_expiration = select_target_expiration(chain, today, dte_min, dte_max, target_dte, expiration_cycle)
    if not selected_expiration:
        note = f"{cycle_no_exp_tag(expiration_cycle)} no {cycle_expiration_label(expiration_cycle)} in {dte_min}-{dte_max} DTE window"
        note += nearest_expiration_summary(chain, today, expiration_cycle)
        return SymbolScanResult(symbol=symbol, status="NO-TRADE", note=note, ivr=ivr, target_dte=target_dte, expiration_cycle=expiration_cycle)

    expiration = selected_expiration.expiration
    dte = selected_expiration.dte
    market_context = await collect_market_context(session, symbol, expiration, market_metric)
    allowed_strategies = allowed_strategies_for_context(market_context, requested_strategy, ignore_thesis_filter)
    options = normalize_chain(chain, expiration)
    if not options:
        return SymbolScanResult(symbol=symbol, status="NO-TRADE", note="no option contracts", ivr=ivr, target_dte=target_dte, expiration_cycle=selected_expiration.cycle, market_context=market_context)

    auto_width, widths = parse_widths(width_arg)
    if symbol in {open_symbol.upper() for open_symbol in state.open_strategy_symbols}:
        return SymbolScanResult(
            symbol=symbol,
            status="SETUP-BLOCK",
            strategy="existing-position",
            note="[EXISTING-POSITION]",
            ivr=ivr,
            target_dte=target_dte,
            expiration_cycle=selected_expiration.cycle,
            market_context=market_context,
        )

    cache: MarketDataSnapshotCache | None = market_data.cache if market_data else None
    if market_data:
        greek_options = reasonable_greek_options(options)
        greek_symbols = [option.streamer_symbol for option in greek_options]
        await market_data.collect_greeks(greek_symbols)
        greeks = cache_greeks(market_data.cache, [option.streamer_symbol for option in options], max_greek_age_seconds)
        quotes: dict[str, QuotePoint] = {}
    else:
        greeks, quotes = await collect_scan_market_data(
            session,
            symbol,
            expiration,
            dte,
            options,
            widths,
            target_delta,
            greeks_timeout,
            quote_timeout,
            data_status,
            allowed_strategies,
        )
    if not greeks:
        return SymbolScanResult(symbol=symbol, status="NO-TRADE", note="[NO-DATA] no greeks", ivr=ivr, target_dte=target_dte, expiration_cycle=selected_expiration.cycle, market_context=market_context)

    if market_data:
        preview: list[StrategyCandidate] = []
        for width in widths:
            preview.extend(
                build_candidates(
                    symbol,
                    expiration,
                    dte,
                    options,
                    greeks,
                    {},
                    width,
                    target_delta,
                    require_quotes=False,
                    allowed_strategies=allowed_strategies,
                )
            )
        quote_symbols = sorted({leg.streamer_symbol for candidate in preview for leg in candidate.legs})
        missing_candidate_greeks = [
            streamer_symbol
            for streamer_symbol in quote_symbols
            if market_data.cache.get_greeks(streamer_symbol) is None
        ]
        if missing_candidate_greeks:
            await market_data.collect_greeks(missing_candidate_greeks)
            greeks = cache_greeks(market_data.cache, [option.streamer_symbol for option in options], max_greek_age_seconds)
        await market_data.collect_quotes(quote_symbols)
        quotes = cache_quotes(market_data.cache, quote_symbols, max_quote_age_seconds)

    all_candidates: list[StrategyCandidate] = []
    for width in widths:
        all_candidates.extend(
            build_candidates(
                symbol,
                expiration,
                dte,
                options,
                greeks,
                quotes,
                width,
                target_delta,
                allowed_strategies=allowed_strategies,
            )
        )
    if cache:
        all_candidates = [
            annotate_candidate_market_data(candidate, cache, max_quote_age_seconds, max_greek_age_seconds)
            for candidate in all_candidates
        ]
    else:
        all_candidates = [mark_candidate_live_dxlink(candidate) for candidate in all_candidates]

    selected = select_auto_width_candidates(all_candidates, state, settings) if auto_width else all_candidates
    best = best_candidate_for_symbol(selected, state, settings, strict_liquidity, require_live_data, allow_fallback_actionable, market_context)
    if best:
        candidate, quality, decision = best
        status = watchlist_status(candidate, quality, decision)
        notes = compact_tags(candidate, quality, decision)
        conflict_reason = requested_strategy_conflict_reason(requested_strategy, market_context)
        if conflict_reason:
            notes.append(conflict_reason)
        return SymbolScanResult(
            symbol=symbol,
            status=status,
            strategy=candidate.strategy.value,
            ivr=ivr,
            credit_to_width=candidate.credit_to_width,
            max_risk=candidate.max_risk,
            fill_quality=quality.fill_quality,
            note=" ".join(notes),
            candidate=candidate,
            quality=quality,
            decision=decision,
            target_dte=target_dte,
            expiration_cycle=selected_expiration.cycle,
            market_context=market_context,
        )

    smallest = smallest_available_candidate(all_candidates)
    if smallest:
        return SymbolScanResult(
            symbol=symbol,
            status="NO-TRADE",
            note=f"[ACCT-SIZE] min acct ${minimum_account_size_for(smallest, settings):,.0f}",
            ivr=ivr,
            max_risk=smallest.max_risk,
            target_dte=target_dte,
            expiration_cycle=selected_expiration.cycle,
            market_context=market_context,
        )
    no_market_data = data_status and (
        not data_status.dxlink_quotes_available or not data_status.dxlink_greeks_available
    )
    if not all_candidates and allowed_strategies:
        excluded = thesis_excluded_strategies(allowed_strategies)
        note = (
            f"no thesis-compatible setup passed; allowed strategies: {strategy_names(allowed_strategies)}"
            f"; excluded: {strategy_names(excluded)}"
        )
    else:
        note = "[NO-DATA] no usable market data" if no_market_data else "smallest spread exceeds risk"
    return SymbolScanResult(symbol=symbol, status="NO-TRADE", note=note, ivr=ivr, target_dte=target_dte, expiration_cycle=selected_expiration.cycle, market_context=market_context)


async def list_watchlists_command() -> None:
    settings = Settings.from_env()
    session = make_session(settings)
    rows = await fetch_watchlists(session=session)
    table = Table(title="Available Watchlists", box=box.SIMPLE_HEAVY)
    table.add_column("Type")
    table.add_column("Name")
    table.add_column("Entries", justify="right")
    for kind, name, count in rows:
        table.add_row(kind, name, str(count) if count is not None else "")
    console.print(table)


def print_data_quality(data_status: MarketDataStatus) -> None:
    lines = []
    for warning in dict.fromkeys(data_status.warnings):
        lines.append(warning)
    if lines:
        lines.append("")
    if data_status.quote_requested_symbols or data_status.greek_requested_symbols:
        lines.extend([
            f"DXLink quotes: {data_status.fresh_quote_count}/{len(data_status.quote_requested_symbols)} fresh",
            f"DXLink Greeks: {data_status.fresh_greek_count}/{len(data_status.greek_requested_symbols)} fresh",
            f"Stale: {data_status.stale_count}",
            f"Fallback: {data_status.fallback_count if data_status.fallback_count else data_status.fallback}",
            f"Missing: {data_status.missing_count}",
        ])
    else:
        lines.extend([
            f"DXLink quotes: {'available' if data_status.dxlink_quotes_available else 'unavailable'}",
            f"DXLink greeks: {'available' if data_status.dxlink_greeks_available else 'unavailable'}",
            f"Fallback: {data_status.fallback}",
        ])
    if (data_status.debug or data_status.debug_dxlink) and data_status.debug_lines:
        lines.append("")
        lines.extend(data_status.debug_lines)
    border = "yellow" if not (data_status.dxlink_quotes_available and data_status.dxlink_greeks_available) else "green"
    console.print(Panel("\n".join(lines), title="Data quality", border_style=border, box=box.ROUNDED))


def candidate_side_lines(candidate: StrategyCandidate) -> list[str]:
    lines: list[str] = []
    puts = sorted([leg for leg in candidate.legs if leg.option_type == "put"], key=lambda leg: leg.strike, reverse=True)
    calls = sorted([leg for leg in candidate.legs if leg.option_type == "call"], key=lambda leg: leg.strike)
    if puts:
        short_put = next((leg for leg in puts if leg.quantity < 0), None)
        long_put = next((leg for leg in puts if leg.quantity > 0), None)
        if short_put and long_put:
            lines.append(f"put side: short {short_put.strike:g}P / long {long_put.strike:g}P")
    if calls:
        short_call = next((leg for leg in calls if leg.quantity < 0), None)
        long_call = next((leg for leg in calls if leg.quantity > 0), None)
        if short_call and long_call:
            lines.append(f"call side: short {short_call.strike:g}C / long {long_call.strike:g}C")
    return lines


def leg_action_text(leg: OptionLeg | PositionLeg) -> str:
    return "sell" if leg.quantity < 0 else "buy"


def formatted_leg(leg: OptionLeg | PositionLeg) -> str:
    return f"{leg_action_text(leg)} {leg.strike:g}{leg.option_type[0].upper()}"


def ordered_option_legs(legs: list[OptionLeg]) -> list[OptionLeg]:
    role_order = {"short_put": 0, "long_put": 1, "short_call": 2, "long_call": 3}
    return sorted(legs, key=lambda leg: (role_order.get(leg.role, 99), leg.option_type, leg.strike, leg.quantity))


def candidate_legs_line(candidate: StrategyCandidate) -> str:
    return "legs: " + " / ".join(formatted_leg(leg) for leg in ordered_option_legs(candidate.legs))


def ordered_position_legs(legs: list[PositionLeg]) -> list[PositionLeg]:
    return sorted(
        legs,
        key=lambda leg: (
            0 if leg.option_type == "put" and leg.quantity < 0 else
            1 if leg.option_type == "put" else
            2 if leg.option_type == "call" and leg.quantity < 0 else
            3,
            leg.strike,
        ),
    )


def position_legs_line(legs: list[PositionLeg]) -> str:
    return "legs: " + " / ".join(formatted_leg(leg) for leg in ordered_position_legs(legs))


def candidate_breakevens(candidate: StrategyCandidate) -> str:
    short_puts = [leg.strike for leg in candidate.legs if leg.option_type == "put" and leg.quantity < 0]
    short_calls = [leg.strike for leg in candidate.legs if leg.option_type == "call" and leg.quantity < 0]
    values: list[str] = []
    if short_puts:
        values.append(f"put {max(short_puts) - candidate.credit_mid:.2f}")
    if short_calls:
        values.append(f"call {min(short_calls) + candidate.credit_mid:.2f}")
    return ", ".join(values) if values else "n/a"


def candidate_management_guidance(candidate: StrategyCandidate) -> str:
    if candidate.dte <= 7:
        return "Manage actively; expiration risk is near."
    target_debit = candidate.credit_mid * 0.50
    return f"Watch 50% profit target near ${target_debit:.2f} debit; defend if underlying approaches short strike."


def candidate_entry_guidance(candidate: StrategyCandidate, quality: EntryQuality | None) -> str:
    preferred_credit = candidate.max_width * 0.15
    minimum_credit = candidate.max_width * 0.10
    if candidate.credit_mid >= preferred_credit:
        return f"OK - credit ${candidate.credit_mid:.2f} meets preferred ${preferred_credit:.2f}"
    if candidate.credit_mid >= minimum_credit:
        return f"WAIT/OPTIONAL - credit ${candidate.credit_mid:.2f} below preferred ${preferred_credit:.2f}"
    return f"NO ENTRY - credit ${candidate.credit_mid:.2f} below minimum ${minimum_credit:.2f}"


def moneyish(value: float | None) -> str:
    return "UNKNOWN" if value is None else f"{value:g}"


def strategy_reason(candidate: StrategyCandidate, context: MarketContext) -> str:
    if candidate.strategy == StrategyType.IRON_CONDOR:
        return "Iron condor selected because both put and call sides passed target delta, risk, liquidity, and credit rules."
    if candidate.strategy == StrategyType.PUT_CREDIT_SPREAD:
        trend = " with bullish trend context" if context.trend_state in {"BULLISH", "EXTENDED_UP"} else ""
        return f"Put credit spread selected because the put side passed target delta, risk, liquidity, and credit rules{trend}."
    trend = " with bearish trend context" if context.trend_state in {"BEARISH", "EXTENDED_DOWN"} else ""
    return f"Call credit spread selected because the call side passed target delta, risk, liquidity, and credit rules{trend}."


def strike_reason(candidate: StrategyCandidate) -> str:
    short_strikes = ", ".join(f"{leg.strike:g}{leg.option_type[0].upper()}" for leg in candidate.legs if leg.quantity < 0)
    long_strikes = ", ".join(f"{leg.strike:g}{leg.option_type[0].upper()}" for leg in candidate.legs if leg.quantity > 0)
    return (
        f"Short strikes {short_strikes} selected nearest target delta. "
        f"Long strikes {long_strikes} selected by configured width to define risk and fit account constraints."
    )


def market_decision_reason(candidate: StrategyCandidate, context: MarketContext, quality: EntryQuality) -> str:
    tags = set(quality.liquidity_tags)
    if "[EARNINGS-RISK]" in tags:
        return "Setup blocked because earnings appear inside the trade window."
    if "[THESIS-MISMATCH]" in tags:
        if candidate.strategy == StrategyType.CALL_CREDIT_SPREAD and context.trend_state in {"BULLISH", "EXTENDED_UP"}:
            return f"{candidate.underlying} call-credit-spread blocked because trend is {context.trend_state} and call credit spreads are bearish."
        if candidate.strategy == StrategyType.PUT_CREDIT_SPREAD and context.trend_state in {"BEARISH", "EXTENDED_DOWN"}:
            return f"{candidate.underlying} put-credit-spread blocked because trend is {context.trend_state} and put credit spreads are bullish."
        return "Setup blocked because strategy conflicts with market thesis."
    if "[TREND-RISK]" in tags:
        return "Setup needs confirmation because an extended trend increases two-sided short-premium risk."
    if "[RANGE-RISK]" in tags:
        return "Setup carries range risk because at least one short strike is inside or near the recent 20-day range."
    if candidate.strategy == StrategyType.IRON_CONDOR and context.trend_state == "NEUTRAL":
        return "Iron condor allowed because trend is neutral and both sides satisfy existing scanner filters."
    if candidate.strategy == StrategyType.PUT_CREDIT_SPREAD and context.trend_state in {"BULLISH", "EXTENDED_UP"}:
        return "Put spread preferred because trend context is bullish."
    if candidate.strategy == StrategyType.CALL_CREDIT_SPREAD and context.trend_state in {"BEARISH", "EXTENDED_DOWN"}:
        return "Call spread preferred because trend context is bearish."
    return "Market context did not block the setup."


def preferred_structure(context: MarketContext) -> str:
    if context.trend_state in {"BULLISH", "EXTENDED_UP"}:
        return StrategyType.PUT_CREDIT_SPREAD.value
    if context.trend_state in {"BEARISH", "EXTENDED_DOWN"}:
        return StrategyType.CALL_CREDIT_SPREAD.value
    if context.trend_state == "NEUTRAL":
        return StrategyType.IRON_CONDOR.value
    return "UNKNOWN"


def compact_market_warning(candidate: StrategyCandidate, quality: EntryQuality) -> str:
    tags = set(quality.liquidity_tags)
    if "[EARNINGS-RISK]" in tags:
        return "earnings inside trade window"
    if "[THESIS-MISMATCH]" in tags:
        return "strategy conflicts with market thesis"
    if "[RANGE-RISK]" in tags:
        if candidate.strategy == StrategyType.PUT_CREDIT_SPREAD:
            return "short put is inside or near recent range"
        if candidate.strategy == StrategyType.CALL_CREDIT_SPREAD:
            return "short call is inside or near recent range"
        return "short strike is inside or near recent range"
    if "[TREND-RISK]" in tags:
        return "extended trend raises two-sided premium risk"
    if "[CATALYST-UNKNOWN]" in tags:
        return "catalyst unknown"
    return "none"


def candidate_explanation_lines(
    candidate: StrategyCandidate,
    quality: EntryQuality,
    decision: RiskDecision,
    context: MarketContext,
    target_dte: int | None,
    expiration_cycle: str,
    verbose: bool = False,
) -> list[str]:
    expiry_reason = (
        f"{expiration_cycle.capitalize()} expiry closest to target {target_dte} DTE."
        if target_dte is not None and expiration_cycle
        else "Expiry selected by configured DTE window."
    )
    passed = ["target delta", "risk", "liquidity", "credit/width", "data freshness"]
    if decision.reasons:
        passed = [item for item in passed if item != "risk"]
    warnings = context.warnings + [tag for tag in quality.liquidity_tags if tag in {"[TREND-RISK]", "[RANGE-RISK]", "[EARNINGS-RISK]", "[CATALYST-UNKNOWN]"}]
    allowed = allowed_strategies_for_context(context)
    excluded = thesis_excluded_strategies(allowed)
    compact = [
        "",
        "Market thesis:",
        f"Trend: {context.trend_state}",
        f"Allowed strategies: {strategy_names(allowed)}",
        f"Excluded: {strategy_names(excluded)}",
        f"Preferred structure: {preferred_structure(context)}",
        f"Warning: {compact_market_warning(candidate, quality)}",
        "",
        "Why:",
        f"- expiry selected: {expiry_reason[0].lower() + expiry_reason[1:]}",
        "- short strike selected: nearest target delta",
        "- long strike selected: auto width to fit account risk",
    ]
    if "[THESIS-MISMATCH]" in quality.liquidity_tags:
        compact.append(f"Rejected: {candidate.strategy.value} conflicts with {context.trend_state.lower()} thesis")
    if not verbose:
        return compact
    return compact + [
        "",
        "Details:",
        f"Decision: {market_decision_reason(candidate, context, quality)}",
        f"Strategy reason: {strategy_reason(candidate, context)}",
        f"Strike reason: {strike_reason(candidate)}",
        f"Expiry reason: {expiry_reason}",
        f"Range: {moneyish(context.low20)}-{moneyish(context.high20)}",
        f"Support: {moneyish(context.support)}",
        f"Resistance: {moneyish(context.resistance)}",
        f"Catalyst: {context.catalyst_status}{f' {context.earnings_date.isoformat()}' if context.earnings_date else ''}",
        "",
        "Filters passed:",
        ", ".join(passed),
        "",
        "Not applied:",
        "news ingestion, macro catalysts, full swing structure, analyst/event calendar beyond earnings placeholder",
        "",
        "Warnings:",
        " ".join(dict.fromkeys(warnings)) if warnings else "none",
    ]


def watchlist_detail_panel(result: SymbolScanResult, title: str, verbose_explain: bool = False) -> Panel:
    candidate = result.candidate
    if not candidate:
        return Panel(f"{result.symbol}: no candidate details available.", title=title, border_style="yellow", box=box.ROUNDED)
    short_legs = ", ".join(
        f"{leg.strike:g}{leg.option_type[0].upper()}" for leg in candidate.legs if leg.quantity < 0
    )
    long_legs = ", ".join(
        f"{leg.strike:g}{leg.option_type[0].upper()}" for leg in candidate.legs if leg.quantity > 0
    )
    expiry_line = f"expiry {candidate.expiration.isoformat()} ({candidate.dte} DTE"
    if result.target_dte is not None:
        expiry_line += f", target {result.target_dte}"
    if result.expiration_cycle:
        expiry_line += f", {result.expiration_cycle}"
    expiry_line += ")"
    lines = [
        f"{candidate.underlying} {candidate.strategy.value} {expiry_line}",
        f"{result.status}{f' {result.note}' if result.note else ''}",
        candidate_legs_line(candidate),
        f"short: {short_legs}",
        f"long: {long_legs}",
        *candidate_side_lines(candidate),
        (
            f"credit ${candidate.credit_mid:.2f} | max risk ${candidate.max_risk:,.0f} | "
            f"credit/width {candidate.credit_to_width:.0%} | fill {result.fill_quality or (result.quality.fill_quality if result.quality else 'UNKNOWN')}"
        ),
        (
            f"data: {candidate.data_confidence} | quotes {candidate.quote_source}"
            f"{f' {candidate.quote_freshness_seconds:.0f}s' if candidate.quote_freshness_seconds is not None else ''} | "
            f"greeks {candidate.greek_source}"
            f"{f' {candidate.greek_freshness_seconds:.0f}s' if candidate.greek_freshness_seconds is not None else ''}"
        ),
        f"breakevens: {candidate_breakevens(candidate)}",
        f"entry: {candidate_entry_guidance(candidate, result.quality)}",
        f"management: {candidate_management_guidance(candidate)}",
    ]
    if result.market_context and result.quality and result.decision:
        lines.extend(
            candidate_explanation_lines(
                candidate,
                result.quality,
                result.decision,
                result.market_context,
                result.target_dte,
                result.expiration_cycle,
                verbose_explain,
            )
        )
    return Panel("\n".join(lines), title=title, border_style=status_style(result.status).replace("bold ", ""), box=box.ROUNDED)


def print_watchlist_expansions(
    results: list[SymbolScanResult],
    expand_all: bool,
    allow_fallback_actionable: bool = False,
    verbose_explain: bool = False,
) -> None:
    sorted_results = sort_symbol_results(results)
    candidate_statuses = {"PASS", "PASS-BUT-SKINNY", "PASS-BUT-CONFIRM"}
    candidates = [result for result in sorted_results if result.status in candidate_statuses and result.candidate]
    if expand_all:
        for result in candidates:
            console.print(watchlist_detail_panel(result, f"Setup Details: {result.symbol}", verbose_explain))
        if not candidates:
            fallback = next((result for result in sorted_results if result.status == "PORTFOLIO-BLOCK" and result.candidate), None)
            if fallback:
                console.print(watchlist_detail_panel(fallback, f"Setup Details: {fallback.symbol}", verbose_explain))
        return
    selected = best_actionable_setup(results, allow_fallback_actionable) or best_candidate_setup(results) or best_rejected_candidate_setup(results)
    if selected:
        title = (
            "Best Actionable Setup"
            if is_clean_actionable(selected)
            else "Best Rejected Candidate"
            if "[THESIS-MISMATCH]" in result_tags(selected)
            else "Best Candidate"
        )
        console.print(watchlist_detail_panel(selected, title, verbose_explain))


def print_watchlist_results(
    title: str,
    state: PortfolioState,
    settings: Settings,
    results: list[SymbolScanResult],
    hide_blocked: bool,
    data_status: MarketDataStatus | None = None,
    expand_all: bool = False,
    strict_liquidity: bool = False,
    allow_fallback_actionable: bool = False,
    verbose_explain: bool = False,
    total_symbols_scanned: int | None = None,
    scan_timestamp: datetime | None = None,
) -> None:
    console.print(Panel(title, title="Watchlist Scan", border_style="cyan", box=box.ROUNDED))
    counts = {status: 0 for status in ["PASS", "PASS-BUT-SKINNY", "PASS-BUT-CONFIRM", "PORTFOLIO-BLOCK", "SETUP-BLOCK", "NO-TRADE"]}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    summary = (
        f"PASS {counts['PASS']} | SKINNY {counts['PASS-BUT-SKINNY']} | "
        f"CONFIRM {counts['PASS-BUT-CONFIRM']} | "
        f"PORT-BLOCK {counts['PORTFOLIO-BLOCK']} | SETUP-BLOCK {counts['SETUP-BLOCK']} | "
        f"NO-TRADE {counts['NO-TRADE']}"
    )
    console.print(Panel(summary, title="Scan Summary", border_style="cyan", box=box.ROUNDED))
    portfolio_lines = [
        f"{state.health_status} | risk ${state.open_risk:,.0f}/${state.net_liq * settings.max_portfolio_risk_pct:,.0f} | "
        f"strategies {state.grouped_strategies}/{settings.max_open_positions}"
    ]
    portfolio_notes = portfolio_scan_notes(state, results)
    if portfolio_notes:
        portfolio_lines.append("block/warn: " + "; ".join(portfolio_notes))
    console.print(
        Panel(
            "\n".join(portfolio_lines),
            title="Portfolio",
            border_style="red" if state.health_status == "BLOCK NEW RISK" else "yellow" if state.health_status == "CAUTION" else "green",
            box=box.ROUNDED,
        )
    )
    filtered = [
        result
        for result in sort_symbol_results(results)
        if not (hide_blocked and result.status in {"PORTFOLIO-BLOCK", "SETUP-BLOCK", "BLOCK"})
    ]
    table = Table(title="Results", box=box.SIMPLE_HEAVY)
    table.add_column("Symbol", style="bold")
    table.add_column("Status")
    table.add_column("Strategy")
    table.add_column("IVR", justify="right")
    table.add_column("Fill")
    table.add_column("Cr/W", justify="right")
    table.add_column("Risk", justify="right")
    table.add_column("Note")
    for result in filtered:
        table.add_row(
            result.symbol,
            Text(result.status, style=status_style(result.status)),
            result.strategy,
            f"{result.ivr:g}" if result.ivr is not None else "",
            result.fill_quality,
            f"{result.credit_to_width:.0%}" if result.credit_to_width else "",
            f"${result.max_risk:,.0f}" if result.max_risk is not None else "",
            result.note,
        )
    console.print(table)
    if not filtered:
        console.print(Panel("No rows to show after filters.", border_style="yellow", box=box.ROUNDED))
    print_watchlist_expansions(results, expand_all, allow_fallback_actionable, verbose_explain)
    sorted_results = sort_symbol_results(results)
    actionable = best_actionable_setup(results, allow_fallback_actionable)
    best_candidate = best_candidate_setup(results)
    best_rejected = best_rejected_candidate_setup(results) if not actionable and not best_candidate else None
    existing_position_block = best_existing_position_blocked_setup(results)
    portfolio_allowed = best_candidate if best_candidate and best_candidate.status == "PORTFOLIO-BLOCK" else None
    best_setup_for_status = actionable or best_candidate or best_rejected
    skipped_liquidity = sum(
        1
        for result in results
        if result.status == "SETUP-BLOCK"
        and any(tag in result.note for tag in ["[ILLIQUID]", "[BAD-FILL]"])
    )
    skipped_ivr = sum(1 for result in results if result.status == "NO-TRADE" and any(tag in result.note for tag in ["[LOW-IVR]", "[NO-IVR]"]))
    skipped_thesis = sum(1 for result in results if "no thesis-compatible setup passed" in result.note)
    scan_time = scan_timestamp or datetime.now().astimezone()
    footer_lines = [
        f"Watchlist: {title}",
        f"Total symbols scanned: {total_symbols_scanned if total_symbols_scanned is not None else len(results)}",
        f"Timestamp: {scan_time.isoformat(timespec='seconds')}",
        (
            f"Best setup blocked by existing position: {existing_position_block.symbol} {existing_position_block.strategy}"
            if existing_position_block
            else ""
        ),
        (
            f"Best actionable setup: {actionable.symbol} {actionable.strategy}"
            if actionable
            else "No clean actionable setup passed."
        ),
        (
            f"Best setup if portfolio risk allowed: {portfolio_allowed.symbol} {portfolio_allowed.strategy}"
            if portfolio_allowed
            else f"Best non-actionable candidate: {best_candidate.symbol} {best_candidate.strategy}"
            if best_candidate and not actionable
            else f"Best rejected candidate: {best_rejected.symbol} {best_rejected.strategy}"
            if best_rejected
            else "Best non-actionable candidate: none"
            if not best_candidate and not actionable
            else ""
        ),
        f"Reason: {best_candidate_reason(best_candidate)}" if best_candidate and not actionable else "",
        f"Reason: {best_candidate_reason(best_rejected)}" if best_rejected else "",
        f"Best setup status: {'actionable' if actionable else 'non-actionable' if best_setup_for_status else 'none'}",
        best_setup_actionability_line(best_setup_for_status, bool(actionable)),
        f"Main reason no trade passed: {main_no_trade_reason(results)}" if not best_candidate else "",
        f"Skipped due to IVR: {skipped_ivr}",
        f"Skipped due to thesis: {skipped_thesis}",
        f"Skipped due to liquidity: {skipped_liquidity}",
    ]
    footer_lines = [line for line in footer_lines if line]
    console.print(Panel("\n".join(footer_lines), title="Next", border_style="green" if actionable else "yellow", box=box.ROUNDED))
    if data_status:
        print_data_quality(data_status)


def machine_output(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "json", False) or getattr(args, "telegram", False))


def response_json(command: str, summary: str, action: str, warnings: list[str] | None = None, data: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"ok": True, "command": command, "summary": summary, "action": action, "warnings": warnings or [], "data": data or {}}


def error_json(error: str, safe_message: str) -> dict[str, Any]:
    return {"ok": False, "error": error, "safe_message": safe_message}


def emit_response(args: argparse.Namespace, payload: dict[str, Any], telegram_text: str) -> None:
    if getattr(args, "json", False):
        print(json.dumps(payload, default=str, separators=(",", ":")))
    elif getattr(args, "telegram", False):
        print(telegram_text)


def candidate_payload(candidate: StrategyCandidate | None, quality: EntryQuality | None = None, status: str = "") -> dict[str, Any]:
    if not candidate:
        return {}
    return {
        "symbol": candidate.underlying,
        "status": status,
        "strategy": candidate.strategy.value,
        "expiration": candidate.expiration.isoformat(),
        "dte": candidate.dte,
        "legs": [formatted_leg(leg) for leg in ordered_option_legs(candidate.legs)],
        "credit": candidate.credit_mid,
        "risk": candidate.max_risk,
        "entry": candidate_entry_guidance(candidate, quality),
        "data_confidence": candidate.data_confidence,
        "tags": quality.liquidity_tags if quality else [],
    }


def telegram_candidate_text(result: SymbolScanResult) -> str:
    candidate = result.candidate
    if not candidate:
        return f"{result.symbol}: {result.status}\nAction: no trade\nReason: {result.note or 'no candidate'}\nRisk: n/a\nData: UNKNOWN"
    reason = best_candidate_reason(result)
    clean = is_clean_actionable(result)
    action = "Review candidate" if not clean else "Actionable candidate"
    return "\n".join(
        [
            f"{result.symbol}: {result.status} {candidate.strategy.value}",
            f"Action: {action}",
            f"Reason: {reason}",
            f"Risk: ${candidate.max_risk:,.0f}",
            f"Entry: {candidate_entry_guidance(candidate, result.quality)}",
            f"Data: {candidate.data_confidence}",
            candidate_legs_line(candidate),
        ]
    )


def scan_machine_response(command: str, results: list[SymbolScanResult]) -> tuple[dict[str, Any], str]:
    actionable = best_actionable_setup(results)
    best = actionable or best_candidate_setup(results) or best_rejected_candidate_setup(results) or next((result for result in results if result.candidate), None)
    if not best:
        summary = "No candidate found."
        payload = response_json(command, summary, "No trade", ["no candidate"], {"results": [result.model_dump(mode="json") for result in results[:3]]})
        return payload, f"NO TRADE\nAction: no trade\nReason: no candidate\nRisk: n/a\nData: UNKNOWN"
    clean = is_clean_actionable(best)
    rejected = "[THESIS-MISMATCH]" in result_tags(best)
    summary = (
        f"Best actionable setup: {best.symbol} {best.strategy}"
        if clean
        else f"Best rejected candidate: {best.symbol} {best.strategy}"
        if rejected
        else f"Best non-actionable candidate: {best.symbol} {best.strategy}"
    )
    action = "Actionable candidate" if clean else "Review only"
    warnings = list(result_tags(best))
    payload = response_json(
        command,
        summary,
        action,
        warnings,
        {
            "best": candidate_payload(best.candidate, best.quality, best.status),
            "results": [candidate_payload(result.candidate, result.quality, result.status) for result in results[:3] if result.candidate],
        },
    )
    return payload, telegram_candidate_text(best)


def monitor_severity_counts(rows: list[MonitorRow]) -> dict[str, int]:
    urgent_statuses = {"EXPIRY", "EXPIRY RISK", "DEFEND", "TAKE PROFIT", "REVIEW"}
    urgent_count = sum(1 for row in rows if row.status.upper() in urgent_statuses)
    watch_count = sum(1 for row in rows if row.status.upper() == "WATCH")
    hold_count = sum(1 for row in rows if row.status.upper() == "HOLD")
    review_count = sum(1 for row in rows if row.status.upper() == "REVIEW")
    return {
        "urgent_count": urgent_count,
        "watch_count": watch_count,
        "hold_count": hold_count,
        "review_count": review_count,
    }


def monitor_machine_action_reason(rows: list[MonitorRow], counts: dict[str, int]) -> tuple[str, str]:
    if counts["urgent_count"] > 0:
        urgent_statuses = {"EXPIRY", "EXPIRY RISK", "DEFEND", "TAKE PROFIT", "REVIEW"}
        urgent = min((row for row in rows if row.status.upper() in urgent_statuses), key=lambda row: monitor_result_rank(row.status))
        return f"{urgent.symbol} {urgent.status} - {urgent.action}", urgent.threat
    if counts["watch_count"] > 0:
        if counts["watch_count"] == 1:
            return "No urgent action.", "1 position is on watch but does not require action yet."
        return "No urgent action.", f"{counts['watch_count']} positions are on watch but do not require action yet."
    return "No urgent action.", "All positions are holding normally."


def monitor_machine_response(rows: list[MonitorRow], state: PortfolioState, settings: Settings | None = None, max_candidates: int = 3) -> tuple[dict[str, Any], str]:
    shown = rows[:max_candidates]
    settings = settings or Settings()
    counts = monitor_severity_counts(rows)
    summary = f"{len(rows)} open strategies; {counts['urgent_count']} urgent, {counts['watch_count']} watch"
    action, reason = monitor_machine_action_reason(rows, counts)
    risk_limit = state.net_liq * settings.max_portfolio_risk_pct
    data = {
        "portfolio": {
            "status": state.health_status,
            "risk": state.open_risk,
            "risk_limit": risk_limit,
            "net_liq": state.net_liq,
            **counts,
        },
        "severity": counts,
        "positions": [
            {
                "symbol": row.symbol,
                "strategy": row.strategy,
                "status": row.status,
                "action": row.action,
                "reason": row.threat,
                "risk": row.max_risk,
                "pnl": row.pnl,
                "pnl_pct": row.pnl_pct,
                "data_confidence": "LIVE",
            }
            for row in shown
        ],
    }
    text_lines = [
        f"Monitor: {summary}",
        f"Status: {state.health_status}",
        f"Action: {action}",
        f"Reason: {reason}",
        f"Risk: ${state.open_risk:,.0f} / ${risk_limit:,.0f}",
        "Data: LIVE",
    ]
    for row in shown:
        text_lines.extend(
            [
                "",
                f"{row.symbol}: {row.status} {row.strategy}",
                f"P/L: {pnl_text(row)}",
                f"Action: {row.action}",
                f"Reason: {row.threat}",
                f"Risk: {money_or_unknown(row.max_risk)}",
                "Data: LIVE",
            ]
        )
    return response_json("monitor", summary, action, [], data), "\n".join(text_lines)


def journal_machine_response(trades: list[JournalTrade], command: str = "journal", max_candidates: int = 3) -> tuple[dict[str, Any], str]:
    shown = trades[:max_candidates]
    open_count = sum(1 for trade in trades if trade.status == "OPEN")
    summary = f"{open_count} open trades; {len(trades) - open_count} closed in result set"
    data = {
        "trades": [
            {
                "symbol": trade.symbol,
                "strategy": trade.strategy_type,
                "status": trade.status,
                "entry": journal_entry_text(trade),
                "exit": journal_exit_text(trade),
                "risk": trade.max_risk,
                "realised_pnl": trade.realised_pnl,
            }
            for trade in shown
        ]
    }
    lines = [f"Journal: {summary}", "Status: OK", "Action: review journal", "Reason: journal snapshot", "Risk: per trade below", "Data: journal"]
    for trade in shown:
        lines.append(f"{trade.symbol}: {trade.status} {trade.strategy_type} | Risk {money_or_unknown(trade.max_risk)} | Data: journal")
    return response_json(command, summary, "Review journal", [], data), "\n".join(lines)


def stats_machine_response(trades: list[JournalTrade]) -> tuple[dict[str, Any], str]:
    block = stat_block(trades)
    summary = f"{block.trades} trades; realised {format_money(block.total_realised_pnl)}"
    data = {
        "trades": block.trades,
        "open_trades": block.open_trades,
        "closed_trades": block.closed_trades,
        "win_rate": block.win_rate,
        "realised_pnl": block.total_realised_pnl,
    }
    return response_json("stats", summary, "Review stats", [], data), f"Stats: {summary}\nStatus: OK\nAction: review stats\nReason: journal statistics\nRisk: n/a\nData: journal"


def limited_symbols(symbols: list[str], max_symbols: int) -> tuple[list[str], str]:
    total = len(symbols)
    if max_symbols == 0:
        return symbols, f"Watchlist has {total} symbols; scanning all {total} (--max-symbols 0)"
    limited = symbols[:max_symbols]
    if total > max_symbols:
        return limited, f"Watchlist has {total} symbols; scanning first {len(limited)} due to --max-symbols {max_symbols}"
    return limited, f"Watchlist has {total} symbols; scanning {len(limited)} due to --max-symbols {max_symbols}"


async def scan_watchlist(args: argparse.Namespace) -> None:
    from tastytrade import DXLinkStreamer

    settings = Settings.from_env()
    session = make_session(settings)
    title = args.watchlist or "Manual symbols"
    try:
        symbols = await resolve_symbols(args.symbols, args.watchlist, session=session)
    except ValueError as exc:
        console.print(Panel(str(exc), border_style="red"))
        return
    if not symbols:
        console.print(Panel("No symbols supplied or found.", border_style="yellow"))
        return
    total_symbols = len(symbols)
    symbols, limit_message = limited_symbols(symbols, args.max_symbols)
    data_status = MarketDataStatus(debug=args.debug, debug_dxlink=getattr(args, "debug_dxlink", False))
    results: list[SymbolScanResult] = []
    if not machine_output(args):
        console.print(f"[dim]{limit_message}[/dim]")
    scan_timestamp = datetime.now().astimezone()
    market_metrics = await collect_market_metrics(session, symbols)
    ivrs = ivrs_from_metrics(symbols, market_metrics)
    if all(value is None for value in ivrs.values()):
        ivrs = await collect_ivrs(session, symbols)
    passing_symbols, skipped_ivr_results = prefilter_symbols_by_ivr(
        symbols,
        ivrs,
        args.min_ivr,
        args.include_no_ivr,
    )
    results.extend(skipped_ivr_results)
    removed_count = len(skipped_ivr_results)
    if not machine_output(args):
        console.print(f"[dim]Watchlist has {total_symbols} symbols[/dim]")
        console.print(f"[dim]IVR filter >= {args.min_ivr:g} removed {removed_count}[/dim]")
        console.print(f"[dim]Scanning {len(passing_symbols)} symbols after pre-filter[/dim]")
    state = (
        await live_portfolio_state(session, settings, args.account, args.quote_timeout)
        if passing_symbols
        else classify_portfolio_health(open_portfolio_state(settings.fallback_net_liq), settings)
    )
    if not machine_output(args) and not passing_symbols and removed_count:
        console.print(Panel("No symbols passed IVR filter.", border_style="yellow"))
    cache = MarketDataSnapshotCache()
    market_data: DXLinkScanMarketData | None = None
    use_shared_streamer = passing_symbols and session.__class__ is not object
    if use_shared_streamer:
        try:
            async with DXLinkStreamer(session) as streamer:
                if data_status.debug_dxlink:
                    data_status.debug_lines.append("DXLink streamer connection opened once for scan-watchlist")
                market_data = DXLinkScanMarketData(
                    streamer,
                    cache,
                    data_status,
                    chunk_size=getattr(args, "dxlink_chunk_size", DXLINK_CHUNK_SIZE),
                    retry_chunk_size=DXLINK_RETRY_CHUNK_SIZE,
                    greek_timeout_seconds=getattr(args, "dxlink_greek_timeout_seconds", args.greeks_timeout),
                    quote_timeout_seconds=getattr(args, "dxlink_quote_timeout_seconds", args.quote_timeout),
                )
                for symbol in passing_symbols:
                    results.append(
                        await evaluate_symbol_scan(
                            session,
                            symbol,
                            state,
                            settings,
                            args.dte_min,
                            args.dte_max,
                            args.target_dte,
                            args.expiration_cycle,
                            args.width,
                            args.target_delta,
                            args.greeks_timeout,
                            args.quote_timeout,
                            data_status,
                            args.strict_liquidity,
                            ivrs.get(symbol.upper()),
                            market_data=market_data,
                            max_quote_age_seconds=getattr(args, "max_quote_age_seconds", MAX_QUOTE_AGE_SECONDS),
                            max_greek_age_seconds=getattr(args, "max_greek_age_seconds", MAX_GREEK_AGE_SECONDS),
                            require_live_data=getattr(args, "require_live_data", False),
                            allow_fallback_actionable=getattr(args, "allow_fallback_actionable", False),
                            market_metric=market_metrics.get(symbol.upper()),
                            requested_strategy=parse_strategy(getattr(args, "strategy", None)),
                            ignore_thesis_filter=getattr(args, "ignore_thesis_filter", False),
                        )
                    )
        except Exception as exc:
            data_status.mark_quotes_unavailable(exc)
            data_status.mark_greeks_unavailable(exc)
            if data_status.debug_dxlink:
                data_status.debug_lines.append(f"DXLink shared streamer failed; falling back per symbol: {type(exc).__name__}: {exc}")
            for symbol in passing_symbols:
                results.append(
                    await evaluate_symbol_scan(
                        session,
                        symbol,
                        state,
                        settings,
                        args.dte_min,
                        args.dte_max,
                        args.target_dte,
                        args.expiration_cycle,
                        args.width,
                        args.target_delta,
                        args.greeks_timeout,
                        args.quote_timeout,
                        data_status,
                        args.strict_liquidity,
                        ivrs.get(symbol.upper()),
                        require_live_data=getattr(args, "require_live_data", False),
                        allow_fallback_actionable=getattr(args, "allow_fallback_actionable", False),
                        market_metric=market_metrics.get(symbol.upper()),
                        requested_strategy=parse_strategy(getattr(args, "strategy", None)),
                        ignore_thesis_filter=getattr(args, "ignore_thesis_filter", False),
                    )
                )
    else:
        for symbol in passing_symbols:
            results.append(
                await evaluate_symbol_scan(
                    session,
                    symbol,
                    state,
                    settings,
                    args.dte_min,
                    args.dte_max,
                    args.target_dte,
                    args.expiration_cycle,
                    args.width,
                    args.target_delta,
                    args.greeks_timeout,
                    args.quote_timeout,
                    data_status,
                    args.strict_liquidity,
                    ivrs.get(symbol.upper()),
                    require_live_data=getattr(args, "require_live_data", False),
                    allow_fallback_actionable=getattr(args, "allow_fallback_actionable", False),
                    market_metric=market_metrics.get(symbol.upper()),
                    requested_strategy=parse_strategy(getattr(args, "strategy", None)),
                    ignore_thesis_filter=getattr(args, "ignore_thesis_filter", False),
                )
            )
    if market_data:
        data_status.update_snapshot_counts(
            cache,
            getattr(args, "max_quote_age_seconds", MAX_QUOTE_AGE_SECONDS),
            getattr(args, "max_greek_age_seconds", MAX_GREEK_AGE_SECONDS),
        )
    if machine_output(args):
        max_candidates = int(getattr(args, "max_candidates", 3) or 3)
        payload, text = scan_machine_response("scan-watchlist", sort_symbol_results(results)[:max_candidates])
        emit_response(args, payload, text)
        return
    print_watchlist_results(
        title,
        state,
        settings,
        results,
        args.hide_blocked and not args.include_blocked,
        data_status if passing_symbols else None,
        args.expand_all or getattr(args, "explain_all", False),
        args.strict_liquidity,
        getattr(args, "allow_fallback_actionable", False),
        getattr(args, "explain", False) or getattr(args, "explain_all", False),
        len(symbols),
        scan_timestamp,
    )


async def scan(args: argparse.Namespace) -> None:
    from tastytrade.instruments import get_option_chain

    settings = Settings.from_env()
    session = make_session(settings)
    chain = await unwrap_sdk(get_option_chain(session, args.symbol.upper()))
    symbol_metrics = await collect_market_metrics(session, [args.symbol.upper()])
    symbol_ivr = ivrs_from_metrics([args.symbol.upper()], symbol_metrics).get(args.symbol.upper())
    today = date.today()
    selected_expiration = select_target_expiration(chain, today, args.dte_min, args.dte_max, args.target_dte, args.expiration_cycle)
    if not selected_expiration:
        lines = [
            f"NO TRADE {cycle_no_exp_tag(args.expiration_cycle)}",
            f"No {cycle_expiration_label(args.expiration_cycle)}s match the requested {args.dte_min}-{args.dte_max} DTE window.",
        ]
        nearest = nearest_expiration_summary(chain, today, args.expiration_cycle).lstrip("; ")
        if nearest:
            lines.append(nearest)
        if machine_output(args):
            payload = error_json("No expiration", "No expiration matched the requested DTE window.")
            emit_response(args, payload, "NO TRADE\nAction: no trade\nReason: no expiration\nRisk: n/a\nData: UNKNOWN")
            return
        console.print(Panel("\n".join(lines), border_style="yellow"))
        return

    expiration = selected_expiration.expiration
    dte = selected_expiration.dte
    market_context = await collect_market_context(session, args.symbol.upper(), expiration, symbol_metrics.get(args.symbol.upper()))
    requested_strategy = parse_strategy(getattr(args, "strategy", None))
    allowed_strategies = allowed_strategies_for_context(
        market_context,
        requested_strategy,
        getattr(args, "ignore_thesis_filter", False),
    )
    options = normalize_chain(chain, expiration)
    if not options:
        if machine_output(args):
            payload = error_json("No option contracts", "No option contracts returned for that expiration.")
            emit_response(args, payload, "NO TRADE\nAction: no trade\nReason: no option contracts\nRisk: n/a\nData: UNKNOWN")
            return
        console.print(Panel("No option contracts returned for that expiration.", border_style="yellow"))
        return

    if not machine_output(args):
        console.print(
            Panel(
                f"{args.symbol.upper()} expiry {expiration.isoformat()} ({dte} DTE, target {args.target_dte}, {selected_expiration.cycle})",
                title="Checklist Scan",
                border_style="cyan",
            )
        )
    if not machine_output(args) and (args.show_ivr or symbol_ivr is not None):
        console.print(f"[dim]IVR: {symbol_ivr:g}[/dim]" if symbol_ivr is not None else "[dim]IVR: unavailable[/dim]")
    if not machine_output(args):
        console.print(f"[dim]Collecting DXLink greeks for {len(options)} contracts...[/dim]")
    greeks = await collect_greeks(session, [o.streamer_symbol for o in options], args.greeks_timeout)
    if not greeks:
        if machine_output(args):
            payload = error_json("No greeks", "No greeks received from market data.")
            emit_response(args, payload, "NO TRADE\nAction: no trade\nReason: no greeks\nRisk: n/a\nData: MISSING")
            return
        console.print(Panel("No greeks received from DXLink.", border_style="red"))
        return

    auto_width, widths = parse_widths(args.width)
    preview = []
    for width in widths:
        preview.extend(
            build_candidates(
                args.symbol.upper(),
                expiration,
                dte,
                options,
                greeks,
                {},
                width,
                args.target_delta,
                require_quotes=False,
                allowed_strategies=allowed_strategies,
            )
        )
    quote_symbols = sorted({leg.streamer_symbol for candidate in preview for leg in candidate.legs})
    if not machine_output(args):
        console.print(f"[dim]Collecting DXLink quotes for {len(quote_symbols)} candidate legs...[/dim]")
    quotes = await collect_quotes(session, quote_symbols, args.quote_timeout)
    state = await live_portfolio_state(session, settings, args.account, args.quote_timeout)
    if args.net_liq:
        state.net_liq = args.net_liq
        state = classify_portfolio_health(state, settings)
    candidates = []
    for width in widths:
        candidates.extend(
            build_candidates(
                args.symbol.upper(),
                expiration,
                dte,
                options,
                greeks,
                quotes,
                width,
                args.target_delta,
                allowed_strategies=allowed_strategies,
            )
        )
    candidates = [mark_candidate_live_dxlink(candidate) for candidate in candidates]
    # Single-symbol scans show IVR context but do not pre-filter out candidates.
    smallest_candidate = smallest_available_candidate(candidates)
    if auto_width:
        candidates = select_auto_width_candidates(candidates, state, settings)
    if machine_output(args):
        selected = select_auto_width_candidates(candidates, state, settings) if auto_width else candidates
        best = best_candidate_for_symbol(selected, state, settings, args.strict_liquidity, market_context=market_context)
        results: list[SymbolScanResult] = []
        if best:
            candidate, quality, decision = best
            results.append(
                SymbolScanResult(
                    symbol=args.symbol.upper(),
                    status=watchlist_status(candidate, quality, decision),
                    strategy=candidate.strategy.value,
                    ivr=symbol_ivr,
                    credit_to_width=candidate.credit_to_width,
                    max_risk=candidate.max_risk,
                    fill_quality=quality.fill_quality,
                    note=" ".join(compact_tags(candidate, quality, decision)),
                    candidate=candidate,
                    quality=quality,
                    decision=decision,
                    target_dte=args.target_dte,
                    expiration_cycle=selected_expiration.cycle,
                    market_context=market_context,
                )
            )
        payload, text = scan_machine_response("ticket" if getattr(args, "ticket_mode", False) else "scan", results)
        emit_response(args, payload, text)
        return
    print_portfolio_snapshot(state, settings)
    account_line = f"net liq ${state.net_liq:,.0f} | open risk ${state.open_risk:,.0f} | open positions {state.open_positions}"
    if auto_width:
        max_trade_risk = state.net_liq * settings.max_trade_risk_pct
        account_line += f"\nWidth mode: auto ({', '.join(f'{w:g}' for w in widths)}) | per-trade risk limit ${max_trade_risk:,.0f}"
    else:
        max_trade_risk = state.net_liq * settings.max_trade_risk_pct
    console.print(Panel(account_line, title="Account Checklist", border_style="blue", box=box.ROUNDED))
    if market_context:
        excluded = thesis_excluded_strategies(allowed_strategies)
        console.print(
            Panel(
                "\n".join(
                    [
                        f"Trend: {market_context.trend_state}",
                        f"Allowed strategies: {strategy_names(allowed_strategies)}",
                        f"Excluded: {strategy_names(excluded)}",
                    ]
                ),
                title="Market Thesis",
                border_style="cyan",
                box=box.ROUNDED,
            )
        )
    if candidates:
        print_candidate_panels(
            candidates,
            state,
            settings,
            args.strict_liquidity,
            args.target_dte,
            selected_expiration.cycle,
            market_context,
            getattr(args, "explain_all", False),
            getattr(args, "explain", False) or getattr(args, "explain_all", False),
        )
    if not candidates:
        if market_context:
            console.print(Panel("No clean actionable setup passed.\nReason: no thesis-compatible setup passed.", border_style="yellow"))
        print_no_trade(auto_width, max_trade_risk, smallest_candidate, settings)


def journal_trade_id(strategy: OpenStrategy, source_account: str | None) -> str:
    raw = "|".join(
        [
            source_account or "default",
            strategy.underlying,
            strategy.strategy,
            strategy.expiration.isoformat(),
            strategy_strikes(strategy),
            str(strategy.quantity),
        ]
    )
    return re.sub(r"[^A-Z0-9a-z_.:-]+", "-", raw)


def journal_leg_payload(strategy: OpenStrategy) -> str:
    legs = [
        {
            "symbol": leg.symbol,
            "streamer_symbol": leg.streamer_symbol,
            "underlying": leg.underlying,
            "expiration": leg.expiration.isoformat(),
            "option_type": leg.option_type,
            "strike": leg.strike,
            "quantity": leg.quantity,
            "average_open_price": leg.average_open_price,
            "multiplier": leg.multiplier,
        }
        for leg in strategy.legs
    ]
    return json.dumps(legs, separators=(",", ":"), sort_keys=True)


def legs_payload(legs: list[PositionLeg]) -> str:
    payload = [
        {
            "symbol": leg.symbol,
            "streamer_symbol": leg.streamer_symbol,
            "underlying": leg.underlying,
            "expiration": leg.expiration.isoformat(),
            "option_type": leg.option_type,
            "strike": leg.strike,
            "quantity": leg.quantity,
            "average_open_price": leg.average_open_price,
            "multiplier": leg.multiplier,
        }
        for leg in legs
    ]
    return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def parse_journal_legs(trade: JournalTrade) -> list[PositionLeg]:
    try:
        raw_legs = json.loads(trade.legs_json or "[]")
    except json.JSONDecodeError:
        return []
    legs: list[PositionLeg] = []
    for raw in raw_legs if isinstance(raw_legs, list) else []:
        try:
            expiration = date.fromisoformat(str(raw["expiration"]))
            legs.append(
                PositionLeg(
                    symbol=str(raw.get("symbol") or ""),
                    streamer_symbol=raw.get("streamer_symbol"),
                    underlying=str(raw.get("underlying") or trade.symbol).upper(),
                    expiration=expiration,
                    option_type=str(raw.get("option_type") or "").lower(),
                    strike=float(raw.get("strike")),
                    quantity=int(raw.get("quantity")),
                    average_open_price=float(raw["average_open_price"]) if raw.get("average_open_price") is not None else None,
                    multiplier=int(raw.get("multiplier") or CONTRACT_MULTIPLIER),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return legs if legs else fallback_journal_legs(trade)


def journal_leg_key(leg: PositionLeg) -> tuple[str, date, str, float, int]:
    return (leg.underlying.upper(), leg.expiration, leg.option_type.lower(), round(float(leg.strike), 3), int(leg.quantity))


def matching_legs(old_legs: list[PositionLeg], current_legs: list[PositionLeg]) -> list[PositionLeg]:
    current_keys = {journal_leg_key(leg) for leg in current_legs}
    return [leg for leg in old_legs if journal_leg_key(leg) in current_keys]


def disappeared_legs(old_legs: list[PositionLeg], current_legs: list[PositionLeg]) -> list[PositionLeg]:
    current_keys = {journal_leg_key(leg) for leg in current_legs}
    return [leg for leg in old_legs if journal_leg_key(leg) not in current_keys]


def replacement_legs(old_legs: list[PositionLeg], current_legs: list[PositionLeg]) -> list[PositionLeg]:
    old_keys = {journal_leg_key(leg) for leg in old_legs}
    return [leg for leg in current_legs if journal_leg_key(leg) not in old_keys]


def compatible_lifecycle_trade(trade: JournalTrade, strategy: OpenStrategy) -> bool:
    if trade.symbol.upper() != strategy.underlying.upper() or trade.expiration != strategy.expiration.isoformat():
        return False
    if trade.status not in {"OPEN", "ADJUSTED", "REVIEW"}:
        return False
    return compatible_strategy_family(trade.strategy_type, strategy.strategy)


def compatible_strategy_family(old_strategy: str, new_strategy: str) -> bool:
    if old_strategy == new_strategy:
        return True
    compatible = {
        "iron-condor": {"iron-fly", "put-credit-spread", "call-credit-spread", "unknown-complex"},
        "iron-fly": {"iron-condor", "put-credit-spread", "call-credit-spread", "unknown-complex"},
        "put-credit-spread": {"iron-condor", "iron-fly", "unknown-complex"},
        "call-credit-spread": {"iron-condor", "iron-fly", "unknown-complex"},
    }
    return new_strategy in compatible.get(old_strategy, set())


def related_strategy_family(old_strategy: str, new_strategy: str) -> bool:
    if compatible_strategy_family(old_strategy, new_strategy):
        return True
    defined_risk = {"iron-condor", "iron-fly", "put-credit-spread", "call-credit-spread", "unknown-complex"}
    return old_strategy in defined_risk and new_strategy in defined_risk


def adjustment_classification(trade: JournalTrade, strategy: OpenStrategy) -> tuple[str, str]:
    old_legs = parse_journal_legs(trade)
    retained = matching_legs(old_legs, strategy.legs)
    closed = disappeared_legs(old_legs, strategy.legs)
    opened = replacement_legs(old_legs, strategy.legs)
    if not compatible_lifecycle_trade(trade, strategy):
        return "UNKNOWN_COMPLEX", "different underlying, expiration, or incompatible strategy family"
    if not retained and not opened:
        return "FULL_CLOSE", "no retained or replacement legs"
    if retained and closed and opened:
        if {leg.option_type for leg in closed} == {leg.option_type for leg in opened}:
            return "ROLL", "some original legs retained and replacement legs opened on the adjusted side"
        return "PARTIAL_ADJUSTMENT", "some original legs retained and replacement legs opened"
    if retained and closed:
        return "PARTIAL_ADJUSTMENT", "some original legs retained and some disappeared"
    if retained:
        return "PARTIAL_ADJUSTMENT", "some original legs retained in current structure"
    return "UNKNOWN_COMPLEX", "same underlying and expiration but no retained legs"


def find_lifecycle_match(strategy: OpenStrategy, existing: list[JournalTrade]) -> JournalTrade | None:
    candidates: list[tuple[int, JournalTrade]] = []
    for trade in existing:
        if not compatible_lifecycle_trade(trade, strategy):
            continue
        retained = matching_legs(parse_journal_legs(trade), strategy.legs)
        if retained:
            candidates.append((len(retained), trade))
    if not candidates:
        return None
    return sorted(candidates, key=lambda item: (-item[0], item[1].opened_at))[0][1]


def fallback_journal_legs(trade: JournalTrade) -> list[PositionLeg]:
    try:
        expiration = date.fromisoformat(trade.expiration)
    except ValueError:
        return []
    legs: list[PositionLeg] = []
    quantity = max(abs(trade.quantity), 1)
    if trade.strategy_type in {"long-call", "short-call", "long-put", "short-put"}:
        strike_match = re.search(r"\d+(?:\.\d+)?", trade.strikes)
        if not strike_match:
            return []
        option_type = "call" if "call" in trade.strategy_type else "put"
        side = 1 if trade.strategy_type.startswith("long-") else -1
        return [
            PositionLeg(
                symbol="",
                underlying=trade.symbol.upper(),
                expiration=expiration,
                option_type=option_type,
                strike=float(strike_match.group(0)),
                quantity=side * quantity,
            )
        ]
    for part in trade.strikes.split():
        side = "call" if part.endswith("C") else "put" if part.endswith("P") else ""
        if not side:
            continue
        strikes = [float(value) for value in re.findall(r"\d+(?:\.\d+)?", part)]
        if len(strikes) != 2:
            continue
        legs.append(PositionLeg(symbol="", underlying=trade.symbol.upper(), expiration=expiration, option_type=side, strike=strikes[0], quantity=-quantity))
        legs.append(PositionLeg(symbol="", underlying=trade.symbol.upper(), expiration=expiration, option_type=side, strike=strikes[1], quantity=quantity))
    return legs


def journal_opening_cashflow(trade: JournalTrade) -> float | None:
    if trade.net_opening_cashflow is not None:
        return trade.net_opening_cashflow
    quantity = max(abs(trade.quantity), 1) * CONTRACT_MULTIPLIER
    credit = journal_entry_credit_per_share(trade)
    debit = journal_entry_debit_per_share(trade)
    if credit is not None:
        return round(credit * quantity, 2)
    if debit is not None:
        return round(-debit * quantity, 2)
    return None


def journal_trade_from_strategy(strategy: OpenStrategy, source_account: str | None, today: date) -> JournalTrade:
    entry_credit_dollars = strategy_entry_credit(strategy)
    entry_debit_dollars = strategy_entry_debit(strategy)
    max_risk = strategy_width_risk(strategy, entry_credit_dollars)
    entry_credit = (
        round(entry_credit_dollars / (max(abs(strategy.quantity), 1) * CONTRACT_MULTIPLIER), 4)
        if entry_credit_dollars is not None
        else None
    )
    entry_debit = (
        round(entry_debit_dollars / (max(abs(strategy.quantity), 1) * CONTRACT_MULTIPLIER), 4)
        if entry_debit_dollars is not None
        else None
    )
    opening_side = "CREDIT" if entry_credit is not None else "DEBIT" if entry_debit is not None else strategy.opening_side
    tags: list[str] = []
    notes: list[str] = []
    if entry_credit is None and opening_side == "CREDIT":
        tags.append("[UNKNOWN-CREDIT]")
        notes.append("entry credit unknown")
    if entry_debit is None and opening_side == "DEBIT":
        tags.append("[UNKNOWN-DEBIT]")
        notes.append("entry debit unknown")
    if strategy.note:
        notes.append(strategy.note)
    if strategy.note in {"REVIEW REQUIRED", "UNDEFINED RISK"} or strategy.strategy in {"unknown-complex", "short-call", "short-put", "short-strangle"}:
        tags.append("[REVIEW]")
    return JournalTrade(
        trade_id=journal_trade_id(strategy, source_account),
        opened_at=today.isoformat(),
        closed_at=None,
        symbol=strategy.underlying,
        strategy_type=strategy.strategy,
        expiration=strategy.expiration.isoformat(),
        dte_at_entry=(strategy.expiration - today).days,
        quantity=strategy.quantity,
        strikes=strategy_strikes(strategy),
        entry_credit=entry_credit,
        entry_debit=entry_debit,
        exit_credit=None,
        exit_debit=None,
        net_opening_cashflow=strategy_net_credit(strategy.legs) if all(leg.average_open_price is not None for leg in strategy.legs) else None,
        net_closing_cashflow=None,
        max_risk=max_risk,
        max_profit=strategy.max_profit,
        realised_pnl=None,
        realised_pnl_source="UNKNOWN",
        pnl_pct_of_max=None,
        winner=None,
        status="OPEN",
        opening_side=opening_side or "UNKNOWN",
        premium_capture=None,
        notes="; ".join(notes),
        tags=" ".join(dict.fromkeys(tags)),
        source_account=source_account,
        legs_json=journal_leg_payload(strategy),
    )


def width_from_strikes(strikes: str) -> float | None:
    widths: list[float] = []
    for part in strikes.split():
        values = [float(value) for value in re.findall(r"\d+(?:\.\d+)?", part)]
        if len(values) >= 2:
            widths.append(max(values) - min(values))
    return max(widths) if widths else None


def journal_entry_credit_per_share(trade: JournalTrade) -> float | None:
    if trade.entry_credit is None:
        return None
    quantity = max(abs(trade.quantity), 1)
    width = width_from_strikes(trade.strikes)
    if width is not None and trade.entry_credit > width:
        return round(trade.entry_credit / (quantity * CONTRACT_MULTIPLIER), 4)
    return trade.entry_credit


def journal_entry_debit_per_share(trade: JournalTrade) -> float | None:
    if trade.entry_debit is None:
        return None
    quantity = max(abs(trade.quantity), 1)
    width = width_from_strikes(trade.strikes)
    if width is not None and trade.entry_debit > width:
        return round(trade.entry_debit / (quantity * CONTRACT_MULTIPLIER), 4)
    return trade.entry_debit


def journal_entry_text(trade: JournalTrade) -> str:
    credit = journal_entry_credit_per_share(trade)
    debit = journal_entry_debit_per_share(trade)
    if credit is not None:
        return f"entry credit ${credit:.2f}"
    if debit is not None:
        return f"entry debit ${debit:.2f}"
    return "entry unknown"


def journal_exit_credit_per_share(trade: JournalTrade) -> float | None:
    if trade.exit_credit is None:
        return None
    quantity = max(abs(trade.quantity), 1)
    return round(trade.exit_credit / (quantity * CONTRACT_MULTIPLIER), 4) if trade.exit_credit > 20 else trade.exit_credit


def journal_exit_debit_per_share(trade: JournalTrade) -> float | None:
    if trade.exit_debit is None:
        return None
    quantity = max(abs(trade.quantity), 1)
    return round(trade.exit_debit / (quantity * CONTRACT_MULTIPLIER), 4) if trade.exit_debit > 20 else trade.exit_debit


def journal_exit_text(trade: JournalTrade) -> str:
    credit = journal_exit_credit_per_share(trade)
    debit = journal_exit_debit_per_share(trade)
    if credit is not None:
        return f"exit credit ${credit:.2f}"
    if debit is not None:
        return f"exit debit ${debit:.2f}"
    if trade.status == "CLOSED":
        return "exit unknown"
    return ""


def linked_adjustment_event(trade: JournalTrade) -> TradeEvent | None:
    events = [
        event
        for event in journal_db.list_trade_events(trade.trade_id, DB_PATH)
        if event.event_type == "POSSIBLE_ADJUSTMENT" and event.linked_trade_id
    ]
    return events[-1] if events else None


def linked_current_trade(trade: JournalTrade) -> JournalTrade | None:
    event = linked_adjustment_event(trade)
    return journal_db.get_trade(event.linked_trade_id, DB_PATH) if event and event.linked_trade_id else None


def journal_current_text(trade: JournalTrade) -> str:
    linked = linked_current_trade(trade)
    if linked is None:
        return ""
    credit = journal_entry_credit_per_share(linked)
    debit = journal_entry_debit_per_share(linked)
    entry = f"linked open credit ${credit:.2f}" if credit is not None else f"linked open debit ${debit:.2f}" if debit is not None else "linked open entry unknown"
    return f"{entry}\n{linked.trade_id}"


def journal_risk_text(trade: JournalTrade) -> str:
    linked = linked_current_trade(trade)
    if linked is not None and trade.status in {"ADJUSTED", "REVIEW"}:
        return f"current {money_or_unknown(linked.max_risk)}"
    return money_or_unknown(trade.max_risk)


def journal_live_pnl_text(trade: JournalTrade, live_rows: dict[str, JournalLivePnl]) -> str:
    linked = linked_current_trade(trade)
    if trade.status == "REVIEW" and "[POSSIBLE-ADJUSTMENT]" in trade.tags:
        linked_live = live_rows.get(linked.trade_id) if linked else None
        live = f"Live P/L {format_money(linked_live.pnl)}\n" if linked_live and linked_live.pnl is not None else ""
        return f"{live}Adjustment P/L UNKNOWN\nLifecycle P/L UNKNOWN [POSSIBLE-ADJUSTMENT]"
    if trade.status == "ADJUSTED" and "[ADJ-PNL-UNKNOWN]" in trade.tags:
        linked_live = live_rows.get(linked.trade_id) if linked else None
        live = f"Live P/L {format_money(linked_live.pnl)}\n" if linked_live and linked_live.pnl is not None else ""
        return f"{live}Adjustment P/L UNKNOWN\nLifecycle P/L UNKNOWN [ADJ-PNL-UNKNOWN]"
    if trade.status not in {"OPEN", "ADJUSTED", "REVIEW"}:
        if trade.realised_pnl is None:
            return "UNKNOWN [NO CLOSE FILL]"
        base = None
        if trade.opening_side == "DEBIT":
            debit = journal_entry_debit_per_share(trade)
            base = debit * max(abs(trade.quantity), 1) * CONTRACT_MULTIPLIER if debit else None
        suffix = f" ({trade.realised_pnl / base:+.0%})" if base else ""
        return f"{format_money(trade.realised_pnl)}{suffix}"
    row = live_rows.get(trade.trade_id)
    credit = journal_entry_credit_per_share(trade)
    debit = journal_entry_debit_per_share(trade)
    if credit is None and debit is None:
        if trade.opening_side == "CREDIT":
            return "UNKNOWN [NO ENTRY CREDIT]"
        if trade.opening_side == "DEBIT":
            return "UNKNOWN [NO ENTRY DEBIT]"
        return "UNKNOWN [NO ENTRY]"
    if row is None:
        return "UNKNOWN [NO LIVE MARK]"
    if row.pnl is None:
        return "UNKNOWN [NO LIVE MARK]"
    if trade.status == "ADJUSTED":
        if "[ADJUSTMENT-PNL-UNKNOWN]" in trade.tags or "[ADJ-PNL-UNKNOWN]" in trade.tags:
            return f"LIVE {format_money(row.pnl)} / adjustment P/L unknown [ADJUSTMENT-PNL-UNKNOWN]"
        lifecycle = round((trade.realised_pnl or 0.0) + row.pnl, 2)
        return f"{format_money(lifecycle)} lifecycle ({format_money(trade.realised_pnl)} adj, {format_money(row.pnl)} live)"
    sign = "+" if row.pnl >= 0 else "-"
    pct = f" ({row.pnl_pct:+.0%})" if row.pnl_pct is not None else ""
    return f"{sign}${abs(row.pnl):,.0f}{pct} live"


def journal_live_pnl_for_strategy(
    trade: JournalTrade,
    strategy: OpenStrategy,
    quotes: dict[str, QuotePoint],
    source_account: str | None,
) -> JournalLivePnl:
    entry_credit = journal_entry_credit_per_share(trade)
    entry_debit = journal_entry_debit_per_share(trade)
    close_debit = live_close_debit(strategy, quotes, entry_credit)
    pnl = strategy_live_pnl(strategy, quotes)
    pnl_base = (
        entry_debit * abs(strategy.quantity) * CONTRACT_MULTIPLIER
        if is_long_option_strategy(strategy) and entry_debit
        else entry_credit * abs(strategy.quantity) * CONTRACT_MULTIPLIER
        if entry_credit
        else None
    )
    pnl_pct = round(pnl / pnl_base, 4) if pnl is not None and pnl_base else None
    debug_lines = [
        f"{strategy.underlying} {strategy.strategy} qty {abs(strategy.quantity)}",
        f"entry_credit {entry_credit if entry_credit is not None else 'UNKNOWN'}",
        f"entry_debit {entry_debit if entry_debit is not None else 'UNKNOWN'}",
    ]
    for leg in sorted(strategy.legs, key=lambda item: (item.option_type, item.strike, item.quantity)):
        debug_lines.append(quote_debug(leg, quotes.get(leg.streamer_symbol or "")))
    debug_lines.append(f"close_debit {close_debit if close_debit is not None else 'UNKNOWN'}")
    debug_lines.append(f"pnl {format_money(pnl)}")
    debug_lines.append(f"journal_trade_id {journal_trade_id(strategy, source_account)} stored_entry {trade.entry_credit}")
    return JournalLivePnl(
        trade_id=trade.trade_id,
        symbol=strategy.underlying,
        strategy=strategy.strategy,
        quantity=abs(strategy.quantity),
        entry_credit=entry_credit,
        entry_debit=entry_debit,
        close_debit=close_debit,
        pnl=pnl,
        pnl_pct=pnl_pct,
        debug_lines=debug_lines,
    )


async def live_journal_rows(args: argparse.Namespace, trades: list[JournalTrade]) -> dict[str, JournalLivePnl]:
    settings = Settings.from_env()
    session = make_session(settings)
    account = await get_account(session, settings, args.account)
    source_account = getattr(account, "account_number", None) if account else settings.account_number
    _, strategies, quotes, _, _ = await live_open_strategy_context(
        session, settings, source_account, args.quote_timeout
    )
    open_trades = {trade.trade_id: trade for trade in trades if trade.status in {"OPEN", "ADJUSTED", "REVIEW"}}
    live_rows: dict[str, JournalLivePnl] = {}
    for strategy in strategies:
        trade_id = journal_trade_id(strategy, source_account)
        trade = open_trades.get(trade_id) or find_lifecycle_match(strategy, list(open_trades.values()))
        if trade:
            live_rows[trade.trade_id] = journal_live_pnl_for_strategy(trade, strategy, quotes, source_account)
    return live_rows


def parse_option_symbol(symbol: str) -> dict[str, Any] | None:
    match = re.match(r"^\s*([A-Z./]+)\s+(\d{6})([CP])(\d{8})\s*$", symbol)
    if not match:
        return None
    yy, mm, dd = int(match.group(2)[:2]), int(match.group(2)[2:4]), int(match.group(2)[4:6])
    year = 2000 + yy
    return {
        "underlying": match.group(1).strip().upper(),
        "expiration": date(year, mm, dd),
        "option_type": "call" if match.group(3) == "C" else "put",
        "strike": int(match.group(4)) / 1000,
    }


def normalize_order_action(action: Any) -> str:
    value = getattr(action, "value", action)
    normalized = str(value or "").strip().lower().replace("_", " ").replace("-", " ")
    aliases = {
        "stc": "sell to close",
        "sell": "sell to close",
        "btc": "buy to close",
        "buy": "buy to close",
    }
    return aliases.get(normalized, normalized)


def expected_closing_action(leg: PositionLeg) -> str:
    return "sell to close" if leg.quantity > 0 else "buy to close"


def closing_fill_cashflow(fill: ClosingFill) -> float:
    sign = 1 if normalize_order_action(fill.action) == "sell to close" else -1
    return round(sign * abs(fill.quantity) * fill.price * CONTRACT_MULTIPLIER, 2)


def parse_opened_at(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            return datetime.combine(date.fromisoformat(value), datetime.min.time(), tzinfo=timezone.utc)
        except ValueError:
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def fill_is_after_open(fill: ClosingFill, opened_at: datetime | None) -> bool:
    if opened_at is None or fill.executed_at is None:
        return True
    executed = fill.executed_at if fill.executed_at.tzinfo else fill.executed_at.replace(tzinfo=timezone.utc)
    return executed >= opened_at


def fill_matches_leg(fill: ClosingFill, leg: PositionLeg, opened_at: datetime | None) -> bool:
    if not fill_is_after_open(fill, opened_at):
        return False
    if normalize_order_action(fill.action) != expected_closing_action(leg):
        return False
    if fill.symbol and leg.symbol and fill.symbol == leg.symbol:
        return True
    return (
        fill.underlying.upper() == leg.underlying.upper()
        and fill.expiration == leg.expiration
        and fill.option_type == leg.option_type
        and abs(fill.strike - leg.strike) < 0.001
    )


def reconcile_trade_close_from_fills(trade: JournalTrade, fills: list[ClosingFill], closed_at: str) -> ReconciledClose | None:
    legs = parse_journal_legs(trade)
    opening_cashflow = journal_opening_cashflow(trade)
    if not legs or opening_cashflow is None:
        return None
    opened_at = parse_opened_at(trade.opened_at)
    used: set[int] = set()
    matched: list[ClosingFill] = []
    for leg in legs:
        needed = abs(leg.quantity)
        leg_matches: list[tuple[int, ClosingFill]] = []
        closed_qty = 0
        for idx, fill in enumerate(fills):
            if idx in used or not fill_matches_leg(fill, leg, opened_at):
                continue
            leg_matches.append((idx, fill))
            closed_qty += abs(fill.quantity)
            if closed_qty >= needed:
                break
        if closed_qty < needed:
            return None
        for idx, fill in leg_matches:
            used.add(idx)
            matched.append(fill)
    closing_cashflow = round(sum(closing_fill_cashflow(fill) for fill in matched), 2)
    realised = round(opening_cashflow + closing_cashflow, 2)
    latest_fill_time = max((fill.executed_at for fill in matched if fill.executed_at), default=None)
    effective_closed_at = latest_fill_time.isoformat(timespec="seconds") if latest_fill_time else closed_at
    per_share = abs(closing_cashflow) / (max(abs(trade.quantity), 1) * CONTRACT_MULTIPLIER)
    return ReconciledClose(
        closed_at=effective_closed_at,
        net_closing_cashflow=closing_cashflow,
        realised_pnl=realised,
        exit_credit=round(per_share, 4) if closing_cashflow > 0 else None,
        exit_debit=round(per_share, 4) if closing_cashflow < 0 else None,
    )


def reconcile_adjustment_from_fills(
    trade: JournalTrade,
    closed_legs: list[PositionLeg],
    fills: list[ClosingFill],
    timestamp: str,
) -> ReconciledClose | None:
    if not closed_legs:
        return None
    if any(leg.average_open_price is None for leg in closed_legs):
        return None
    opened_at = parse_opened_at(trade.opened_at)
    used: set[int] = set()
    matched: list[ClosingFill] = []
    for leg in closed_legs:
        needed = abs(leg.quantity)
        closed_qty = 0
        for idx, fill in enumerate(fills):
            if idx in used or not fill_matches_leg(fill, leg, opened_at):
                continue
            used.add(idx)
            matched.append(fill)
            closed_qty += abs(fill.quantity)
            if closed_qty >= needed:
                break
        if closed_qty < needed:
            return None
    opening_cashflow = round(sum(leg_net_credit(leg) for leg in closed_legs), 2)
    closing_cashflow = round(sum(closing_fill_cashflow(fill) for fill in matched), 2)
    realised = round(opening_cashflow + closing_cashflow, 2)
    latest_fill_time = max((fill.executed_at for fill in matched if fill.executed_at), default=None)
    effective_at = latest_fill_time.isoformat(timespec="seconds") if latest_fill_time else timestamp
    per_share = abs(closing_cashflow) / (max(abs(trade.quantity), 1) * CONTRACT_MULTIPLIER)
    return ReconciledClose(
        closed_at=effective_at,
        net_closing_cashflow=closing_cashflow,
        realised_pnl=realised,
        exit_credit=round(per_share, 4) if closing_cashflow > 0 else None,
        exit_debit=round(per_share, 4) if closing_cashflow < 0 else None,
    )


def append_note(existing: str, note: str) -> str:
    parts = [part.strip() for part in existing.split(";") if part.strip()]
    if note not in parts:
        parts.append(note)
    return "; ".join(parts)


def append_tag(existing: str, tag: str) -> str:
    parts = [part.strip() for part in existing.split() if part.strip()]
    if tag not in parts:
        parts.append(tag)
    return " ".join(parts)


def trade_with_reconciled_close(trade: JournalTrade, close: ReconciledClose | None, closed_at: str) -> JournalTrade:
    if close is None:
        return replace(
            trade,
            status="CLOSED",
            closed_at=trade.closed_at or closed_at,
            realised_pnl=None,
            realised_pnl_source="UNKNOWN",
            notes=append_note(trade.notes, "closed position disappeared; closing fill not found"),
        )
    base = None
    if trade.max_risk:
        base = trade.max_risk
    elif trade.opening_side == "DEBIT":
        debit = journal_entry_debit_per_share(trade)
        base = debit * max(abs(trade.quantity), 1) * CONTRACT_MULTIPLIER if debit else None
    completed = replace(
        trade,
        status="CLOSED",
        closed_at=close.closed_at,
        exit_credit=close.exit_credit,
        exit_debit=close.exit_debit,
        net_closing_cashflow=close.net_closing_cashflow,
        realised_pnl=close.realised_pnl,
        realised_pnl_source=close.source,
        pnl_pct_of_max=round(close.realised_pnl / base, 4) if base else None,
        winner=close.realised_pnl > 0,
    )
    return replace(completed, premium_capture=premium_capture(completed))


def closing_fill_from_order_leg(order: Any, leg: Any, fill: Any) -> ClosingFill | None:
    action = normalize_order_action(getattr(leg, "action", None))
    if action not in {"sell to close", "buy to close"}:
        return None
    symbol = str(getattr(leg, "symbol", "") or "")
    parsed = parse_option_symbol(symbol)
    if not parsed:
        return None
    try:
        quantity = int(abs(float(getattr(fill, "quantity"))))
        price = float(getattr(fill, "fill_price"))
    except (TypeError, ValueError):
        return None
    return ClosingFill(
        underlying=str(getattr(order, "underlying_symbol", None) or parsed["underlying"]).upper(),
        expiration=parsed["expiration"],
        option_type=parsed["option_type"],
        strike=parsed["strike"],
        action=action,
        quantity=quantity,
        price=price,
        executed_at=getattr(fill, "filled_at", None),
        symbol=symbol,
    )


def closing_fill_from_transaction(transaction: Any) -> ClosingFill | None:
    action = normalize_order_action(getattr(transaction, "action", None))
    if action not in {"sell to close", "buy to close"}:
        return None
    symbol = str(getattr(transaction, "symbol", "") or "")
    parsed = parse_option_symbol(symbol)
    if not parsed:
        return None
    try:
        quantity = int(abs(float(getattr(transaction, "quantity"))))
        price = float(getattr(transaction, "price"))
    except (TypeError, ValueError):
        return None
    return ClosingFill(
        underlying=str(getattr(transaction, "underlying_symbol", None) or parsed["underlying"]).upper(),
        expiration=parsed["expiration"],
        option_type=parsed["option_type"],
        strike=parsed["strike"],
        action=action,
        quantity=quantity,
        price=price,
        executed_at=getattr(transaction, "executed_at", None),
        symbol=symbol,
    )


def closing_fill_search_start(trade: JournalTrade, today: date | None = None) -> date:
    parsed = parse_opened_at(trade.opened_at)
    if parsed:
        return parsed.date() - timedelta(days=1)
    return (today or date.today()) - timedelta(days=30)


def closing_fill_search_end(today: date | None = None) -> date:
    return (today or date.today()) + timedelta(days=1)


async def fetch_recent_closing_fills(
    session: Any,
    account: Any,
    trades: list[JournalTrade],
    debug: bool = False,
    start_date: date | None = None,
    end_date: date | None = None,
) -> list[ClosingFill]:
    if not trades:
        return []
    today = date.today()
    start = start_date or min((closing_fill_search_start(trade, today) for trade in trades), default=today - timedelta(days=30))
    end = end_date or closing_fill_search_end(today)
    fills: list[ClosingFill] = []
    try:
        from tastytrade.order import OrderStatus

        orders = await unwrap_sdk(
            account.get_order_history(
                session,
                per_page=250,
                page_offset=None,
                start_date=start,
                end_date=end,
                statuses=[OrderStatus.FILLED],
                sort="Asc",
            )
        )
        for order in orders:
            for leg in getattr(order, "legs", []) or []:
                for fill in getattr(leg, "fills", []) or []:
                    parsed = closing_fill_from_order_leg(order, leg, fill)
                    if parsed:
                        fills.append(parsed)
    except Exception as exc:
        if debug:
            console.print(f"[yellow]Order fill history unavailable: {type(exc).__name__}: {exc}[/yellow]")
    try:
        transactions = await unwrap_sdk(
            account.get_history(session, per_page=250, page_offset=None, sort="Asc", start_date=start, end_date=end)
        )
        seen = {(fill.symbol, fill.action, fill.quantity, fill.price, fill.executed_at) for fill in fills}
        for transaction in transactions:
            parsed = closing_fill_from_transaction(transaction)
            key = (parsed.symbol, parsed.action, parsed.quantity, parsed.price, parsed.executed_at) if parsed else None
            if parsed and key not in seen:
                fills.append(parsed)
                seen.add(key)
    except Exception as exc:
        if debug:
            console.print(f"[yellow]Transaction fill history unavailable: {type(exc).__name__}: {exc}[/yellow]")
    return fills


def raw_history_value(payload: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if payload.get(key) is not None:
            return payload.get(key)
    return None


def history_order_id(payload: dict[str, Any]) -> str:
    value = raw_history_value(
        payload,
        "order-id",
        "order_id",
        "ext-global-order-number",
        "ext_global_order_number",
        "id",
    )
    if value is not None:
        return str(value)
    symbol = raw_history_value(payload, "symbol", "instrument-symbol", "instrument_symbol") or "UNKNOWN"
    timestamp = raw_history_value(payload, "executed-at", "executed_at", "transaction-date", "transaction_date") or "UNKNOWN"
    action = raw_history_value(payload, "action", "transaction-sub-type", "transaction_sub_type") or "UNKNOWN"
    return f"{symbol}-{timestamp}-{action}"


def history_record_id(payload: dict[str, Any]) -> str:
    value = raw_history_value(payload, "id", "transaction-id", "transaction_id")
    if value is not None:
        return str(value)
    symbol = raw_history_value(payload, "symbol", "instrument-symbol", "instrument_symbol") or "UNKNOWN"
    timestamp = raw_history_value(payload, "executed-at", "executed_at", "transaction-date", "transaction_date") or "UNKNOWN"
    subtype = raw_history_value(payload, "transaction-sub-type", "transaction_sub_type") or "UNKNOWN"
    return f"{symbol}-{timestamp}-{subtype}"


def normalize_history_subtype(value: Any) -> str:
    return str(value or "").strip().lower().replace("_", " ").replace("-", " ")


def history_fill_from_raw(payload: dict[str, Any]) -> ClosingFill | None:
    symbol = str(raw_history_value(payload, "symbol", "instrument-symbol", "instrument_symbol") or "")
    parsed = parse_option_symbol(symbol)
    if not parsed:
        return None
    action = normalize_order_action(raw_history_value(payload, "action", "transaction-sub-type", "transaction_sub_type"))
    if action not in {"sell to open", "buy to open", "sell to close", "buy to close"}:
        return None
    try:
        quantity = int(abs(float(raw_history_value(payload, "quantity"))))
        price = float(raw_history_value(payload, "price"))
    except (TypeError, ValueError):
        return None
    timestamp = raw_history_value(payload, "executed-at", "executed_at", "transaction-date", "transaction_date")
    executed_at = parse_opened_at(str(timestamp)) if timestamp else None
    underlying = raw_history_value(payload, "underlying-symbol", "underlying_symbol", "underlying")
    return ClosingFill(
        underlying=str(underlying or parsed["underlying"]).upper(),
        expiration=parsed["expiration"],
        option_type=parsed["option_type"],
        strike=float(parsed["strike"]),
        action=action,
        quantity=quantity,
        price=price,
        executed_at=executed_at,
        symbol=symbol,
    )


def history_settlement_from_raw(payload: dict[str, Any]) -> HistorySettlement | None:
    symbol = str(raw_history_value(payload, "symbol", "instrument-symbol", "instrument_symbol") or "")
    parsed = parse_option_symbol(symbol)
    if not parsed:
        return None
    subtype = normalize_history_subtype(raw_history_value(payload, "transaction-sub-type", "transaction_sub_type"))
    description = str(raw_history_value(payload, "description") or "").lower()
    if subtype in {"cash settled assignment", "cash settled exercise"}:
        settlement_subtype = subtype
    elif subtype == "expiration" or "due to expiration" in description:
        settlement_subtype = "expiration"
    else:
        return None
    try:
        quantity = int(abs(float(raw_history_value(payload, "quantity"))))
        # Journal P/L is gross of fees, so prefer the gross value; net-value includes the settlement fee.
        raw_net_value = raw_history_value(payload, "value")
        if raw_net_value is None:
            raw_net_value = raw_history_value(payload, "net-value", "net_value")
        if raw_net_value is None and settlement_subtype != "expiration":
            return None
        net_value = round(float(raw_net_value or 0.0), 2)
    except (TypeError, ValueError):
        return None
    timestamp = raw_history_value(payload, "executed-at", "executed_at", "transaction-date", "transaction_date")
    executed_at = parse_opened_at(str(timestamp)) if timestamp else None
    underlying = raw_history_value(payload, "underlying-symbol", "underlying_symbol", "underlying")
    return HistorySettlement(
        record_id=history_record_id(payload),
        underlying=str(underlying or parsed["underlying"]).upper(),
        expiration=parsed["expiration"],
        option_type=parsed["option_type"],
        strike=float(parsed["strike"]),
        quantity=quantity,
        net_value=net_value,
        executed_at=executed_at,
        subtype=settlement_subtype,
    )


def history_settlement_records(records: list[dict[str, Any]]) -> list[HistorySettlement]:
    settlements: list[HistorySettlement] = []
    for record in records:
        raw = record.get("raw", record)
        if not isinstance(raw, dict):
            continue
        settlement = history_settlement_from_raw(raw)
        if settlement:
            settlements.append(settlement)
    return sorted(
        settlements,
        key=lambda item: (item.executed_at or datetime.min.replace(tzinfo=timezone.utc), item.record_id),
    )


def history_order_groups(records: list[dict[str, Any]], actions: set[str]) -> list[HistoryOrderFills]:
    grouped: dict[str, list[ClosingFill]] = {}
    for record in records:
        raw = record.get("raw", record)
        if not isinstance(raw, dict):
            continue
        fill = history_fill_from_raw(raw)
        if fill is None or normalize_order_action(fill.action) not in actions:
            continue
        grouped.setdefault(history_order_id(raw), []).append(fill)
    groups = [
        HistoryOrderFills(
            order_id=order_id,
            executed_at=min((fill.executed_at for fill in fills if fill.executed_at), default=None),
            fills=tuple(sorted(fills, key=lambda fill: (fill.option_type, fill.strike, fill.action))),
        )
        for order_id, fills in grouped.items()
    ]
    return sorted(groups, key=lambda group: (group.executed_at or datetime.min.replace(tzinfo=timezone.utc), group.order_id))


def history_fill_contract_key(fill: ClosingFill) -> tuple[str, date, str, float]:
    return (
        fill.underlying.upper(),
        fill.expiration,
        fill.option_type.lower(),
        round(float(fill.strike), 3),
    )


def history_fill_position_delta(fill: ClosingFill) -> int:
    action = normalize_order_action(fill.action)
    return abs(fill.quantity) if action in {"buy to open", "buy to close"} else -abs(fill.quantity)


def history_fill_cashflow(fill: ClosingFill) -> float:
    sign = 1 if normalize_order_action(fill.action).startswith("sell to") else -1
    return round(sign * abs(fill.quantity) * fill.price * CONTRACT_MULTIPLIER, 2)


def history_group_closes_active_legs(
    active: dict[tuple[str, date, str, float], int],
    group: HistoryOrderFills,
) -> bool:
    closing_fills = [
        fill
        for fill in group.fills
        if normalize_order_action(fill.action) in {"sell to close", "buy to close"}
    ]
    if not closing_fills:
        return False
    remaining = dict(active)
    for fill in closing_fills:
        key = history_fill_contract_key(fill)
        current = remaining.get(key, 0)
        delta = history_fill_position_delta(fill)
        if current == 0 or current * delta >= 0 or abs(delta) > abs(current):
            return False
        remaining[key] = current + delta
    return True


def apply_history_group_to_positions(
    active: dict[tuple[str, date, str, float], int],
    group: HistoryOrderFills,
) -> None:
    for fill in group.fills:
        key = history_fill_contract_key(fill)
        active[key] = active.get(key, 0) + history_fill_position_delta(fill)
        if active[key] == 0:
            del active[key]


def history_calendar_strategy(group: HistoryOrderFills) -> OpenStrategy | None:
    legs = [position_leg_from_open_history_fill(fill) for fill in group.fills]
    if len(legs) != 2:
        return None
    first, second = legs
    if (
        first.underlying.upper() != second.underlying.upper()
        or first.option_type != second.option_type
        or abs(first.strike - second.strike) >= 0.001
        or first.expiration == second.expiration
        or first.quantity != -second.quantity
    ):
        return None
    net_credit = strategy_net_credit(legs)
    quantity = abs(first.quantity)
    option_type = first.option_type
    return OpenStrategy(
        strategy=f"{option_type}-calendar",
        underlying=first.underlying.upper(),
        expiration=max(first.expiration, second.expiration),
        quantity=quantity,
        legs=legs,
        max_loss=round(-net_credit, 2) if net_credit < 0 else None,
        net_credit=net_credit,
        opening_side="DEBIT" if net_credit < 0 else "CREDIT" if net_credit > 0 else "UNKNOWN",
        created_at=group.executed_at,
    )


def merged_history_opening_legs(group: HistoryOrderFills) -> list[PositionLeg]:
    """One leg per contract, summing split fills and using the quantity-weighted open price."""
    merged: dict[tuple[str, date, str, float], tuple[PositionLeg, int, float]] = {}
    for fill in group.fills:
        leg = position_leg_from_open_history_fill(fill)
        key = (leg.underlying.upper(), leg.expiration, leg.option_type, round(leg.strike, 3))
        first, quantity, notional = merged.get(key, (leg, 0, 0.0))
        merged[key] = (first, quantity + leg.quantity, notional + (leg.average_open_price or 0.0) * abs(leg.quantity))
    legs = []
    for first, quantity, notional in merged.values():
        if quantity:
            legs.append(first.model_copy(update={"quantity": quantity, "average_open_price": round(notional / abs(quantity), 4)}))
    return legs


def butterfly_expiry_pnl_range(legs: list[PositionLeg], net_credit: float) -> tuple[float, float]:
    """Worst and best expiry P/L in dollars; a three-strike payoff is linear between strikes."""
    strikes = sorted(leg.strike for leg in legs)
    prices = [0.0, *strikes, strikes[-1] * 2]

    def pnl_at(price: float) -> float:
        intrinsic = sum(
            leg.quantity
            * (max(price - leg.strike, 0.0) if leg.option_type == "call" else max(leg.strike - price, 0.0))
            for leg in legs
        )
        return intrinsic * CONTRACT_MULTIPLIER + net_credit

    values = [pnl_at(price) for price in prices]
    return min(values), max(values)


def history_debit_spread_strategy(group: HistoryOrderFills) -> OpenStrategy | None:
    """Classify a call or put debit vertical opened in one order (long the more expensive strike)."""
    legs = merged_history_opening_legs(group)
    if len(legs) != 2 or any(leg.average_open_price is None for leg in legs):
        return None
    if len({leg.underlying for leg in legs}) != 1 or len({leg.expiration for leg in legs}) != 1:
        return None
    if len({leg.option_type for leg in legs}) != 1 or legs[0].option_type not in {"call", "put"}:
        return None
    long = next((leg for leg in legs if leg.quantity > 0), None)
    short = next((leg for leg in legs if leg.quantity < 0), None)
    if long is None or short is None or long.quantity != -short.quantity:
        return None
    option_type = long.option_type
    if (option_type == "call" and not long.strike < short.strike) or (option_type == "put" and not long.strike > short.strike):
        return None
    net_credit = strategy_net_credit(legs)
    if net_credit >= 0:
        return None
    quantity = long.quantity
    debit = -net_credit
    width_value = abs(long.strike - short.strike) * CONTRACT_MULTIPLIER * quantity
    return OpenStrategy(
        strategy=f"{option_type}-debit-spread",
        underlying=long.underlying.upper(),
        expiration=long.expiration,
        quantity=quantity,
        legs=sorted(legs, key=lambda leg: leg.strike),
        max_loss=round(debit, 2),
        max_profit=round(max(width_value - debit, 0.0), 2),
        net_credit=net_credit,
        opening_side="DEBIT",
        created_at=group.executed_at,
    )


def history_butterfly_strategy(group: HistoryOrderFills) -> OpenStrategy | None:
    """Classify a long call/put butterfly opened in one order, including broken-wing (uneven) butterflies."""
    legs = sorted(merged_history_opening_legs(group), key=lambda leg: leg.strike)
    if len(legs) != 3 or any(leg.average_open_price is None for leg in legs):
        return None
    if len({leg.underlying for leg in legs}) != 1 or len({leg.expiration for leg in legs}) != 1:
        return None
    option_types = {leg.option_type for leg in legs}
    if len(option_types) != 1 or next(iter(option_types)) not in {"call", "put"}:
        return None
    lower, middle, upper = legs
    quantity = lower.quantity
    if quantity <= 0 or (middle.quantity, upper.quantity) != (-2 * quantity, quantity):
        return None
    net_credit = strategy_net_credit(legs)
    worst, best = butterfly_expiry_pnl_range(legs, net_credit)
    option_type = lower.option_type
    symmetric = math.isclose(middle.strike - lower.strike, upper.strike - middle.strike)
    return OpenStrategy(
        strategy=f"long-{option_type}-butterfly" if symmetric else f"{option_type}-broken-wing-butterfly",
        underlying=lower.underlying.upper(),
        expiration=lower.expiration,
        quantity=quantity,
        legs=legs,
        max_loss=round(max(-worst, 0.0), 2),
        max_profit=round(max(best, 0.0), 2),
        net_credit=net_credit,
        opening_side="DEBIT" if net_credit < 0 else "CREDIT" if net_credit > 0 else "UNKNOWN",
        created_at=group.executed_at,
    )


def history_initial_strategy(group: HistoryOrderFills) -> OpenStrategy | None:
    strategy = history_strategy_from_open_group(group)
    if strategy is not None and strategy.strategy in OTHER_TRADES_HISTORY_STRATEGIES:
        return strategy
    return history_calendar_strategy(group)


def history_close_time_key(value: datetime | str | None) -> str | None:
    parsed = value if isinstance(value, datetime) else parse_opened_at(value or "")
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


def history_lifecycle_all_open_legs(groups: list[HistoryOrderFills]) -> list[PositionLeg]:
    representatives: dict[tuple[str, date, str, float, int], PositionLeg] = {}
    for group in groups:
        for fill in group.fills:
            if normalize_order_action(fill.action) not in {"sell to open", "buy to open"}:
                continue
            leg = position_leg_from_open_history_fill(fill)
            key = (*history_fill_contract_key(fill), 1 if leg.quantity > 0 else -1)
            representatives.setdefault(key, leg)
    return list(representatives.values())


def history_lifecycle_strikes(strategy: OpenStrategy) -> str:
    if not strategy.strategy.endswith("-calendar"):
        return strategy_strikes(strategy)
    legs = sorted(strategy.legs, key=lambda leg: leg.expiration)
    option_code = legs[0].option_type[:1].upper()
    expirations = " → ".join(leg.expiration.strftime("%d %b") for leg in legs)
    return f"{legs[0].strike:g}{option_code} {expirations}"


def journal_trade_from_other_multi_order_history(
    strategy: OpenStrategy,
    source_account: str | None,
    groups: list[HistoryOrderFills],
) -> JournalTrade:
    opened_at = groups[0].executed_at
    if opened_at is None:
        raise ValueError("history lifecycle has no opening timestamp")
    close_times = [
        history_close_time_key(group.executed_at)
        for group in groups[1:]
        if any(normalize_order_action(fill.action) in {"sell to close", "buy to close"} for fill in group.fills)
    ]
    close_times = [value for value in close_times if value is not None]
    if not close_times:
        raise ValueError("history lifecycle has no closing timestamp")
    closed_at = close_times[-1]
    initial_cashflow = round(sum(history_fill_cashflow(fill) for fill in groups[0].fills), 2)
    lifecycle_cashflow = round(sum(history_fill_cashflow(fill) for group in groups for fill in group.fills), 2)
    later_cashflow = round(lifecycle_cashflow - initial_cashflow, 2)
    contracts = max(abs(strategy.quantity), 1)
    entry_credit = round(initial_cashflow / (contracts * CONTRACT_MULTIPLIER), 4) if initial_cashflow > 0 else None
    entry_debit = round(-initial_cashflow / (contracts * CONTRACT_MULTIPLIER), 4) if initial_cashflow < 0 else None
    max_risk = (
        strategy.max_loss
        if strategy.strategy.endswith("-calendar")
        else strategy_width_risk(strategy, max(initial_cashflow, 0.0))
    )
    all_open_legs = history_lifecycle_all_open_legs(groups)
    order_ids = "+".join(group.order_id for group in groups)
    raw_id = "|".join(
        [source_account or "default", "other-multi-order-history", order_ids, strategy.underlying]
    )
    notes = (
        f"{strategy.underlying} history lifecycle; orders {order_ids}; "
        f"{OTHER_HISTORY_COMPONENT_TIMES_NOTE} {','.join(close_times)}"
    )
    return JournalTrade(
        trade_id=re.sub(r"[^A-Z0-9a-z_.:-]+", "-", raw_id)[:160],
        opened_at=opened_at.isoformat(timespec="seconds"),
        closed_at=closed_at,
        symbol=strategy.underlying,
        strategy_type=history_strategy_type(strategy),
        expiration=strategy.expiration.isoformat(),
        dte_at_entry=max((strategy.expiration - opened_at.date()).days, 0),
        quantity=strategy.quantity,
        strikes=history_lifecycle_strikes(strategy),
        entry_credit=entry_credit,
        entry_debit=entry_debit,
        exit_credit=round(later_cashflow / (contracts * CONTRACT_MULTIPLIER), 4) if later_cashflow > 0 else None,
        exit_debit=round(-later_cashflow / (contracts * CONTRACT_MULTIPLIER), 4) if later_cashflow < 0 else None,
        net_opening_cashflow=initial_cashflow,
        net_closing_cashflow=later_cashflow,
        max_risk=max_risk,
        max_profit=strategy.max_profit,
        realised_pnl=lifecycle_cashflow,
        realised_pnl_source="FILL_RECONCILED",
        pnl_pct_of_max=round(lifecycle_cashflow / max_risk, 4) if max_risk not in {None, 0} else None,
        winner=lifecycle_cashflow > 0,
        status="CLOSED",
        opening_side=strategy.opening_side,
        premium_capture=(round(lifecycle_cashflow / initial_cashflow, 4) if initial_cashflow > 0 else None),
        notes=notes,
        tags=f"[OTHER-TRADES] [HISTORY-BACKFILL] {OTHER_HISTORY_LIFECYCLE_TAG}",
        source_account=source_account,
        legs_json=legs_payload(all_open_legs),
    )


def other_multi_order_history_lifecycles(
    records: list[dict[str, Any]],
    source_account: str | None,
) -> tuple[list[JournalTrade], set[str]]:
    all_actions = {"sell to open", "buy to open", "sell to close", "buy to close"}
    groups = history_order_groups(records, all_actions)
    opening_groups = [
        group
        for group in groups
        if group.fills
        and len({fill.underlying.upper() for fill in group.fills}) == 1
        and not index_zero_dte_open_group(group)
        and all(normalize_order_action(fill.action) in {"sell to open", "buy to open"} for fill in group.fills)
    ]
    consumed: set[str] = set()
    lifecycles: list[JournalTrade] = []
    for opening_group in opening_groups:
        if opening_group.order_id in consumed or opening_group.executed_at is None:
            continue
        strategy = history_initial_strategy(opening_group)
        if strategy is None:
            continue
        active: dict[tuple[str, date, str, float], int] = {}
        apply_history_group_to_positions(active, opening_group)
        matched_groups = [opening_group]
        has_roll = False
        for group in groups:
            if (
                group.order_id == opening_group.order_id
                or group.order_id in consumed
                or group.executed_at is None
                or group.executed_at < opening_group.executed_at
                or not group.fills
                or group.fills[0].underlying.upper() != strategy.underlying.upper()
                or not history_group_closes_active_legs(active, group)
            ):
                continue
            has_roll = has_roll or any(
                normalize_order_action(fill.action) in {"sell to open", "buy to open"}
                for fill in group.fills
            )
            apply_history_group_to_positions(active, group)
            matched_groups.append(group)
            if not active:
                break
        multi_expiration = len({leg.expiration for leg in strategy.legs}) > 1
        if active or (not has_roll and not multi_expiration):
            continue
        lifecycles.append(
            journal_trade_from_other_multi_order_history(strategy, source_account, matched_groups)
        )
        consumed.update(group.order_id for group in matched_groups)
    return lifecycles, consumed


def index_zero_dte_open_group(group: HistoryOrderFills) -> bool:
    if not group.fills or group.executed_at is None:
        return False
    opened_on = group.executed_at.date()
    return all(
        fill.underlying.upper() in INDEX_0DTE_HISTORY_ROOTS
        and fill.expiration == opened_on
        and normalize_order_action(fill.action) in {"sell to open", "buy to open"}
        for fill in group.fills
    )


def other_trade_history_open_group(group: HistoryOrderFills) -> bool:
    if not group.fills or group.executed_at is None:
        return False
    roots = {fill.underlying.upper() for fill in group.fills}
    expirations = {fill.expiration for fill in group.fills}
    return (
        len(roots) == 1
        and len(expirations) == 1
        # Same-day SPX/RUT orders belong to the index 0DTE importer; multi-day SPX/RUT trades are imported here.
        and not index_zero_dte_open_group(group)
        and all(
            normalize_order_action(fill.action) in {"sell to open", "buy to open"}
            for fill in group.fills
        )
    )


def position_leg_from_open_history_fill(fill: ClosingFill) -> PositionLeg:
    action = normalize_order_action(fill.action)
    quantity = -abs(fill.quantity) if action == "sell to open" else abs(fill.quantity)
    return PositionLeg(
        symbol=fill.symbol or "",
        underlying=fill.underlying.upper(),
        expiration=fill.expiration,
        option_type=fill.option_type,
        strike=fill.strike,
        quantity=quantity,
        average_open_price=fill.price,
    )


def combined_history_opening_legs(groups: list[HistoryOrderFills]) -> list[PositionLeg]:
    quantities: dict[tuple[str, date, str, float], int] = {}
    representatives: dict[tuple[str, date, str, float], PositionLeg] = {}
    for group in groups:
        for fill in group.fills:
            leg = position_leg_from_open_history_fill(fill)
            key = (leg.underlying.upper(), leg.expiration, leg.option_type, leg.strike)
            quantities[key] = quantities.get(key, 0) + leg.quantity
            representatives.setdefault(key, leg)
    return [
        representatives[key].model_copy(update={"quantity": quantity})
        for key, quantity in quantities.items()
        if quantity
    ]


def history_strategy_from_open_group(group: HistoryOrderFills) -> OpenStrategy | None:
    strategies = group_open_strategies(
        [position_leg_from_open_history_fill(fill) for fill in group.fills]
    )
    if len(strategies) == 1 and strategies[0].strategy != "unknown-complex":
        return strategies[0]
    return (
        history_butterfly_strategy(group)
        or history_debit_spread_strategy(group)
        or (strategies[0] if len(strategies) == 1 else None)
    )


def combine_multi_order_butterfly_open_groups(
    groups: list[HistoryOrderFills],
    close_groups: list[HistoryOrderFills],
) -> list[HistoryOrderFills]:
    """Merge an opening order with one later opening order when together they form a butterfly.

    Covers a butterfly built in stages, such as a credit spread later turned into a fly. The merge is
    skipped if any of the first order's contracts were closed in between, because then they are
    separate trades.
    """
    combined: list[HistoryOrderFills] = []
    used: set[int] = set()
    for index, group in enumerate(groups):
        if index in used:
            continue
        if group.executed_at is None or history_butterfly_strategy(group) is not None:
            combined.append(group)
            continue
        first_keys = {history_fill_contract_key(fill) for fill in group.fills}
        matches: list[tuple[int, HistoryOrderFills]] = []
        for candidate_index, candidate in enumerate(groups[index + 1 :], start=index + 1):
            if candidate_index in used or candidate.executed_at is None or candidate.executed_at < group.executed_at:
                continue
            merged_group = HistoryOrderFills(
                order_id=f"{group.order_id}+{candidate.order_id}",
                executed_at=group.executed_at,
                fills=(*group.fills, *candidate.fills),
            )
            if history_butterfly_strategy(merged_group) is None:
                continue
            closed_in_between = any(
                close.executed_at is not None
                and group.executed_at <= close.executed_at < candidate.executed_at
                and any(history_fill_contract_key(fill) in first_keys for fill in close.fills)
                for close in close_groups
            )
            if not closed_in_between:
                matches.append((candidate_index, merged_group))
        if len(matches) == 1:
            candidate_index, merged_group = matches[0]
            used.add(candidate_index)
            combined.append(merged_group)
        else:
            combined.append(group)
    return sorted(
        combined,
        key=lambda group: (
            group.executed_at or datetime.min.replace(tzinfo=timezone.utc),
            group.order_id,
        ),
    )


def combine_split_iron_condor_open_groups(
    groups: list[HistoryOrderFills],
) -> list[HistoryOrderFills]:
    combined: list[HistoryOrderFills] = []
    used: set[int] = set()
    for index, group in enumerate(groups):
        if index in used:
            continue
        strategy = history_strategy_from_open_group(group)
        if strategy is None or strategy.strategy not in {"put-credit-spread", "call-credit-spread"}:
            combined.append(group)
            continue
        matches: list[tuple[int, HistoryOrderFills]] = []
        for candidate_index, candidate in enumerate(groups[index + 1 :], start=index + 1):
            if candidate_index in used or group.executed_at is None or candidate.executed_at is None:
                continue
            gap = (candidate.executed_at - group.executed_at).total_seconds()
            if gap < 0 or gap > OTHER_HISTORY_SPLIT_ORDER_MAX_SECONDS:
                continue
            candidate_strategy = history_strategy_from_open_group(candidate)
            if candidate_strategy is None:
                continue
            if {
                strategy.strategy,
                candidate_strategy.strategy,
            } != {"put-credit-spread", "call-credit-spread"}:
                continue
            if (
                candidate_strategy.underlying != strategy.underlying
                or candidate_strategy.expiration != strategy.expiration
                or candidate_strategy.quantity != strategy.quantity
            ):
                continue
            merged_fills = tuple(
                sorted(
                    (*group.fills, *candidate.fills),
                    key=lambda fill: (fill.option_type, fill.strike, fill.action),
                )
            )
            merged_group = HistoryOrderFills(
                order_id=f"{group.order_id}+{candidate.order_id}",
                executed_at=min(group.executed_at, candidate.executed_at),
                fills=merged_fills,
            )
            merged_strategy = history_strategy_from_open_group(merged_group)
            if merged_strategy is not None and merged_strategy.strategy == "iron-condor":
                matches.append((candidate_index, merged_group))
        if len(matches) == 1:
            candidate_index, merged_group = matches[0]
            used.add(candidate_index)
            combined.append(merged_group)
        else:
            combined.append(group)
    return sorted(
        combined,
        key=lambda group: (
            group.executed_at or datetime.min.replace(tzinfo=timezone.utc),
            group.order_id,
        ),
    )


def history_butterfly_adjustment(
    opening_group: HistoryOrderFills,
    strategy: OpenStrategy,
    opening_groups: list[HistoryOrderFills],
) -> HistoryOrderFills | None:
    if strategy.strategy not in {"put-credit-spread", "call-credit-spread"}:
        return None
    if opening_group.executed_at is None:
        return None
    for candidate in opening_groups:
        if candidate.order_id == opening_group.order_id or candidate.executed_at is None:
            continue
        if candidate.executed_at < opening_group.executed_at:
            continue
        combined = combined_history_opening_legs([opening_group, candidate])
        if len(combined) != 3:
            continue
        combined.sort(key=lambda leg: leg.strike)
        first, middle, last = combined
        if (
            first.underlying.upper() not in zero_dte_symbol_aliases(strategy.underlying)
            or first.expiration != strategy.expiration
            or first.option_type != strategy.legs[0].option_type
            or middle.underlying.upper() != first.underlying.upper()
            or last.underlying.upper() != first.underlying.upper()
            or middle.expiration != first.expiration
            or last.expiration != first.expiration
            or middle.option_type != first.option_type
            or last.option_type != first.option_type
            or not first.strike < middle.strike < last.strike
            or abs((middle.strike - first.strike) - (last.strike - middle.strike)) >= 0.001
        ):
            continue
        quantity = first.quantity
        if quantity > 0 and middle.quantity == -2 * quantity and last.quantity == quantity:
            return candidate
    return None


def history_close_group_for_strategy(
    strategy: OpenStrategy,
    close_groups: list[HistoryOrderFills],
    opened_at: datetime,
    used_close_order_ids: set[str],
    opening_cashflow: float | None = None,
) -> tuple[str, ReconciledClose] | None:
    for group in close_groups:
        if group.order_id in used_close_order_ids:
            continue
        if group.executed_at is None or group.executed_at < opened_at:
            continue
        used: set[int] = set()
        matched: list[ClosingFill] = []
        for leg in strategy.legs:
            needed = abs(leg.quantity)
            closed_qty = 0
            for idx, fill in enumerate(group.fills):
                if idx in used or not fill_matches_leg(fill, leg, opened_at):
                    continue
                used.add(idx)
                matched.append(fill)
                closed_qty += abs(fill.quantity)
                if closed_qty >= needed:
                    break
            if closed_qty < needed:
                break
        else:
            effective_opening_cashflow = (
                strategy_net_credit(strategy.legs) if opening_cashflow is None else opening_cashflow
            )
            closing_cashflow = round(sum(closing_fill_cashflow(fill) for fill in matched), 2)
            realised = round(effective_opening_cashflow + closing_cashflow, 2)
            per_share = abs(closing_cashflow) / (max(abs(strategy.quantity), 1) * CONTRACT_MULTIPLIER)
            return (
                group.order_id,
                ReconciledClose(
                    closed_at=group.executed_at.isoformat(timespec="seconds"),
                    net_closing_cashflow=closing_cashflow,
                    realised_pnl=realised,
                    exit_credit=round(per_share, 4) if closing_cashflow > 0 else None,
                    exit_debit=round(per_share, 4) if closing_cashflow < 0 else None,
                ),
            )
    return None


def history_close_groups_for_strategy(
    strategy: OpenStrategy,
    close_groups: list[HistoryOrderFills],
    opened_at: datetime,
    used_close_order_ids: set[str],
) -> tuple[str, ReconciledClose, set[str]] | None:
    used_fills: set[tuple[int, int]] = set()
    matched: list[ClosingFill] = []
    matched_order_ids: set[str] = set()
    for leg in strategy.legs:
        needed = abs(leg.quantity)
        closed_qty = 0
        for group_index, group in enumerate(close_groups):
            if group.order_id in used_close_order_ids:
                continue
            if group.executed_at is None or group.executed_at < opened_at:
                continue
            for fill_index, fill in enumerate(group.fills):
                key = (group_index, fill_index)
                if key in used_fills or not fill_matches_leg(fill, leg, opened_at):
                    continue
                used_fills.add(key)
                matched.append(fill)
                matched_order_ids.add(group.order_id)
                closed_qty += abs(fill.quantity)
                if closed_qty >= needed:
                    break
            if closed_qty >= needed:
                break
        if closed_qty < needed:
            return None
    opening_cashflow = strategy_net_credit(strategy.legs)
    closing_cashflow = round(sum(closing_fill_cashflow(fill) for fill in matched), 2)
    realised = round(opening_cashflow + closing_cashflow, 2)
    latest_time = max((fill.executed_at for fill in matched if fill.executed_at), default=None)
    effective_closed_at = latest_time.isoformat(timespec="seconds") if latest_time else strategy.expiration.isoformat()
    per_share = abs(closing_cashflow) / (max(abs(strategy.quantity), 1) * CONTRACT_MULTIPLIER)
    close_order_id = "+".join(sorted(matched_order_ids))
    return (
        close_order_id,
        ReconciledClose(
            closed_at=effective_closed_at,
            net_closing_cashflow=closing_cashflow,
            realised_pnl=realised,
            exit_credit=round(per_share, 4) if closing_cashflow > 0 else None,
            exit_debit=round(per_share, 4) if closing_cashflow < 0 else None,
        ),
        matched_order_ids,
    )


def history_settlement_matches_leg(settlement: HistorySettlement, leg: PositionLeg, opened_at: datetime) -> bool:
    if settlement.record_id == "":
        return False
    if settlement.executed_at is None or settlement.executed_at < opened_at:
        return False
    if settlement.underlying.upper() not in zero_dte_symbol_aliases(leg.underlying):
        return False
    if settlement.expiration != leg.expiration:
        return False
    if settlement.option_type != leg.option_type:
        return False
    if abs(settlement.strike - leg.strike) >= 0.001:
        return False
    if settlement.subtype == "cash settled assignment":
        return leg.quantity < 0
    if settlement.subtype == "cash settled exercise":
        return leg.quantity > 0
    return settlement.subtype == "expiration"


def history_settlement_close_for_strategy(
    strategy: OpenStrategy,
    settlements: list[HistorySettlement],
    opened_at: datetime,
    used_settlement_ids: set[str],
    opening_cashflow: float | None = None,
) -> tuple[str, ReconciledClose, set[str]] | None:
    used: set[str] = set()
    matched: list[HistorySettlement] = []
    for leg in strategy.legs:
        needed = abs(leg.quantity)
        closed_qty = 0
        for settlement in settlements:
            if settlement.record_id in used_settlement_ids or settlement.record_id in used:
                continue
            if not history_settlement_matches_leg(settlement, leg, opened_at):
                continue
            used.add(settlement.record_id)
            matched.append(settlement)
            closed_qty += abs(settlement.quantity)
            if closed_qty >= needed:
                break
        if closed_qty < needed:
            return None
    effective_opening_cashflow = (
        strategy_net_credit(strategy.legs) if opening_cashflow is None else opening_cashflow
    )
    closing_cashflow = round(sum(settlement.net_value for settlement in matched), 2)
    realised = round(effective_opening_cashflow + closing_cashflow, 2)
    latest_time = max((settlement.executed_at for settlement in matched if settlement.executed_at), default=None)
    effective_closed_at = latest_time.isoformat(timespec="seconds") if latest_time else strategy.expiration.isoformat()
    per_share = abs(closing_cashflow) / (max(abs(strategy.quantity), 1) * CONTRACT_MULTIPLIER)
    source = "CASH_SETTLED" if any(settlement.subtype.startswith("cash settled") for settlement in matched) else "EXPIRED"
    close_id_prefix = "cash-settlement" if source == "CASH_SETTLED" else "expiration"
    close_id = f"{close_id_prefix}-{'-'.join(sorted(used))}"[:160]
    return (
        close_id,
        ReconciledClose(
            closed_at=effective_closed_at,
            net_closing_cashflow=closing_cashflow,
            realised_pnl=realised,
            exit_credit=round(per_share, 4) if closing_cashflow > 0 else None,
            exit_debit=round(per_share, 4) if closing_cashflow < 0 else None,
            source=source,
        ),
        used,
    )


def history_index_0dte_trade_id(source_account: str | None, open_order_id: str, strategy: OpenStrategy) -> str:
    raw = "|".join(
        [
            source_account or "default",
            "index-0dte-history",
            open_order_id,
            strategy.underlying,
            strategy.strategy,
            strategy.expiration.isoformat(),
            strategy_strikes(strategy),
            str(strategy.quantity),
        ]
    )
    return re.sub(r"[^A-Z0-9a-z_.:-]+", "-", raw)[:160]


def history_other_trade_id(source_account: str | None, open_order_id: str, strategy: OpenStrategy) -> str:
    raw = "|".join(
        [
            source_account or "default",
            "other-trade-history",
            open_order_id,
            strategy.underlying,
            strategy.strategy,
            strategy.expiration.isoformat(),
            strategy_strikes(strategy),
            str(strategy.quantity),
        ]
    )
    return re.sub(r"[^A-Z0-9a-z_.:-]+", "-", raw)[:160]


def same_history_trade_structure(left: JournalTrade, right: JournalTrade) -> bool:
    # Live sync records structures it cannot classify (e.g. an open debit spread) as unknown-complex;
    # the same legs imported later from history are the same trade, not a new one.
    return (
        left.expiration == right.expiration
        and (
            left.strategy_type == right.strategy_type
            or "unknown-complex" in {left.strategy_type, right.strategy_type}
            # Live sync labels an iron fly as an iron condor; history import labels it iron-fly.
            or {left.strategy_type, right.strategy_type} == {"iron-condor", "iron-fly"}
        )
        and left.strikes == right.strikes
        and abs(left.quantity) == abs(right.quantity)
        and right.symbol.upper() in zero_dte_symbol_aliases(left.symbol)
        and (
            left.source_account is None
            or right.source_account is None
            or left.source_account == right.source_account
        )
    )


def exact_closed_trade_signature(trade: JournalTrade) -> tuple[str, str, str, int, str, str | None, str, float] | None:
    closed_at = parse_opened_at(trade.closed_at or "")
    if closed_at is None or trade.realised_pnl is None:
        return None
    if closed_at.tzinfo is not None:
        closed_at = closed_at.astimezone(timezone.utc)
    return (
        zero_dte_display_symbol(trade.symbol),
        trade.strategy_type,
        trade.expiration,
        abs(trade.quantity),
        trade.strikes,
        trade.source_account,
        closed_at.isoformat(timespec="seconds"),
        round(float(trade.realised_pnl), 2),
    )


def equivalent_history_trade_exists(trade: JournalTrade, existing: list[JournalTrade]) -> bool:
    return equivalent_history_trade(trade, existing) is not None


def equivalent_history_trade(trade: JournalTrade, existing: list[JournalTrade]) -> JournalTrade | None:
    opened_on = journal_date(trade.opened_at)
    close_signature = exact_closed_trade_signature(trade)
    for row in existing:
        if row.trade_id == trade.trade_id:
            return row
        if not same_history_trade_structure(trade, row):
            continue
        if close_signature is not None and exact_closed_trade_signature(row) == close_signature:
            return row
        if journal_date(row.opened_at) != opened_on:
            continue
        if row.realised_pnl is not None and trade.realised_pnl is not None and round(row.realised_pnl, 2) != round(trade.realised_pnl, 2):
            continue
        return row
    return None


def journal_trade_from_index_0dte_history(
    strategy: OpenStrategy,
    source_account: str | None,
    open_order_id: str,
    close_order_id: str,
    opened_at: datetime,
    close: ReconciledClose,
    lifecycle_opening_cashflow: float | None = None,
    butterfly_adjustment: HistoryOrderFills | None = None,
) -> JournalTrade:
    entry_credit_dollars = strategy_entry_credit(strategy)
    entry_debit_dollars = strategy_entry_debit(strategy)
    entry_credit = (
        round(entry_credit_dollars / (max(abs(strategy.quantity), 1) * CONTRACT_MULTIPLIER), 4)
        if entry_credit_dollars is not None
        else None
    )
    entry_debit = (
        round(entry_debit_dollars / (max(abs(strategy.quantity), 1) * CONTRACT_MULTIPLIER), 4)
        if entry_debit_dollars is not None
        else None
    )
    net_opening_cashflow = (
        strategy_net_credit(strategy.legs)
        if lifecycle_opening_cashflow is None
        else lifecycle_opening_cashflow
    )
    if strategy.strategy.endswith("debit-spread"):
        max_risk, max_profit = strategy.max_loss, strategy.max_profit
    else:
        max_risk = strategy_width_risk(strategy, entry_credit_dollars)
        max_profit = entry_credit_dollars
    notes = f"{strategy.underlying} 0DTE history backfill; open order {open_order_id}; close order {close_order_id}"
    tags = f"[{strategy.underlying}-0DTE] [INDEX-0DTE] [HISTORY-BACKFILL]"
    if butterfly_adjustment:
        butterfly_legs = list(strategy.legs) + [
            position_leg_from_open_history_fill(fill) for fill in butterfly_adjustment.fills
        ]
        collapsed: dict[tuple[str, date, str, float], int] = {}
        for leg in butterfly_legs:
            key = (leg.underlying, leg.expiration, leg.option_type, leg.strike)
            collapsed[key] = collapsed.get(key, 0) + leg.quantity
        strikes = sorted(key[3] for key, quantity in collapsed.items() if quantity)
        if len(strikes) == 3 and net_opening_cashflow < 0:
            width = min(strikes[1] - strikes[0], strikes[2] - strikes[1])
            debit = abs(net_opening_cashflow)
            max_risk = round(debit, 2)
            max_profit = round(width * CONTRACT_MULTIPLIER * abs(strategy.quantity) - debit, 2)
        butterfly_strikes = "/".join(format_strike(strike) for strike in strikes)
        notes = append_note(
            notes,
            f"adjusted to {butterfly_strikes}{strategy.legs[0].option_type[:1].upper()} butterfly via order {butterfly_adjustment.order_id}; expired",
        )
        tags = append_tag(tags, "[BUTTERFLY-ADJUSTED]")
    premium_capture_value = (
        round(close.realised_pnl / entry_credit_dollars, 4)
        if entry_credit_dollars not in {None, 0}
        else None
    )
    return JournalTrade(
        trade_id=history_index_0dte_trade_id(source_account, open_order_id, strategy),
        opened_at=opened_at.isoformat(timespec="seconds"),
        closed_at=close.closed_at,
        symbol=strategy.underlying,
        strategy_type=history_strategy_type(strategy),
        expiration=strategy.expiration.isoformat(),
        dte_at_entry=0,
        quantity=strategy.quantity,
        strikes=strategy_strikes(strategy),
        entry_credit=entry_credit,
        exit_debit=close.exit_debit,
        max_risk=max_risk,
        realised_pnl=close.realised_pnl,
        pnl_pct_of_max=round(close.realised_pnl / max_risk, 4) if max_risk not in {None, 0} else None,
        winner=close.realised_pnl > 0,
        status="CLOSED",
        notes=notes,
        tags=tags,
        source_account=source_account,
        entry_debit=entry_debit,
        exit_credit=close.exit_credit,
        net_opening_cashflow=net_opening_cashflow,
        net_closing_cashflow=close.net_closing_cashflow,
        realised_pnl_source=close.source,
        legs_json=journal_leg_payload(strategy),
        opening_side=strategy.opening_side,
        max_profit=max_profit,
        premium_capture=premium_capture_value,
    )


def journal_trade_from_other_history(
    strategy: OpenStrategy,
    source_account: str | None,
    open_order_id: str,
    close_order_id: str,
    opened_at: datetime,
    close: ReconciledClose,
) -> JournalTrade:
    entry_credit_dollars = strategy_entry_credit(strategy)
    entry_debit_dollars = strategy_entry_debit(strategy)
    contracts = max(abs(strategy.quantity), 1)
    entry_credit = (
        round(entry_credit_dollars / (contracts * CONTRACT_MULTIPLIER), 4)
        if entry_credit_dollars is not None
        else None
    )
    entry_debit = (
        round(entry_debit_dollars / (contracts * CONTRACT_MULTIPLIER), 4)
        if entry_debit_dollars is not None
        else None
    )
    # Debit spreads and butterflies carry their own payoff-based risk and profit.
    payoff_defined = strategy.strategy.endswith(("butterfly", "debit-spread"))
    max_risk = strategy.max_loss if payoff_defined else strategy_width_risk(strategy, entry_credit_dollars)
    premium_capture_value = (
        round(close.realised_pnl / entry_credit_dollars, 4)
        if entry_credit_dollars not in {None, 0}
        else None
    )
    dte = max((strategy.expiration - opened_at.date()).days, 0)
    return JournalTrade(
        trade_id=history_other_trade_id(source_account, open_order_id, strategy),
        opened_at=opened_at.isoformat(timespec="seconds"),
        closed_at=close.closed_at,
        symbol=strategy.underlying,
        strategy_type=history_strategy_type(strategy),
        expiration=strategy.expiration.isoformat(),
        dte_at_entry=dte,
        quantity=strategy.quantity,
        strikes=strategy_strikes(strategy),
        entry_credit=entry_credit,
        exit_debit=close.exit_debit,
        max_risk=max_risk,
        realised_pnl=close.realised_pnl,
        pnl_pct_of_max=round(close.realised_pnl / max_risk, 4) if max_risk not in {None, 0} else None,
        winner=close.realised_pnl > 0,
        status="EXPIRED" if close.source == "EXPIRED" else "CLOSED",
        notes=(
            f"{strategy.underlying} history backfill; open order {open_order_id}; "
            f"close order {close_order_id}"
        ),
        tags="[OTHER-TRADES] [HISTORY-BACKFILL]",
        source_account=source_account,
        entry_debit=entry_debit,
        exit_credit=close.exit_credit,
        net_opening_cashflow=strategy_net_credit(strategy.legs),
        net_closing_cashflow=close.net_closing_cashflow,
        realised_pnl_source=close.source,
        legs_json=journal_leg_payload(strategy),
        opening_side=strategy.opening_side,
        max_profit=strategy.max_profit if payoff_defined else entry_credit_dollars,
        premium_capture=premium_capture_value,
    )


def index_0dte_history_trades_from_records(
    records: list[dict[str, Any]],
    source_account: str | None,
    existing: list[JournalTrade],
) -> tuple[list[JournalTrade], int]:
    open_groups = [group for group in history_order_groups(records, {"sell to open", "buy to open"}) if index_zero_dte_open_group(group)]
    close_groups = history_order_groups(records, {"sell to close", "buy to close"})
    settlements = history_settlement_records(records)
    used_close_order_ids: set[str] = set()
    used_settlement_ids: set[str] = set()
    trades: list[JournalTrade] = []
    skipped = 0
    credit_strategies = {"put-credit-spread", "call-credit-spread", "iron-condor"}

    def credit_strategy(group: HistoryOrderFills) -> OpenStrategy | None:
        strategies = group_open_strategies([position_leg_from_open_history_fill(fill) for fill in group.fills])
        return strategies[0] if len(strategies) == 1 and strategies[0].strategy in credit_strategies else None

    # An order that turns a credit spread into a butterfly is often itself a debit spread; it belongs to
    # that spread's lifecycle and must not also be imported as a trade of its own.
    adjustment_order_ids = {
        adjustment.order_id
        for group in open_groups
        if (spread := credit_strategy(group)) is not None
        and (adjustment := history_butterfly_adjustment(group, spread, open_groups)) is not None
    }
    for group in open_groups:
        opened_at = group.executed_at
        if opened_at is None or group.order_id in adjustment_order_ids:
            skipped += 1
            continue
        strategy = credit_strategy(group) or history_debit_spread_strategy(group)
        if strategy is None:
            skipped += 1
            continue
        butterfly_adjustment = history_butterfly_adjustment(group, strategy, open_groups)
        lifecycle_strategy = strategy
        lifecycle_opening_cashflow = strategy_net_credit(strategy.legs)
        if butterfly_adjustment:
            lifecycle_legs = combined_history_opening_legs([group, butterfly_adjustment])
            lifecycle_strategy = strategy.model_copy(update={"legs": lifecycle_legs})
            lifecycle_opening_cashflow = round(
                strategy_net_credit(strategy.legs)
                + strategy_net_credit(
                    [position_leg_from_open_history_fill(fill) for fill in butterfly_adjustment.fills]
                ),
                2,
            )
        matched_close = history_close_group_for_strategy(
            lifecycle_strategy,
            close_groups,
            opened_at,
            used_close_order_ids,
            lifecycle_opening_cashflow,
        )
        settlement_ids: set[str] = set()
        if matched_close is None:
            matched_settlement = history_settlement_close_for_strategy(
                lifecycle_strategy,
                settlements,
                opened_at,
                used_settlement_ids,
                lifecycle_opening_cashflow,
            )
            if matched_settlement is None:
                skipped += 1
                continue
            close_order_id, close, settlement_ids = matched_settlement
        else:
            close_order_id, close = matched_close
        trade = journal_trade_from_index_0dte_history(
            strategy,
            source_account,
            group.order_id,
            close_order_id,
            opened_at,
            close,
            lifecycle_opening_cashflow,
            butterfly_adjustment,
        )
        equivalent = equivalent_history_trade(trade, existing + trades)
        if equivalent:
            if equivalent.realised_pnl is None:
                trade = replace(
                    trade,
                    trade_id=equivalent.trade_id,
                    opened_at=equivalent.opened_at,
                    symbol=equivalent.symbol,
                    source_account=equivalent.source_account or source_account,
                    notes=append_note(equivalent.notes, trade.notes),
                    tags=" ".join([equivalent.tags, trade.tags]).strip(),
                )
            else:
                skipped += 1
                if settlement_ids:
                    used_settlement_ids.update(settlement_ids)
                else:
                    used_close_order_ids.add(close_order_id)
                continue
        trades.append(trade)
        if settlement_ids:
            used_settlement_ids.update(settlement_ids)
        else:
            used_close_order_ids.add(close_order_id)
    return trades, skipped


async def backfill_index_0dte_history_trades(
    session: Any,
    account: Any,
    source_account: str | None,
    days: int,
    debug: bool = False,
) -> tuple[int, int]:
    end = date.today()
    start = end - timedelta(days=max(int(days), 1))
    try:
        records = await fetch_account_history(session, account, start, end, None)
    except Exception as exc:
        if debug:
            console.print(f"[yellow]Index 0DTE history backfill unavailable: {type(exc).__name__}: {exc}[/yellow]")
        return 0, 0
    existing = journal_db.list_trades({"limit": 100000}, DB_PATH)
    trades, skipped = index_0dte_history_trades_from_records(records, source_account, existing)
    imported = 0
    for trade in trades:
        if journal_db.upsert_trade(trade, DB_PATH):
            imported += 1
    if debug:
        console.print(f"Index 0DTE history backfill candidates {len(trades)} imported {imported} skipped {skipped}")
    return imported, skipped


def other_history_trades_from_records(
    records: list[dict[str, Any]],
    source_account: str | None,
    existing: list[JournalTrade],
) -> tuple[list[JournalTrade], int]:
    lifecycle_trades, consumed_order_ids = other_multi_order_history_lifecycles(records, source_account)
    raw_open_groups = [
        group
        for group in history_order_groups(records, {"sell to open", "buy to open"})
        if other_trade_history_open_group(group) and group.order_id not in consumed_order_ids
    ]
    close_groups = [
        group
        for group in history_order_groups(records, {"sell to close", "buy to close"})
        if group.order_id not in consumed_order_ids
    ]
    open_groups = combine_multi_order_butterfly_open_groups(
        combine_split_iron_condor_open_groups(raw_open_groups), close_groups
    )
    settlements = history_settlement_records(records)
    used_close_order_ids: set[str] = set()
    used_settlement_ids: set[str] = set()
    trades: list[JournalTrade] = [
        trade
        for trade in lifecycle_trades
        if not equivalent_history_trade_exists(trade, existing)
    ]
    skipped = len(lifecycle_trades) - len(trades)
    for group in open_groups:
        opened_at = group.executed_at
        if opened_at is None:
            skipped += 1
            continue
        strategy = history_strategy_from_open_group(group)
        if strategy is None or strategy.strategy not in OTHER_TRADES_HISTORY_STRATEGIES:
            skipped += 1
            continue
        split_opening = "+" in group.order_id
        matched_close = (
            history_close_groups_for_strategy(
                strategy, close_groups, opened_at, used_close_order_ids
            )
            if split_opening
            else history_close_group_for_strategy(
                strategy, close_groups, opened_at, used_close_order_ids
            )
        )
        close_order_ids: set[str] = set()
        settlement_ids: set[str] = set()
        if matched_close is None:
            matched_settlement = history_settlement_close_for_strategy(
                strategy, settlements, opened_at, used_settlement_ids
            )
            if matched_settlement is None:
                skipped += 1
                continue
            close_order_id, close, settlement_ids = matched_settlement
        else:
            if split_opening:
                close_order_id, close, close_order_ids = matched_close
            else:
                close_order_id, close = matched_close
                close_order_ids = {close_order_id}
        trade = journal_trade_from_other_history(
            strategy, source_account, group.order_id, close_order_id, opened_at, close
        )
        equivalent = equivalent_history_trade(trade, existing + trades)
        if equivalent:
            if equivalent.realised_pnl is None:
                # A live-synced row whose position disappeared without a closing fill keeps an
                # unknown P/L; let the verified history close overwrite that row in place instead
                # of leaving the trade unreconciled forever.
                trade = replace(
                    trade,
                    trade_id=equivalent.trade_id,
                    opened_at=equivalent.opened_at,
                    symbol=equivalent.symbol,
                    source_account=equivalent.source_account or source_account,
                    notes=append_note(equivalent.notes, trade.notes),
                    tags=" ".join([equivalent.tags, trade.tags]).strip(),
                )
            else:
                skipped += 1
                if settlement_ids:
                    used_settlement_ids.update(settlement_ids)
                else:
                    used_close_order_ids.update(close_order_ids)
                continue
        trades.append(trade)
        if settlement_ids:
            used_settlement_ids.update(settlement_ids)
        else:
            used_close_order_ids.update(close_order_ids)
    return trades, skipped


async def backfill_other_history_trades(
    session: Any,
    account: Any,
    source_account: str | None,
    days: int,
    debug: bool = False,
) -> tuple[int, int]:
    end = date.today()
    start = end - timedelta(days=max(int(days), 1))
    try:
        records = await fetch_account_history(session, account, start, end, None)
    except Exception as exc:
        if debug:
            console.print(
                f"[yellow]Other-trades history backfill unavailable: {type(exc).__name__}: {exc}[/yellow]"
            )
        return 0, 0
    existing = journal_db.list_trades({"limit": 100000}, DB_PATH)
    trades, skipped = other_history_trades_from_records(records, source_account, existing)
    imported = sum(1 for trade in trades if journal_db.upsert_trade(trade, DB_PATH))
    if debug:
        console.print(
            f"Other-trades history backfill candidates {len(trades)} imported {imported} skipped {skipped}"
        )
    return imported, skipped


def import_other_history_trades_csv(
    path: Path,
    source_account: str | None = None,
) -> tuple[int, int, int]:
    if not path.exists():
        raise ValueError(f"transactions CSV not found: {path}")
    records = stock_option_history_records_from_csv(path)
    existing = journal_db.list_trades({"limit": 100000}, DB_PATH)
    trades, skipped = other_history_trades_from_records(records, source_account, existing)
    imported = sum(1 for trade in trades if journal_db.upsert_trade(trade, DB_PATH))
    return len(records), imported, skipped


def closed_unknown_journal_trades(source_account: str | None) -> list[JournalTrade]:
    trades = journal_db.list_trades({"status": "CLOSED", "limit": 100000}, DB_PATH)
    return [
        trade
        for trade in trades
        if (not source_account or trade.source_account in {None, source_account})
        and trade.realised_pnl is None
        and trade.net_closing_cashflow is None
        and (trade.realised_pnl_source in {None, "", "UNKNOWN"})
    ]


def format_stored_legs(trade: JournalTrade) -> str:
    legs = parse_journal_legs(trade)
    if not legs:
        return "UNKNOWN"
    parts = []
    for leg in legs:
        side = "long" if leg.quantity > 0 else "short"
        parts.append(f"{side} {abs(leg.quantity)} {leg.expiration.isoformat()} {leg.strike:g} {leg.option_type.upper()}")
    return "; ".join(parts)


def candidate_closing_fills_for_trade(trade: JournalTrade, fills: list[ClosingFill]) -> list[ClosingFill]:
    opened_at = parse_opened_at(trade.opened_at)
    candidates: list[ClosingFill] = []
    for leg in parse_journal_legs(trade):
        candidates.extend(fill for fill in fills if fill_matches_leg(fill, leg, opened_at))
    return candidates


def repair_failure_reason(trade: JournalTrade, fills: list[ClosingFill]) -> str:
    if not parse_journal_legs(trade):
        return "stored legs unavailable"
    if journal_opening_cashflow(trade) is None:
        return "opening cashflow unavailable"
    if not candidate_closing_fills_for_trade(trade, fills):
        return "no matching closing fills"
    return "matching fills did not close required quantity"


def debug_closed_unknown_repair(
    trade: JournalTrade,
    fills: list[ClosingFill],
    close: ReconciledClose | None,
    start: date,
    end: date,
) -> str:
    candidates = candidate_closing_fills_for_trade(trade, fills)
    result = f"MATCH realised_pnl {format_money(close.realised_pnl)}" if close else "NO MATCH"
    lines = [
        f"trade_id {trade.trade_id}",
        f"symbol {trade.symbol}",
        f"strategy {trade.strategy_type}",
        f"opened_at {trade.opened_at}",
        f"closed_at {trade.closed_at or 'UNKNOWN'}",
        f"stored legs {format_stored_legs(trade)}",
        f"searched date range {start.isoformat()} through {end.isoformat()}",
        f"candidate fills found {len(candidates)}",
        f"match result {result}",
    ]
    if close is None:
        lines.append(f"failure reason {repair_failure_reason(trade, fills)}")
    return "\n".join(lines)


def debug_adjustment_block(
    trade: JournalTrade,
    strategy: OpenStrategy,
    classification: str,
    reason: str,
) -> str:
    old_legs = parse_journal_legs(trade)
    return "\n".join(
        [
            f"existing trade_id {trade.trade_id}",
            f"original legs {format_stored_legs(trade)}",
            f"current matching legs {legs_payload(matching_legs(old_legs, strategy.legs))}",
            f"disappeared legs {legs_payload(disappeared_legs(old_legs, strategy.legs))}",
            f"new candidate replacement legs {legs_payload(replacement_legs(old_legs, strategy.legs))}",
            f"classification {classification}",
            f"reason {reason}",
        ]
    )


def closed_unknown_exit_missing(trade: JournalTrade) -> bool:
    return (
        trade.status == "CLOSED"
        and trade.realised_pnl is None
        and trade.net_closing_cashflow is None
        and trade.exit_credit is None
        and trade.exit_debit is None
        and (trade.realised_pnl_source in {None, "", "UNKNOWN"})
    )


def split_lifecycle_decision(old_trade: JournalTrade, new_trade: JournalTrade) -> tuple[str, str]:
    if old_trade.symbol.upper() != new_trade.symbol.upper():
        return "NOT_RELATED", "different symbols"
    if old_trade.expiration != new_trade.expiration:
        return "NOT_RELATED", "different expirations"
    if new_trade.status not in {"OPEN", "ADJUSTED"}:
        return "NOT_RELATED", "candidate current trade is not open"
    old_opened = parse_opened_at(old_trade.opened_at)
    new_opened = parse_opened_at(new_trade.opened_at)
    if old_opened and new_opened and new_opened < old_opened:
        return "NOT_RELATED", "current trade opened before old lifecycle"
    if not related_strategy_family(old_trade.strategy_type, new_trade.strategy_type):
        return "REVIEW_POSSIBLE_ADJUSTMENT", "same symbol and expiration but strategy family is not safely compatible"
    old_legs = parse_journal_legs(old_trade)
    new_legs = parse_journal_legs(new_trade)
    retained = matching_legs(old_legs, new_legs)
    if retained:
        if compatible_strategy_family(old_trade.strategy_type, new_trade.strategy_type):
            return "MERGED_ADJUSTMENT", "same symbol/expiration with retained legs and compatible strategy family"
        return "REVIEW_POSSIBLE_ADJUSTMENT", "same symbol/expiration with retained legs but strategy family needs review"
    if old_trade.closed_at and not closed_unknown_exit_missing(old_trade):
        return "NOT_RELATED", "old trade has reconciled close data"
    return "REVIEW_POSSIBLE_ADJUSTMENT", "same symbol/expiration closed unknown with related open structure but no retained legs"


def debug_split_lifecycle_block(old_trade: JournalTrade, new_trade: JournalTrade, decision: str, reason: str) -> str:
    old_legs = parse_journal_legs(old_trade)
    new_legs = parse_journal_legs(new_trade)
    changed = disappeared_legs(old_legs, new_legs) + replacement_legs(old_legs, new_legs)
    return "\n".join(
        [
            f"old_trade_id {old_trade.trade_id}",
            f"new_trade_id {new_trade.trade_id}",
            f"symbol {old_trade.symbol}",
            f"old expiration {old_trade.expiration}",
            f"new expiration {new_trade.expiration}",
            f"old legs {legs_payload(old_legs)}",
            f"new legs {legs_payload(new_legs)}",
            f"matching legs {legs_payload(matching_legs(old_legs, new_legs))}",
            f"changed legs {legs_payload(changed)}",
            f"decision {decision}",
            f"reason {reason}",
        ]
    )


def repair_split_lifecycle_candidates(source_account: str | None, timestamp: str, debug: bool = False) -> tuple[int, list[str]]:
    trades = journal_db.list_trades({"limit": 100000}, DB_PATH)
    old_trades = [
        trade
        for trade in trades
        if closed_unknown_exit_missing(trade) and (not source_account or trade.source_account in {None, source_account})
    ]
    new_trades = [
        trade
        for trade in trades
        if trade.status in {"OPEN", "ADJUSTED"} and (not source_account or trade.source_account in {None, source_account})
    ]
    debug_blocks: list[str] = []
    repaired = 0
    for old_trade in old_trades:
        candidates = [
            new_trade
            for new_trade in new_trades
            if new_trade.trade_id != old_trade.trade_id
            and new_trade.symbol.upper() == old_trade.symbol.upper()
        ]
        if not candidates:
            continue
        best: tuple[int, JournalTrade, str, str] | None = None
        for new_trade in candidates:
            decision, reason = split_lifecycle_decision(old_trade, new_trade)
            if debug:
                debug_blocks.append(debug_split_lifecycle_block(old_trade, new_trade, decision, reason))
            rank = {"MERGED_ADJUSTMENT": 0, "REVIEW_POSSIBLE_ADJUSTMENT": 1, "NOT_RELATED": 2}[decision]
            if best is None or rank < best[0]:
                best = (rank, new_trade, decision, reason)
        if best is None or best[2] == "NOT_RELATED":
            continue
        _, new_trade, decision, reason = best
        event_exists = any(
            event.linked_trade_id == new_trade.trade_id and event.event_type == "POSSIBLE_ADJUSTMENT"
            for event in journal_db.list_trade_events(old_trade.trade_id, DB_PATH)
        )
        if not event_exists:
            journal_db.add_trade_event(
                TradeEvent(
                    event_id=None,
                    trade_id=old_trade.trade_id,
                    timestamp=timestamp,
                    event_type="POSSIBLE_ADJUSTMENT",
                    legs_closed=old_trade.legs_json,
                    legs_opened=new_trade.legs_json,
                    linked_trade_id=new_trade.trade_id,
                    notes=f"possible adjustment/roll linked to open trade {new_trade.trade_id}",
                ),
                DB_PATH,
            )
        status = "ADJUSTED" if decision == "MERGED_ADJUSTMENT" else "REVIEW"
        tag = "[ADJ-PNL-UNKNOWN]" if status == "ADJUSTED" else "[POSSIBLE-ADJUSTMENT]"
        journal_db.upsert_trade(
            replace(
                old_trade,
                status=status,
                closed_at=None if status == "ADJUSTED" else old_trade.closed_at,
                tags=append_tag(old_trade.tags, tag),
                notes=append_note(old_trade.notes, f"possible adjustment/roll linked to open trade {new_trade.trade_id}"),
            ),
            DB_PATH,
        )
        repaired += 1
    if debug:
        debug_blocks.insert(0, f"Split lifecycle repair candidates: {len(debug_blocks)}")
    return repaired, debug_blocks


def trade_with_adjusted_strategy(
    trade: JournalTrade,
    strategy: OpenStrategy,
    event: ReconciledClose | None,
    timestamp: str,
) -> JournalTrade:
    tags = trade.tags
    notes = append_note(trade.notes, "strategy adjusted; lifecycle remains open")
    realised_pnl = trade.realised_pnl
    source = trade.realised_pnl_source
    if event is None:
        tags = append_tag(tags, "[ADJUSTMENT-PNL-UNKNOWN]")
        source = "UNKNOWN"
    else:
        realised_pnl = round((realised_pnl or 0.0) + event.realised_pnl, 2)
        source = "PARTIAL_FILL_RECONCILED" if source in {None, "", "UNKNOWN"} else source
    return replace(
        trade,
        closed_at=None,
        status="ADJUSTED",
        strategy_type=strategy.strategy,
        quantity=strategy.quantity,
        strikes=strategy_strikes(strategy),
        max_risk=strategy_width_risk(strategy, strategy_entry_credit(strategy)),
        max_profit=strategy.max_profit,
        realised_pnl=realised_pnl,
        realised_pnl_source=source,
        pnl_pct_of_max=None,
        winner=None,
        tags=tags,
        notes=notes,
        legs_json=journal_leg_payload(strategy),
    )


def repair_derived_journal_trade(trade: JournalTrade) -> JournalTrade:
    """Fill safe derived fields without changing source, account, or leg evidence."""
    repaired = trade
    if trade.status in {"CLOSED", "EXPIRED"}:
        capture = premium_capture(trade)
        if capture is not None and trade.premium_capture is None:
            repaired = replace(repaired, premium_capture=round(capture, 4))
    if trade.strategy_type == "unknown-complex":
        butterfly = long_butterfly_strategy(parse_journal_legs(trade))
        if butterfly:
            entry_debit = strategy_entry_debit(butterfly)
            notes = "; ".join(note for note in repaired.notes.split(";") if note.strip() != "REVIEW REQUIRED")
            tags = " ".join(tag for tag in repaired.tags.split() if tag != "[REVIEW]")
            repaired = replace(
                repaired,
                strategy_type=butterfly.strategy,
                quantity=butterfly.quantity,
                strikes=strategy_strikes(butterfly),
                entry_credit=None,
                entry_debit=round(entry_debit / (butterfly.quantity * CONTRACT_MULTIPLIER), 4) if entry_debit else None,
                max_risk=butterfly.max_loss,
                max_profit=butterfly.max_profit,
                opening_side="DEBIT",
                notes=notes,
                tags=tags,
            )
    return repaired


def repair_derived_journal_trades(source_account: str | None) -> int:
    repaired_count = 0
    for trade in journal_db.list_trades({"limit": 100000}, DB_PATH):
        if source_account and trade.source_account not in {None, source_account}:
            continue
        repaired = repair_derived_journal_trade(trade)
        if repaired != trade:
            journal_db.upsert_trade(repaired, DB_PATH)
            repaired_count += 1
    return repaired_count


def create_adjustment_event(
    trade: JournalTrade,
    strategy: OpenStrategy,
    closed_legs: list[PositionLeg],
    opened_legs: list[PositionLeg],
    close: ReconciledClose | None,
    timestamp: str,
    event_type: str,
) -> int:
    notes = "adjustment P/L unknown" if close is None else "adjustment P/L fill reconciled"
    return journal_db.add_trade_event(
        TradeEvent(
            event_id=None,
            trade_id=trade.trade_id,
            timestamp=(close.closed_at if close else timestamp),
            event_type=event_type,
            legs_closed=legs_payload(closed_legs),
            legs_opened=legs_payload(opened_legs),
            realised_pnl=close.realised_pnl if close else None,
            net_cashflow=close.net_closing_cashflow if close else None,
            notes=notes,
        ),
        DB_PATH,
    )


async def repair_closed_unknown_journal_trades(
    session: Any,
    account: Any,
    source_account: str | None,
    closed_at: str,
    debug: bool = False,
) -> tuple[int, int]:
    trades = closed_unknown_journal_trades(source_account)
    if debug:
        console.print(f"Closed unknown trades needing repair: {len(trades)}")
    if not trades:
        return 0, 0
    today = date.today()
    start = min(closing_fill_search_start(trade, today) for trade in trades)
    end = closing_fill_search_end(today)
    fills = await fetch_recent_closing_fills(session, account, trades, debug, start, end)
    repaired = 0
    still_unknown = 0
    debug_blocks: list[str] = []
    for trade in trades:
        close = reconcile_trade_close_from_fills(trade, fills, trade.closed_at or closed_at)
        if close:
            repaired += 1
            journal_db.upsert_trade(trade_with_reconciled_close(trade, close, trade.closed_at or closed_at), DB_PATH)
        else:
            still_unknown += 1
        if debug:
            debug_blocks.append(debug_closed_unknown_repair(trade, fills, close, closing_fill_search_start(trade, today), end))
    if debug and debug_blocks:
        console.print(Panel("\n\n".join(debug_blocks), title="Closed Unknown Repair", border_style="blue", box=box.ROUNDED))
    return repaired, still_unknown


async def reconcile_missing_journal_trades(
    session: Any,
    account: Any,
    active_ids: set[str],
    source_account: str | None,
    closed_at: str,
    debug: bool = False,
) -> tuple[int, int]:
    missing = [
        trade
        for trade in journal_db.open_trades(source_account, DB_PATH)
        if trade.trade_id not in active_ids
        and "[POSSIBLE-ADJUSTMENT]" not in trade.tags
        and "[ADJ-PNL-UNKNOWN]" not in trade.tags
    ]
    if not missing:
        return 0, 0
    fills = await fetch_recent_closing_fills(session, account, missing, debug)
    reconciled = 0
    unknown = 0
    for trade in missing:
        close = reconcile_trade_close_from_fills(trade, fills, closed_at)
        if close:
            reconciled += 1
        else:
            unknown += 1
        journal_db.upsert_trade(trade_with_reconciled_close(trade, close, closed_at), DB_PATH)
    return reconciled, unknown


async def refresh_dashboard_transaction_cache_from_api(
    session: Any,
    account: Any,
    cache_path: Path,
    start_date: date,
    end_date: date,
    journal_trades: list[JournalTrade],
) -> int:
    records = await fetch_account_history(session, account, start_date, end_date, None)
    details = dashboard_trade_details_from_api_records(records, journal_trades, start_date)
    cached_start, cached_details = load_dashboard_trade_detail_cache(cache_path)
    if cached_start == start_date and len(details) < len(cached_details):
        raise ValueError(
            f"API refresh matched {len(details)} details, fewer than the existing {len(cached_details)}"
        )
    write_dashboard_trade_detail_cache(cache_path, details, start_date)
    return len(details)


async def sync_journal(args: argparse.Namespace) -> JournalSyncOutcome:
    debug_fills = bool(getattr(args, "debug", False) or getattr(args, "debug_fills", False))
    debug_adjustments = bool(getattr(args, "debug_adjustments", False))
    settings = Settings.from_env()
    session = make_session(settings)
    account = await get_account(session, settings, args.account)
    source_account = getattr(account, "account_number", None) if account else settings.account_number
    try:
        state, strategies, _, _, _ = await live_open_strategy_context(session, settings, source_account, args.quote_timeout)
    except Exception as exc:
        message = f"Journal sync failed: {type(exc).__name__}: {exc}" if args.debug else f"Journal sync failed: {type(exc).__name__}"
        console.print(Panel(message, border_style="red", box=box.ROUNDED))
        return JournalSyncOutcome("error", f"{message}. The previous dashboard is still available.")
    balance_snapshot_status: str | None = None
    if account is not None and source_account:
        try:
            balances = await unwrap_sdk(account.get_balances(session))
            captured_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            journal_db.upsert_account_balance_snapshot(
                AccountBalanceSnapshot(
                    source_account=str(source_account),
                    snapshot_date=date.today().isoformat(),
                    net_liquidating_value=float(balances.net_liquidating_value),
                    captured_at=captured_at,
                ),
                DB_PATH,
            )
            balance_snapshot_status = "Verified broker NLV snapshot saved"
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}" if debug_fills else type(exc).__name__
            balance_snapshot_status = f"Verified broker NLV snapshot unavailable {error}; dashboard projection unchanged"
    today = date.today()
    active_ids: set[str] = set()
    imported = 0
    adjusted = 0
    review = 0
    debug_adjustment_blocks: list[str] = []
    existing_lifecycles = journal_db.open_trades(source_account, DB_PATH)
    adjustment_candidates: list[tuple[JournalTrade, OpenStrategy, str, str]] = []
    tracked_by_id = {existing.trade_id: existing for existing in existing_lifecycles}
    for strategy in strategies:
        trade = journal_trade_from_strategy(strategy, source_account, today)
        tracked = tracked_by_id.get(trade.trade_id)
        if tracked and tracked.opened_at:
            # A rebuilt open strategy is stamped with today's date; keep the first-seen open date instead.
            trade = replace(trade, opened_at=tracked.opened_at, dte_at_entry=tracked.dte_at_entry)
        lifecycle = find_lifecycle_match(strategy, existing_lifecycles)
        if lifecycle and lifecycle.trade_id != trade.trade_id:
            classification, reason = adjustment_classification(lifecycle, strategy)
            if debug_adjustments:
                debug_adjustment_blocks.append(debug_adjustment_block(lifecycle, strategy, classification, reason))
            if classification in {"ROLL", "PARTIAL_ADJUSTMENT"}:
                trade = replace(
                    trade_with_adjusted_strategy(lifecycle, strategy, None, datetime.now(timezone.utc).isoformat(timespec="seconds")),
                    entry_credit=lifecycle.entry_credit,
                    entry_debit=lifecycle.entry_debit,
                    net_opening_cashflow=lifecycle.net_opening_cashflow,
                    opening_side=lifecycle.opening_side,
                    opened_at=lifecycle.opened_at,
                    dte_at_entry=lifecycle.dte_at_entry,
                )
                adjustment_candidates.append((lifecycle, strategy, classification, reason))
                adjusted += 1
            elif classification == "UNKNOWN_COMPLEX":
                trade = replace(lifecycle, status="REVIEW", tags=append_tag(lifecycle.tags, "[POSSIBLE-ADJUSTMENT]"), notes=append_note(lifecycle.notes, reason))
                review += 1
        active_ids.add(trade.trade_id)
        if journal_db.upsert_trade(trade, DB_PATH):
            imported += 1
    closed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if adjustment_candidates:
        fills = await fetch_recent_closing_fills(session, account, [candidate[0] for candidate in adjustment_candidates], debug_fills)
        for lifecycle, strategy, classification, _ in adjustment_candidates:
            old_legs = parse_journal_legs(lifecycle)
            closed_legs = disappeared_legs(old_legs, strategy.legs)
            opened_legs = replacement_legs(old_legs, strategy.legs)
            close = reconcile_adjustment_from_fills(lifecycle, closed_legs, fills, closed_at)
            event_type = "ROLL" if classification == "ROLL" else "ADJUSTMENT"
            create_adjustment_event(lifecycle, strategy, closed_legs, opened_legs, close, closed_at, event_type)
            current = journal_db.get_trade(lifecycle.trade_id, DB_PATH)
            if current:
                journal_db.upsert_trade(trade_with_adjusted_strategy(current, strategy, close, closed_at), DB_PATH)
    reconciled, unknown_closed = await reconcile_missing_journal_trades(
        session, account, active_ids, source_account, closed_at, debug_fills
    )
    split_repaired, split_debug_blocks = repair_split_lifecycle_candidates(source_account, closed_at, debug_adjustments)
    repaired, repair_unknown = await repair_closed_unknown_journal_trades(
        session, account, source_account, closed_at, debug_fills
    )
    index_history_days = int(
        getattr(args, "index_0dte_backfill_days", getattr(args, "spx_0dte_backfill_days", 7)) or 0
    )
    index_history_imported = 0
    index_history_skipped = 0
    if index_history_days > 0:
        index_history_imported, index_history_skipped = await backfill_index_0dte_history_trades(
            session, account, source_account, index_history_days, debug_fills
        )
    other_history_days = int(getattr(args, "other_history_backfill_days", 0) or 0)
    other_history_imported = 0
    other_history_skipped = 0
    if other_history_days > 0:
        other_history_imported, other_history_skipped = await backfill_other_history_trades(
            session, account, source_account, other_history_days, debug_fills
        )
    dashboard_status: str | None = None
    dashboard_transaction_status: str | None = None
    cache_value = getattr(args, "dashboard_transactions_cache", None)
    transaction_cache = Path(cache_value) if cache_value else None
    if bool(getattr(args, "no_dashboard", False)):
        dashboard_status = "0DTE dashboard update disabled"
    elif getattr(args, "dashboard_output", None):
        if transaction_cache and not bool(getattr(args, "no_dashboard_transactions_api", False)):
            requested_start = getattr(args, "dashboard_transactions_start", None)
            cached_start, _ = load_dashboard_trade_detail_cache(transaction_cache)
            transaction_start = requested_start or cached_start or today.replace(month=1, day=1)
            dashboard_trades = journal_db.list_trades({"limit": 100000}, DB_PATH)
            if source_account:
                dashboard_trades = [
                    trade for trade in dashboard_trades if trade.source_account in {None, source_account}
                ]
            try:
                detail_count = await refresh_dashboard_transaction_cache_from_api(
                    session,
                    account,
                    transaction_cache,
                    transaction_start,
                    today,
                    dashboard_trades,
                )
                dashboard_transaction_status = f"Dashboard transaction details refreshed {detail_count} from API"
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}" if debug_fills else type(exc).__name__
                dashboard_transaction_status = f"Dashboard transaction API refresh failed {error}; existing cache preserved"
        try:
            screenshot_dir = Path(
                getattr(args, "dashboard_screenshot_dir", DEFAULT_INDEX_0DTE_SCREENSHOT_DIR)
            )
            dashboard_path = write_index_zero_dte_dashboard(
                Path(args.dashboard_output), transaction_cache, screenshot_dir
            ).resolve()
            dashboard_status = f"0DTE dashboard updated {dashboard_path}"
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}" if debug_fills else type(exc).__name__
            dashboard_status = f"0DTE dashboard update failed {error}"
    other_dashboard_status: str | None = None
    vix_status: str | None = None
    derived_repairs = repair_derived_journal_trades(source_account)
    other_dashboard_output = getattr(args, "other_dashboard_output", None)
    if other_dashboard_output:
        try:
            vix_bars = refresh_vix_history_cache(DEFAULT_VIX_HISTORY_PATH)
            vix_status = f"VIX history refreshed ({len(vix_bars):,} days)"
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}" if debug_fills else type(exc).__name__
            vix_status = f"VIX history refresh unavailable {error}; existing cache preserved"
        try:
            other_path = write_other_trades_dashboard(
                Path(other_dashboard_output), getattr(args, "account", None)
            ).resolve()
            other_dashboard_status = f"Other-trades dashboard updated {other_path}"
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}" if debug_fills else type(exc).__name__
            other_dashboard_status = f"Other-trades dashboard update failed {error}"
    lines = [
        f"open strategies synced {len(strategies)}",
        f"rows created/updated {imported}",
        f"adjusted lifecycles {adjusted}",
        f"review lifecycles {review}",
        f"split lifecycle repairs {split_repaired}",
        f"closed trades reconciled {reconciled}",
        f"closed trades unknown {unknown_closed}",
        f"closed unknown repairs {repaired}",
        f"closed unknown still unknown {repair_unknown}",
        f"derived journal rows repaired {derived_repairs}",
        f"Index 0DTE history backfilled {index_history_imported}",
        f"Index 0DTE history skipped {index_history_skipped}",
        *(
            [
                f"Other-trades history backfilled {other_history_imported}",
                f"Other-trades history skipped {other_history_skipped}",
            ]
            if other_history_days > 0
            else []
        ),
        *([dashboard_transaction_status] if dashboard_transaction_status else []),
        *([balance_snapshot_status] if balance_snapshot_status else []),
        *([dashboard_status] if dashboard_status else []),
        *([vix_status] if vix_status else []),
        *([other_dashboard_status] if other_dashboard_status else []),
        f"portfolio {state.health_status} | risk ${state.open_risk:,.0f}",
        "warning: closed fill reconciliation is best-effort; unknown exits stay NULL",
    ]
    console.print(Panel("\n".join(lines), title="Journal Sync", border_style="cyan", box=box.ROUNDED))
    if debug_adjustments and debug_adjustment_blocks:
        console.print(Panel("\n\n".join(debug_adjustment_blocks), title="Adjustment Debug", border_style="blue", box=box.ROUNDED))
    if debug_adjustments and split_debug_blocks:
        console.print(Panel("\n\n".join(split_debug_blocks), title="Split Lifecycle Repair Debug", border_style="blue", box=box.ROUNDED))
    warnings = [
        status
        for status in (dashboard_transaction_status, dashboard_status, other_dashboard_status)
        if status and "failed" in status.lower()
    ]
    summary = f"Journal synced: {len(strategies)} open strategies, {imported} rows created or updated."
    if warnings:
        return JournalSyncOutcome("warning", f"{summary} {' '.join(warnings)}")
    return JournalSyncOutcome("success", f"{summary} Dashboard rebuilt.")


def manual_exit_cashflow(trade: JournalTrade, exit_price: float | None, exit_cashflow: float | None) -> float:
    if exit_cashflow is not None:
        return round(exit_cashflow, 2)
    if exit_price is None:
        raise ValueError("provide --exit-price for single-leg trades or --exit-cashflow for multi-leg trades")
    legs = parse_journal_legs(trade)
    if len(legs) != 1:
        raise ValueError("--exit-price is only supported for single-leg trades; use --exit-cashflow for multi-leg trades")
    leg = legs[0]
    return closing_fill_cashflow(
        ClosingFill(
            underlying=leg.underlying,
            expiration=leg.expiration,
            option_type=leg.option_type,
            strike=leg.strike,
            action=expected_closing_action(leg),
            quantity=abs(leg.quantity),
            price=exit_price,
            symbol=leg.symbol,
        )
    )


def set_journal_exit(args: argparse.Namespace) -> None:
    trade = journal_db.get_trade(args.trade_id, DB_PATH)
    if trade is None:
        console.print(Panel(f"Trade not found: {args.trade_id}", border_style="red", box=box.ROUNDED))
        return
    try:
        closing_cashflow = manual_exit_cashflow(trade, args.exit_price, args.exit_cashflow)
    except ValueError as exc:
        console.print(Panel(str(exc), border_style="red", box=box.ROUNDED))
        return
    opening_cashflow = journal_opening_cashflow(trade)
    if opening_cashflow is None:
        console.print(Panel("Cannot calculate realised P/L: opening cashflow is unknown.", border_style="red", box=box.ROUNDED))
        return
    closed_at = args.closed_at or datetime.now(timezone.utc).date().isoformat()
    close = ReconciledClose(
        closed_at=closed_at,
        net_closing_cashflow=closing_cashflow,
        realised_pnl=round(opening_cashflow + closing_cashflow, 2),
        exit_credit=round(closing_cashflow / (max(abs(trade.quantity), 1) * CONTRACT_MULTIPLIER), 4) if closing_cashflow > 0 else None,
        exit_debit=round(abs(closing_cashflow) / (max(abs(trade.quantity), 1) * CONTRACT_MULTIPLIER), 4) if closing_cashflow < 0 else None,
        source="MANUAL",
    )
    journal_db.upsert_trade(trade_with_reconciled_close(trade, close, closed_at), DB_PATH)
    console.print(
        Panel(
            f"{trade.symbol} {trade.strategy_type} CLOSED {format_money(close.realised_pnl)}\n"
            f"{journal_entry_text(trade)} {journal_exit_text(trade_with_reconciled_close(trade, close, closed_at))}",
            title="Journal Exit Updated",
            border_style="cyan",
            box=box.ROUNDED,
        )
    )


def set_journal_adjustment_pnl(args: argparse.Namespace) -> None:
    event = journal_db.update_trade_event_pnl(int(args.event_id), float(args.realised_pnl), DB_PATH)
    if event is None:
        console.print(Panel(f"Adjustment event not found: {args.event_id}", border_style="red", box=box.ROUNDED))
        return
    trade = journal_db.get_trade(event.trade_id, DB_PATH)
    if trade is None:
        console.print(Panel(f"Trade not found for event: {event.trade_id}", border_style="red", box=box.ROUNDED))
        return
    total = sum(
        event.realised_pnl or 0.0
        for event in journal_db.list_trade_events(trade.trade_id, DB_PATH)
        if event.event_type in {"PARTIAL_CLOSE", "ROLL", "ADJUSTMENT", "CLOSE"}
    )
    journal_db.upsert_trade(
        replace(
            trade,
            realised_pnl=round(total, 2),
            realised_pnl_source="MANUAL",
            tags=trade.tags.replace("[ADJUSTMENT-PNL-UNKNOWN]", "").strip(),
            notes=append_note(trade.notes, "adjustment P/L manually repaired"),
        ),
        DB_PATH,
    )
    console.print(Panel(f"Adjustment event {event.event_id} updated: {format_money(event.realised_pnl)}", title="Journal Adjustment Updated", border_style="cyan", box=box.ROUNDED))


def add_journal_adjustment(args: argparse.Namespace) -> None:
    trade = journal_db.get_trade(args.trade_id, DB_PATH)
    if trade is None:
        console.print(Panel(f"Trade not found: {args.trade_id}", border_style="red", box=box.ROUNDED))
        return
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    event_id = journal_db.add_trade_event(
        TradeEvent(
            event_id=None,
            trade_id=trade.trade_id,
            timestamp=timestamp,
            event_type="MANUAL_NOTE" if args.realised_pnl is None else "ADJUSTMENT",
            realised_pnl=args.realised_pnl,
            notes=args.notes or "",
        ),
        DB_PATH,
    )
    realised = trade.realised_pnl
    tags = trade.tags
    if args.realised_pnl is not None:
        realised = round((realised or 0.0) + float(args.realised_pnl), 2)
        tags = tags.replace("[ADJUSTMENT-PNL-UNKNOWN]", "").strip()
    journal_db.upsert_trade(
        replace(
            trade,
            status="ADJUSTED" if trade.status == "OPEN" else trade.status,
            realised_pnl=realised,
            realised_pnl_source="MANUAL" if args.realised_pnl is not None else trade.realised_pnl_source,
            tags=tags,
            notes=append_note(trade.notes, args.notes or "manual adjustment note"),
        ),
        DB_PATH,
    )
    console.print(Panel(f"Adjustment event {event_id} added to {trade.trade_id}", title="Journal Adjustment Added", border_style="cyan", box=box.ROUNDED))


def manual_spx_0dte_trade_id(trade_date: date, strategy: str, strikes: str, quantity: int, pnl: float | None) -> str:
    pnl_key = "open" if pnl is None else f"{pnl:.2f}"
    raw = f"SPX-0DTE-{trade_date.isoformat()}-{strategy}-{strikes}-{quantity}-{pnl_key}"
    return re.sub(r"[^A-Z0-9]+", "-", raw.upper()).strip("-")[:120]


def manual_spx_0dte_opening_side(entry_credit: float | None, entry_debit: float | None) -> str:
    if entry_credit is not None:
        return "CREDIT"
    if entry_debit is not None:
        return "DEBIT"
    return "UNKNOWN"


def manual_spx_0dte_legs_json(strategy: str, strikes: str, quantity: int) -> str:
    if strategy not in INDEX_0DTE_DASHBOARD_STRATEGIES:
        return "[]"
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*([PC])\s*", strikes.upper())
    if match is None:
        return "[]"
    short_strike, long_strike, option_code = match.groups()
    option_type = "put" if option_code == "P" else "call"
    legs = [
        {"strike": float(short_strike), "option_type": option_type, "quantity": -abs(quantity)},
        {"strike": float(long_strike), "option_type": option_type, "quantity": abs(quantity)},
    ]
    return json.dumps(legs, sort_keys=True, separators=(",", ":"))


def build_manual_spx_0dte_trade(args: argparse.Namespace) -> JournalTrade:
    if args.entry_credit is not None and args.entry_debit is not None:
        raise ValueError("use either --entry-credit or --entry-debit, not both")
    if args.exit_credit is not None and args.exit_debit is not None:
        raise ValueError("use either --exit-credit or --exit-debit, not both")
    trade_date = args.date
    realised = round(float(args.pnl), 2) if args.pnl is not None else None
    status = args.status or ("CLOSED" if realised is not None else "OPEN")
    quantity = int(args.quantity or 1)
    max_risk = round(float(args.max_risk), 2) if args.max_risk is not None else None
    pnl_pct = round(realised / max_risk, 4) if realised is not None and max_risk not in {None, 0} else None
    trade_id = args.trade_id or manual_spx_0dte_trade_id(trade_date, args.strategy, args.strikes, quantity, realised)
    notes = append_note(args.notes or "", "manual SPX 0DTE entry")
    tags = append_tag(args.tags or "", "[SPX-0DTE]")
    return JournalTrade(
        trade_id=trade_id,
        opened_at=trade_date.isoformat(),
        closed_at=(args.closed_at.isoformat() if args.closed_at else trade_date.isoformat()) if status == "CLOSED" else None,
        symbol="SPX",
        strategy_type=args.strategy,
        expiration=trade_date.isoformat(),
        dte_at_entry=0,
        quantity=quantity,
        strikes=args.strikes,
        entry_credit=args.entry_credit,
        exit_debit=args.exit_debit,
        max_risk=max_risk,
        realised_pnl=realised,
        pnl_pct_of_max=pnl_pct,
        winner=None if realised is None else realised > 0,
        status=status,
        notes=notes,
        tags=tags,
        source_account=args.account,
        entry_debit=args.entry_debit,
        exit_credit=args.exit_credit,
        realised_pnl_source="MANUAL" if realised is not None else "UNKNOWN",
        legs_json=manual_spx_0dte_legs_json(args.strategy, args.strikes, quantity),
        opening_side=manual_spx_0dte_opening_side(args.entry_credit, args.entry_debit),
    )


def add_manual_spx_0dte_trade(args: argparse.Namespace) -> None:
    try:
        trade = build_manual_spx_0dte_trade(args)
    except ValueError as exc:
        console.print(Panel(str(exc), title="SPX 0DTE Add Error", border_style="red", box=box.ROUNDED))
        return
    journal_db.upsert_trade(trade, DB_PATH)
    console.print(
        Panel(
            f"{trade.trade_id}\n{trade.symbol} {trade.strategy_type} {trade.strikes} {trade.opened_at} {format_money(trade.realised_pnl)}",
            title="SPX 0DTE Trade Added",
            border_style="cyan",
            box=box.ROUNDED,
        )
    )


def format_money(value: float | None, unknown: str = "UNKNOWN") -> str:
    if value is None:
        return unknown
    sign = "+" if value >= 0 else "-"
    return f"{sign}${abs(value):,.0f}"


def format_percent(value: float | None) -> str:
    return "UNKNOWN" if value is None else f"{value:.0%}"


@dataclass(frozen=True)
class ZeroDteCalendarDay:
    day: date
    in_month: bool
    trades: tuple[JournalTrade, ...]
    realised_pnl: float
    unknown_pnl_count: int

    @property
    def trade_count(self) -> int:
        return len(self.trades)


@dataclass(frozen=True)
class ZeroDteCalendar:
    symbol: str
    month_start: date
    weeks: tuple[tuple[ZeroDteCalendarDay, ...], ...]

    @property
    def days(self) -> dict[date, ZeroDteCalendarDay]:
        return {day.day: day for week in self.weeks for day in week}

    @property
    def realised_pnl(self) -> float:
        return round(sum(day.realised_pnl for week in self.weeks for day in week if day.in_month), 2)

    @property
    def known_trade_count(self) -> int:
        return sum(1 for week in self.weeks for day in week for trade in day.trades if trade.realised_pnl is not None and day.in_month)

    @property
    def unknown_pnl_count(self) -> int:
        return sum(day.unknown_pnl_count for week in self.weeks for day in week if day.in_month)

    @property
    def trade_count(self) -> int:
        return sum(day.trade_count for week in self.weeks for day in week if day.in_month)


@dataclass(frozen=True)
class ZeroDtePerformance:
    total_trades: int
    known_trade_count: int
    start_date: date | None
    end_date: date | None
    net_pnl: float | None
    win_rate: float | None
    average_pnl: float | None
    average_winner: float | None
    average_loser: float | None
    profit_factor: float | None
    return_on_risk: float | None
    max_drawdown: float | None
    max_losing_streak: int | None


def parse_dashboard_month(value: str | None, today: date | None = None) -> date:
    if not value:
        current = today or date.today()
        return current.replace(day=1)
    try:
        parsed = datetime.strptime(value, "%Y-%m").date()
    except ValueError as exc:
        raise ValueError("--month must use YYYY-MM format") from exc
    return parsed.replace(day=1)


def journal_date(value: str | None) -> date | None:
    if not value:
        return None
    parsed = parse_opened_at(value)
    return parsed.date() if parsed else None


def journal_expiration_date(trade: JournalTrade) -> date | None:
    try:
        return date.fromisoformat(str(trade.expiration))
    except ValueError:
        return None


def is_zero_dte_trade(trade: JournalTrade) -> bool:
    if trade.dte_at_entry is not None:
        return int(trade.dte_at_entry) == 0
    opened_on = journal_date(trade.opened_at)
    expiration = journal_expiration_date(trade)
    return opened_on is not None and expiration == opened_on


def calendar_trade_open_date(trade: JournalTrade) -> date | None:
    if not is_zero_dte_trade(trade):
        return None
    return journal_date(trade.opened_at)


def month_end(month_start: date) -> date:
    _, days_in_month = calendar.monthrange(month_start.year, month_start.month)
    return month_start.replace(day=days_in_month)


def shift_dashboard_month(month_start: date, offset: int) -> date:
    month_index = month_start.year * 12 + month_start.month - 1 + offset
    year, zero_based_month = divmod(month_index, 12)
    return date(year, zero_based_month + 1, 1)


def zero_dte_symbol_aliases(symbol: str) -> set[str]:
    target = symbol.upper()
    if target in {"INDEX", "INDICES", "ALL"}:
        return {"SPX", "SPXW", "RUT", "RUTW"}
    if target in {"SPX", "SPXW"}:
        return {"SPX", "SPXW"}
    if target in {"RUT", "RUTW"}:
        return {"RUT", "RUTW"}
    return {target}


def is_index_zero_dte_dashboard_trade(trade: JournalTrade) -> bool:
    if trade.strategy_type not in INDEX_0DTE_DASHBOARD_STRATEGIES:
        return False
    try:
        legs = json.loads(trade.legs_json or "[]")
    except (TypeError, json.JSONDecodeError):
        return False
    return isinstance(legs, list) and len(legs) == 2 and all(isinstance(leg, dict) for leg in legs)


def is_index_zero_dte_dashboard_row(trade: JournalTrade) -> bool:
    """True when the SPX/RUT 0DTE dashboard shows this trade."""
    return (
        trade.symbol.upper() in zero_dte_symbol_aliases("INDEX")
        and calendar_trade_open_date(trade) is not None
        and is_index_zero_dte_dashboard_trade(trade)
    )


def is_other_trades_dashboard_row(trade: JournalTrade) -> bool:
    """Non-index trades, plus index trades the 0DTE dashboard does not show, so every trade appears once."""
    return trade.symbol.upper() not in OTHER_TRADES_EXCLUDED_ROOTS or not is_index_zero_dte_dashboard_row(trade)


def zero_dte_dashboard_trades(trades: list[JournalTrade], symbol: str = "INDEX") -> list[JournalTrade]:
    targets = zero_dte_symbol_aliases(symbol)
    rows = [
        trade
        for trade in trades
        if trade.symbol.upper() in targets
        and is_index_zero_dte_dashboard_row(trade)
    ]
    return sorted(rows, key=zero_dte_performance_sort_key)


def spx_zero_dte_trades_for_month(trades: list[JournalTrade], month_start: date, symbol: str = "SPX") -> dict[date, list[JournalTrade]]:
    end = month_end(month_start)
    grouped: dict[date, list[JournalTrade]] = {}
    for trade in zero_dte_dashboard_trades(trades, symbol):
        opened_on = calendar_trade_open_date(trade)
        if opened_on is None:
            continue
        if not month_start <= opened_on <= end:
            continue
        grouped.setdefault(opened_on, []).append(trade)
    for rows in grouped.values():
        rows.sort(key=lambda item: (item.opened_at, item.strategy_type, item.strikes, item.trade_id))
    return grouped


def build_zero_dte_calendar(trades: list[JournalTrade], month_start: date, symbol: str = "SPX") -> ZeroDteCalendar:
    grouped = spx_zero_dte_trades_for_month(trades, month_start, symbol)
    cal = calendar.Calendar(firstweekday=calendar.MONDAY)
    weeks: list[tuple[ZeroDteCalendarDay, ...]] = []
    for week in cal.monthdatescalendar(month_start.year, month_start.month):
        days: list[ZeroDteCalendarDay] = []
        for day in week:
            rows = tuple(grouped.get(day, [])) if day.month == month_start.month else ()
            realised = round(sum(float(trade.realised_pnl or 0) for trade in rows if trade.realised_pnl is not None), 2)
            unknown = sum(1 for trade in rows if trade.realised_pnl is None)
            days.append(ZeroDteCalendarDay(day, day.month == month_start.month, rows, realised, unknown))
        weeks.append(tuple(days))
    return ZeroDteCalendar(symbol.upper(), month_start, tuple(weeks))


def zero_dte_week_total(week: tuple[ZeroDteCalendarDay, ...]) -> float:
    return round(sum(day.realised_pnl for day in week if day.in_month), 2)


def zero_dte_performance_sort_key(trade: JournalTrade) -> tuple[datetime, str]:
    opened_at = parse_opened_at(trade.opened_at)
    if opened_at is None:
        opened_at = datetime.max.replace(tzinfo=timezone.utc)
    elif opened_at.tzinfo is None:
        opened_at = opened_at.replace(tzinfo=timezone.utc)
    else:
        opened_at = opened_at.astimezone(timezone.utc)
    return opened_at, trade.trade_id


def zero_dte_performance(trades: list[JournalTrade]) -> ZeroDtePerformance:
    ordered = sorted(trades, key=zero_dte_performance_sort_key)
    tracked_dates = [opened_on for trade in ordered if (opened_on := calendar_trade_open_date(trade)) is not None]
    known = [(trade, float(trade.realised_pnl)) for trade in ordered if trade.realised_pnl is not None]
    pnls = [pnl for _, pnl in known]
    winners = [pnl for pnl in pnls if pnl > 0]
    losers = [pnl for pnl in pnls if pnl < 0]

    equity = 0.0
    equity_peak = 0.0
    max_drawdown = 0.0
    losing_streak = 0
    max_losing_streak = 0
    for pnl in pnls:
        equity += pnl
        equity_peak = max(equity_peak, equity)
        max_drawdown = max(max_drawdown, equity_peak - equity)
        losing_streak = losing_streak + 1 if pnl < 0 else 0
        max_losing_streak = max(max_losing_streak, losing_streak)

    risk_rows = [
        (trade, pnl)
        for trade, pnl in known
        if trade.max_risk is not None and float(trade.max_risk) > 0
    ]
    total_risk = sum(float(trade.max_risk) for trade, _ in risk_rows)
    risk_pnl = sum(pnl for _, pnl in risk_rows)
    gross_profit = sum(winners)
    gross_loss = abs(sum(losers))
    if gross_loss:
        profit_factor = gross_profit / gross_loss
    elif gross_profit:
        profit_factor = math.inf
    else:
        profit_factor = None

    return ZeroDtePerformance(
        total_trades=len(ordered),
        known_trade_count=len(known),
        start_date=min(tracked_dates) if tracked_dates else None,
        end_date=max(tracked_dates) if tracked_dates else None,
        net_pnl=round(sum(pnls), 2) if pnls else None,
        win_rate=(len(winners) / len(pnls)) if pnls else None,
        average_pnl=(sum(pnls) / len(pnls)) if pnls else None,
        average_winner=(sum(winners) / len(winners)) if winners else None,
        average_loser=(sum(losers) / len(losers)) if losers else None,
        profit_factor=profit_factor,
        return_on_risk=(risk_pnl / total_risk) if total_risk else None,
        max_drawdown=round(max_drawdown, 2) if pnls else None,
        max_losing_streak=max_losing_streak if pnls else None,
    )


def zero_dte_performance_by_filter(
    trades: list[JournalTrade],
    month_start: date,
) -> dict[str, dict[str, ZeroDtePerformance]]:
    month_finish = month_end(month_start)
    summaries: dict[str, dict[str, ZeroDtePerformance]] = {}
    for filter_name in ("ALL", "SPX", "RUT"):
        filtered = [
            trade
            for trade in trades
            if filter_name == "ALL" or zero_dte_display_symbol(trade.symbol) == filter_name
        ]
        month_rows = [
            trade
            for trade in filtered
            if (opened_on := calendar_trade_open_date(trade)) is not None
            and month_start <= opened_on <= month_finish
        ]
        summaries[filter_name] = {
            "month": zero_dte_performance(month_rows),
            "all": zero_dte_performance(filtered),
        }
    return summaries


def pnl_class(value: float | None) -> str:
    if value is None:
        return "unknown"
    if value > 0:
        return "profit"
    if value < 0:
        return "loss"
    return "flat"


def zero_dte_display_symbol(symbol: str) -> str:
    target = symbol.upper()
    if target in {"SPX", "SPXW"}:
        return "SPX"
    if target in {"RUT", "RUTW"}:
        return "RUT"
    return target


def render_zero_dte_trade(trade: JournalTrade, card_id: str | None = None) -> str:
    pnl = format_money(trade.realised_pnl)
    symbol = zero_dte_display_symbol(trade.symbol)
    label = f"{pnl} - {symbol}"
    pnl_value = "" if trade.realised_pnl is None else f"{float(trade.realised_pnl):.2f}"
    known = str(trade.realised_pnl is not None).lower()
    content = f"<em class=\"{pnl_class(trade.realised_pnl)}\">{html.escape(label)}</em>"
    if card_id:
        content = (
            f'<button type="button" class="trade-card-link" data-open-trade-card="{html.escape(card_id)}" '
            f'aria-label="Open trade card for {html.escape(label)}">{content}</button>'
        )
    return (
        f"<li class=\"trade-result\" data-symbol=\"{html.escape(symbol)}\" data-pnl=\"{pnl_value}\" data-known=\"{known}\">"
        f"{content}"
        "</li>"
    )


def render_zero_dte_day(day: ZeroDteCalendarDay, trade_card_links: dict[str, str] | None = None) -> str:
    classes = ["day"]
    if not day.in_month:
        classes.append("outside")
    if day.in_month and day.trade_count:
        classes.append("active")
    links = trade_card_links or {}
    trade_items = "".join(render_zero_dte_trade(trade, links.get(trade.trade_id)) for trade in day.trades)
    unknown_hidden = "" if day.unknown_pnl_count else " hidden"
    unknown = f"<span class=\"unknown-note\" data-day-unresolved{unknown_hidden}>{day.unknown_pnl_count} unresolved</span>"
    pnl_text = html.escape(format_money(day.realised_pnl)) if day.in_month else "&nbsp;"
    return (
        f"<section class=\"{' '.join(classes)}\" data-dashboard-day>"
        f"<header><span>{day.day.day}</span><strong data-day-net class=\"{pnl_class(day.realised_pnl)}\">{pnl_text}</strong></header>"
        f"<ul>{trade_items}</ul>"
        f"<footer><span data-day-count>{day.trade_count} trade{'s' if day.trade_count != 1 else ''}</span>{unknown}</footer>"
        "</section>"
    )


def dashboard_detail_action_label(action: str) -> str:
    return {
        "SELL_TO_OPEN": "Sell to open",
        "BUY_TO_OPEN": "Buy to open",
        "BUY_TO_CLOSE": "Buy to close",
        "SELL_TO_CLOSE": "Sell to close",
        "CASH_SETTLED_ASSIGNMENT": "Cash assignment",
        "CASH_SETTLED_EXERCISE": "Cash exercise",
        "EXPIRATION": "Expired",
    }.get(action, action.replace("_", " ").title())


def dashboard_detail_leg_sort_key(leg: DashboardTransactionLeg) -> tuple[int, float]:
    priority = {
        "SELL_TO_OPEN": 0,
        "BUY_TO_OPEN": 1,
        "BUY_TO_CLOSE": 0,
        "SELL_TO_CLOSE": 1,
        "CASH_SETTLED_ASSIGNMENT": 0,
        "CASH_SETTLED_EXERCISE": 1,
        "EXPIRATION": 1,
    }
    return priority.get(leg.action, 9), leg.strike


def render_dashboard_detail_legs(legs: tuple[DashboardTransactionLeg, ...]) -> str:
    if not legs:
        return '<span class="detail-unresolved">Exit not found in export</span>'
    rendered: list[str] = []
    for leg in sorted(legs, key=dashboard_detail_leg_sort_key):
        option_code = "P" if leg.option_type == "put" else "C"
        strike = format_strike(leg.strike)
        action = dashboard_detail_action_label(leg.action)
        rendered.append(
            '<span class="detail-leg">'
            f"<strong>{html.escape(action)}</strong> {leg.quantity} × {html.escape(strike)}{option_code} @ ${leg.price:,.2f}"
            f"<small>{html.escape(format_money(leg.cashflow))} leg cashflow</small>"
            "</span>"
        )
    return "".join(rendered)


def dashboard_detail_price(value: float | None, quantity: int, signed: bool = False) -> str:
    if value is None:
        return "UNRESOLVED"
    per_contract = abs(value) / (max(abs(quantity), 1) * CONTRACT_MULTIPLIER)
    amount = format_money(abs(value)) if signed else f"${abs(value):,.0f}"
    return f"{amount} (${per_contract:,.2f})"


def dashboard_detail_timestamp(value: datetime) -> str:
    offset = value.strftime("%z")
    offset_label = f"{offset[:3]}:{offset[3:]}" if len(offset) == 5 else offset
    return f"{value:%H:%M:%S} {offset_label}".strip()


def render_dashboard_trade_detail(detail: DashboardTradeDetail, card_id: str) -> str:
    opened_at = datetime.fromisoformat(detail.opened_at)
    closed_at = datetime.fromisoformat(detail.closed_at) if detail.closed_at else None
    quantity = detail.entry_legs[0].quantity if detail.entry_legs else 1
    strategy_label = detail.strategy_type.replace("-", " ").title()
    if detail.exit_cost is not None:
        exit_value = dashboard_detail_price(detail.exit_cost, quantity)
    elif detail.exit_credit is not None:
        exit_value = f"Credit {dashboard_detail_price(detail.exit_credit, quantity, signed=True)}"
    elif detail.exit_source == "EXPIRATION" and detail.exit_legs:
        exit_value = "Expired ($0)"
    else:
        exit_value = "UNRESOLVED"
    gross_pnl = format_money(detail.gross_pnl)
    dashboard_basis_pnl = format_money(detail.dashboard_basis_pnl)
    dashboard_pnl = format_money(detail.dashboard_pnl)
    net_pnl = format_money(detail.net_pnl)
    status_label = {"MATCH": "MATCH", "DIFF": "CHECK", "UNRESOLVED": "UNRESOLVED"}.get(detail.match_status, detail.match_status)
    entry_time = dashboard_detail_timestamp(opened_at)
    exit_time = dashboard_detail_timestamp(closed_at) if closed_at else "Unknown time"
    exit_order = detail.exit_order_id or "Not found"
    adjustment_html = (
        f"<span class=\"detail-order\">Butterfly adjustment</span>{render_dashboard_detail_legs(detail.adjustment_legs)}"
        if detail.adjustment_legs
        else ""
    )
    return (
        f'<tr class="dashboard-detail" data-detail-symbol="{html.escape(detail.symbol)}">'
        "<td>"
        f"<strong>{opened_at:%d %b %Y}</strong><span class=\"detail-entry-time\">Entered {html.escape(entry_time)}</span>"
        f"<small>{html.escape(detail.symbol)} · {html.escape(strategy_label)}</small>"
        f"<small>{html.escape(detail.strikes)}</small>"
        "</td>"
        "<td>"
        f"{render_dashboard_detail_legs(detail.entry_legs)}"
        f"<span class=\"detail-order\">Entry order {html.escape(detail.entry_order_id)}</span>"
        f"{adjustment_html}"
        "</td>"
        f"<td class=\"money-cell profit\"><strong>{html.escape(dashboard_detail_price(detail.entry_credit, quantity, signed=True))}</strong></td>"
        "<td>"
        f"{render_dashboard_detail_legs(detail.exit_legs)}"
        f"<span class=\"detail-order\">Exited {html.escape(exit_time)} · {html.escape(detail.exit_source.replace('_', ' ').title())} · {html.escape(exit_order)}</span>"
        "</td>"
        f"<td class=\"money-cell\"><strong>{html.escape(exit_value)}</strong></td>"
        "<td class=\"money-cell\">"
        f"<strong class=\"{pnl_class(detail.gross_pnl)}\">{html.escape(gross_pnl)}</strong>"
        f"<small>Costs {html.escape(format_money(-detail.transaction_costs))}</small>"
        f"<small>Net {html.escape(net_pnl)}</small>"
        f"<small>Dashboard basis {html.escape(dashboard_basis_pnl)}</small>"
        "</td>"
        f"<td class=\"money-cell\"><strong class=\"{pnl_class(detail.dashboard_pnl)}\">{html.escape(dashboard_pnl)}</strong></td>"
        f'<td><span class="detail-status {detail.match_status.lower()}">{html.escape(status_label)}</span>'
        f'<button type="button" class="detail-card-link" data-open-trade-card="{html.escape(card_id)}">View card</button></td>'
        "</tr>"
    )


def dashboard_detail_key(detail: DashboardTradeDetail) -> tuple[str, str, str, str]:
    return (
        datetime.fromisoformat(detail.opened_at).date().isoformat(),
        detail.symbol,
        detail.strategy_type,
        detail.strikes,
    )


def dashboard_trade_card_links(
    dashboard: ZeroDteCalendar,
    trade_details: list[DashboardTradeDetail],
) -> dict[str, str]:
    cards_by_key: dict[tuple[str, str, str, str], list[str]] = {}
    for detail in trade_details:
        cards_by_key.setdefault(dashboard_detail_key(detail), []).append(dashboard_trade_card_id(detail))
    links: dict[str, str] = {}
    for week in dashboard.weeks:
        for day in week:
            for trade in day.trades:
                key = journal_trade_key(trade)
                matching_cards = cards_by_key.get(key, []) if key else []
                if matching_cards:
                    links[trade.trade_id] = matching_cards.pop(0)
    return links


def render_dashboard_trade_card(detail: DashboardTradeDetail, screenshot_url: str | None = None) -> str:
    card_id = dashboard_trade_card_id(detail)
    opened_at = datetime.fromisoformat(detail.opened_at)
    quantity = detail.entry_legs[0].quantity if detail.entry_legs else 1
    if detail.exit_cost is not None:
        close_value = dashboard_detail_price(detail.exit_cost, quantity)
    elif detail.exit_credit is not None:
        close_value = f"Credit {dashboard_detail_price(detail.exit_credit, quantity, signed=True)}"
    elif detail.exit_source == "EXPIRATION" and detail.exit_legs:
        close_value = "Expired ($0)"
    else:
        close_value = "UNRESOLVED"
    result = format_money(detail.dashboard_pnl)
    image = (
        f'<img data-trade-screenshot src="{html.escape(screenshot_url)}" alt="Screenshot for {html.escape(detail.symbol)} trade on {opened_at:%d %B %Y}">'
        if screenshot_url
        else '<img data-trade-screenshot alt="Trade screenshot" hidden>'
    )
    placeholder_hidden = " hidden" if screenshot_url else ""
    strategy_label = detail.strategy_type.replace("-", " ").title()
    adjustment_metric = (
        f'<div><span>Butterfly adjustment</span><strong>{html.escape(format_money(sum(leg.cashflow for leg in detail.adjustment_legs)))}</strong></div>'
        if detail.adjustment_legs
        else ""
    )
    return (
        f'<article class="trade-card" data-trade-card-id="{html.escape(card_id)}" data-trade-card-symbol="{html.escape(detail.symbol)}" hidden>'
        '<button type="button" class="trade-card-back" data-close-trade-card>← Back to dashboard</button>'
        '<div class="trade-card-header">'
        f'<div><span class="trade-card-kicker">{html.escape(strategy_label)}</span><h2>{html.escape(detail.symbol)} trade</h2>'
        f'<p>{html.escape(detail.strikes)} · Entered {html.escape(dashboard_detail_timestamp(opened_at))}</p></div>'
        f'<strong class="trade-card-result {pnl_class(detail.dashboard_pnl)}">{html.escape(result)}</strong>'
        '</div>'
        '<div class="trade-card-layout"><section class="trade-card-metrics" aria-label="Trade metrics">'
        f'<div><span>Index</span><strong>{html.escape(detail.symbol)}</strong></div>'
        f'<div><span>Date</span><strong>{opened_at:%d %B %Y}</strong></div>'
        f'<div><span>Credit collected</span><strong class="profit">{html.escape(dashboard_detail_price(detail.entry_credit, quantity, signed=True))}</strong></div>'
        f'<div><span>Cost to close</span><strong>{html.escape(close_value)}</strong></div>'
        f'{adjustment_metric}'
        f'<div class="trade-card-result-metric"><span>Trade result</span><strong class="{pnl_class(detail.dashboard_pnl)}">{html.escape(result)}</strong></div>'
        f'<div class="trade-card-note"><label for="trade-note-{html.escape(card_id)}">Trade notes</label>'
        f'<textarea id="trade-note-{html.escape(card_id)}" data-trade-note data-card-id="{html.escape(card_id)}" maxlength="16000" placeholder="Add a quick comment about this trade…"></textarea>'
        '<span data-note-status>Saved automatically</span></div>'
        '</section><section class="trade-screenshot-panel">'
        '<div class="trade-screenshot-frame">'
        f'{image}<div data-screenshot-placeholder{placeholder_hidden}><strong>No screenshot attached</strong><span>Add the chart or order screenshot for this trade.</span></div>'
        '</div><div class="trade-screenshot-actions">'
        f'<label class="attach-screenshot">Attach screenshot<input type="file" accept="image/png,image/jpeg,image/webp,image/gif" data-screenshot-input data-card-id="{html.escape(card_id)}"></label>'
        '<span data-screenshot-status>PNG, JPEG, WebP or GIF · maximum 15 MB</span>'
        '</div></section></div></article>'
    )


def zero_dte_tracking_range(summary: ZeroDtePerformance) -> str:
    start = summary.start_date
    end = summary.end_date
    if start is None or end is None:
        return "No tracked trades"
    if start == end:
        return f"{start.day} {start:%b %Y}"
    if start.year == end.year and start.month == end.month:
        return f"{start.day}–{end.day} {start:%b %Y}"
    if start.year == end.year:
        return f"{start.day} {start:%b}–{end.day} {end:%b %Y}"
    return f"{start.day} {start:%b %Y}–{end.day} {end:%b %Y}"


def zero_dte_performance_display(summary: ZeroDtePerformance) -> dict[str, object]:
    average_pair = "—"
    if summary.average_winner is not None or summary.average_loser is not None:
        winner = format_money(summary.average_winner, "—")
        loser = format_money(summary.average_loser, "—")
        average_pair = f"{winner} / {loser}"
    if summary.profit_factor is None:
        profit_factor = "—"
        profit_factor_class = "unknown"
    elif math.isinf(summary.profit_factor):
        profit_factor = "∞"
        profit_factor_class = "profit"
    else:
        profit_factor = f"{summary.profit_factor:.2f}"
        profit_factor_class = pnl_class(summary.profit_factor - 1)
    drawdown = (
        "—"
        if summary.max_drawdown is None
        else "$0"
        if summary.max_drawdown == 0
        else f"-${summary.max_drawdown:,.0f}"
    )
    losing_streak = (
        "—"
        if summary.max_losing_streak is None
        else f"{summary.max_losing_streak} trade{'s' if summary.max_losing_streak != 1 else ''}"
    )
    metrics = {
        "net_pnl": {
            "text": format_money(summary.net_pnl, "—"),
            "tone": pnl_class(summary.net_pnl),
        },
        "win_rate": {
            "text": "—" if summary.win_rate is None else f"{summary.win_rate:.1%}",
            "tone": "flat" if summary.win_rate is not None else "unknown",
        },
        "average_pnl": {
            "text": format_money(summary.average_pnl, "—"),
            "tone": pnl_class(summary.average_pnl),
        },
        "average_win_loss": {
            "text": average_pair,
            "tone": "flat" if summary.average_winner is not None or summary.average_loser is not None else "unknown",
        },
        "profit_factor": {
            "text": profit_factor,
            "tone": profit_factor_class,
        },
        "return_on_risk": {
            "text": "—" if summary.return_on_risk is None else f"{summary.return_on_risk:.1%}",
            "tone": pnl_class(summary.return_on_risk),
        },
        "max_drawdown": {
            "text": drawdown,
            "tone": "loss" if summary.max_drawdown else "flat" if summary.max_drawdown == 0 else "unknown",
        },
        "max_losing_streak": {
            "text": losing_streak,
            "tone": "loss" if summary.max_losing_streak else "flat" if summary.max_losing_streak == 0 else "unknown",
        },
    }
    return {
        "coverage": f"{summary.known_trade_count}/{summary.total_trades} known",
        "range": zero_dte_tracking_range(summary),
        "metrics": metrics,
    }


def zero_dte_performance_payload(
    summaries: dict[str, dict[str, ZeroDtePerformance]],
) -> dict[str, dict[str, dict[str, object]]]:
    return {
        filter_name: {
            period: zero_dte_performance_display(summary)
            for period, summary in periods.items()
        }
        for filter_name, periods in summaries.items()
    }


def zero_dte_analysis_group(label: str, trades: list[JournalTrade]) -> dict[str, object]:
    summary = zero_dte_performance(trades)
    return {
        "label": label,
        "trades": summary.known_trade_count,
        "net_pnl": summary.net_pnl,
        "win_rate": summary.win_rate,
        "average_pnl": summary.average_pnl,
        "profit_factor": "∞" if summary.profit_factor is not None and math.isinf(summary.profit_factor) else summary.profit_factor,
    }


def zero_dte_deep_analysis(trades: list[JournalTrade]) -> dict[str, object]:
    ordered = sorted(trades, key=zero_dte_performance_sort_key)
    known = [(trade, float(trade.realised_pnl)) for trade in ordered if trade.realised_pnl is not None]
    pnls = [pnl for _, pnl in known]
    winners = [pnl for pnl in pnls if pnl > 0]
    losers = [pnl for pnl in pnls if pnl < 0]
    breakevens = [pnl for pnl in pnls if pnl == 0]
    summary = zero_dte_performance(ordered)

    sorted_pnls = sorted(pnls)
    middle = len(sorted_pnls) // 2
    median_pnl = (
        None
        if not sorted_pnls
        else sorted_pnls[middle]
        if len(sorted_pnls) % 2
        else (sorted_pnls[middle - 1] + sorted_pnls[middle]) / 2
    )
    payoff_ratio = (
        (sum(winners) / len(winners)) / abs(sum(losers) / len(losers))
        if winners and losers
        else None
    )
    recovery_factor = (
        summary.net_pnl / summary.max_drawdown
        if summary.net_pnl is not None and summary.max_drawdown
        else None
    )

    current_streak_kind = "none"
    current_streak = 0
    if pnls:
        current_sign = 1 if pnls[-1] > 0 else -1 if pnls[-1] < 0 else 0
        current_streak_kind = "wins" if current_sign > 0 else "losses" if current_sign < 0 else "breakeven"
        for pnl in reversed(pnls):
            sign = 1 if pnl > 0 else -1 if pnl < 0 else 0
            if sign != current_sign:
                break
            current_streak += 1

    risk_rows = [
        (trade, pnl)
        for trade, pnl in known
        if trade.max_risk is not None and float(trade.max_risk) > 0
    ]
    average_trade_return = (
        sum(pnl / float(trade.max_risk) for trade, pnl in risk_rows) / len(risk_rows)
        if risk_rows
        else None
    )

    daily_pnls: dict[date, float] = {}
    monthly_trades: dict[str, list[JournalTrade]] = {}
    equity_curve: list[dict[str, object]] = []
    cumulative = 0.0
    peak = 0.0
    for trade, pnl in known:
        opened_on = calendar_trade_open_date(trade)
        if opened_on is None:
            continue
        daily_pnls[opened_on] = daily_pnls.get(opened_on, 0.0) + pnl
        monthly_trades.setdefault(opened_on.strftime("%Y-%m"), []).append(trade)
        cumulative += pnl
        peak = max(peak, cumulative)
        equity_curve.append(
            {
                "date": opened_on.isoformat(),
                "pnl": round(pnl, 2),
                "equity": round(cumulative, 2),
                "drawdown": round(cumulative - peak, 2),
            }
        )

    daily_values = list(daily_pnls.values())
    monthly = []
    for month_key, rows in sorted(monthly_trades.items()):
        month_summary = zero_dte_performance(rows)
        monthly.append(
            {
                "month": month_key,
                "label": datetime.strptime(month_key, "%Y-%m").strftime("%b %Y"),
                "trades": month_summary.known_trade_count,
                "net_pnl": month_summary.net_pnl,
                "win_rate": month_summary.win_rate,
                "average_pnl": month_summary.average_pnl,
                "profit_factor": (
                    "∞"
                    if month_summary.profit_factor is not None and math.isinf(month_summary.profit_factor)
                    else month_summary.profit_factor
                ),
            }
        )

    weekday_rows = []
    for weekday_index, weekday_label in enumerate(("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")):
        rows = [trade for trade, _ in known if calendar_trade_open_date(trade).weekday() == weekday_index]
        weekday_rows.append(zero_dte_analysis_group(weekday_label, rows))

    symbol_rows = [
        zero_dte_analysis_group(symbol, [trade for trade, _ in known if zero_dte_display_symbol(trade.symbol) == symbol])
        for symbol in ("SPX", "RUT")
        if any(zero_dte_display_symbol(trade.symbol) == symbol for trade, _ in known)
    ]
    strategies = sorted({trade.strategy_type for trade, _ in known})
    strategy_rows = [
        zero_dte_analysis_group(
            strategy.replace("-", " ").title(),
            [trade for trade, _ in known if trade.strategy_type == strategy],
        )
        for strategy in strategies
    ]

    return {
        "coverage": f"{len(known)}/{len(ordered)} known",
        "range": zero_dte_tracking_range(summary),
        "metrics": {
            "net_pnl": summary.net_pnl,
            "profit_factor": "∞" if summary.profit_factor is not None and math.isinf(summary.profit_factor) else summary.profit_factor,
            "expectancy": summary.average_pnl,
            "record": f"{len(winners)}W / {len(losers)}L / {len(breakevens)}BE",
            "payoff_ratio": payoff_ratio,
            "median_pnl": median_pnl,
            "best_trade": max(pnls) if pnls else None,
            "worst_trade": min(pnls) if pnls else None,
            "max_drawdown": summary.max_drawdown,
            "recovery_factor": recovery_factor,
            "max_losing_streak": summary.max_losing_streak,
            "current_streak": f"{current_streak} {current_streak_kind}",
            "risk_coverage": f"{len(risk_rows)}/{len(known)} known P/L trades",
            "average_trade_return": average_trade_return,
        },
        "daily": {
            "active_days": len(daily_values),
            "profitable_day_rate": (
                sum(value > 0 for value in daily_values) / len(daily_values) if daily_values else None
            ),
            "average_pnl": sum(daily_values) / len(daily_values) if daily_values else None,
            "best_pnl": max(daily_values) if daily_values else None,
            "worst_pnl": min(daily_values) if daily_values else None,
        },
        "equity_curve": equity_curve,
        "monthly": monthly,
        "breakdowns": {
            "index": symbol_rows,
            "strategy": strategy_rows,
            "weekday": weekday_rows,
        },
    }


def zero_dte_analysis_payload(trades: list[JournalTrade]) -> dict[str, dict[str, object]]:
    return {
        filter_name: zero_dte_deep_analysis(
            [
                trade
                for trade in trades
                if filter_name == "ALL" or zero_dte_display_symbol(trade.symbol) == filter_name
            ]
        )
        for filter_name in ("ALL", "SPX", "RUT")
    }


def render_zero_dte_performance_cell(
    payload: dict[str, dict[str, object]],
    period: str,
    metric: str,
) -> str:
    value = payload[period]["metrics"][metric]
    return (
        f'<td data-performance-period="{period}" data-performance-metric="{metric}" '
        f'class="{value["tone"]}">{html.escape(str(value["text"]))}</td>'
    )


def render_zero_dte_dashboard_html(
    dashboard: ZeroDteCalendar,
    trade_details: list[DashboardTradeDetail] | None = None,
    transaction_start: date | None = None,
    screenshot_urls: dict[str, str] | None = None,
    performance_trades: list[JournalTrade] | None = None,
) -> str:
    trade_details = sorted(trade_details or [], key=lambda detail: datetime.fromisoformat(detail.opened_at))
    screenshot_urls = screenshot_urls or {}
    if performance_trades is None:
        performance_trades = [
            trade
            for week in dashboard.weeks
            for day in week
            if day.in_month
            for trade in day.trades
        ]
    performance_summaries = zero_dte_performance_by_filter(performance_trades, dashboard.month_start)
    performance_payload = zero_dte_performance_payload(performance_summaries)
    analysis_payload = zero_dte_analysis_payload(performance_trades)
    default_performance = performance_payload["ALL"]
    performance_json = json.dumps(performance_payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    analysis_json = json.dumps(analysis_payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    trade_card_links = dashboard_trade_card_links(dashboard, trade_details)
    month_label = dashboard.month_start.strftime("%B %Y")
    previous_month = shift_dashboard_month(dashboard.month_start, -1)
    next_month = shift_dashboard_month(dashboard.month_start, 1)
    current_month = date.today().replace(day=1)
    week_headers = "".join(f"<div>{label}</div>" for label in ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun", "Week Net"])
    week_rows: list[str] = []
    for week in dashboard.weeks:
        day_cells = "".join(render_zero_dte_day(day, trade_card_links) for day in week)
        total = zero_dte_week_total(week)
        trades = sum(day.trade_count for day in week if day.in_month)
        unknown = sum(day.unknown_pnl_count for day in week if day.in_month)
        unresolved_hidden = "" if unknown else " hidden"
        week_rows.append(
            "<div class=\"week-row\">"
            f"{day_cells}"
            "<aside class=\"week-total\">"
            f"<span>Week Net</span><strong data-week-net class=\"{pnl_class(total)}\">{html.escape(format_money(total))}</strong>"
            f"<small data-week-count>{trades} trade{'s' if trades != 1 else ''}</small>"
            f"<span data-week-unresolved{unresolved_hidden}>{unknown} unresolved</span>"
            "</aside>"
            "</div>"
        )
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    detail_rows = "".join(
        render_dashboard_trade_detail(detail, dashboard_trade_card_id(detail)) for detail in trade_details
    )
    trade_cards = "".join(
        render_dashboard_trade_card(detail, screenshot_urls.get(dashboard_trade_card_id(detail)))
        for detail in trade_details
    )
    detail_start_label = transaction_start.strftime("%d %B %Y") if transaction_start else "the cached start date"
    performance_rows = "".join(
        "<tr>"
        f"<th scope=\"row\">{label}</th>"
        f"{render_zero_dte_performance_cell(default_performance, 'month', metric)}"
        f"{render_zero_dte_performance_cell(default_performance, 'all', metric)}"
        "</tr>"
        for metric, label in (
            ("net_pnl", "Net P/L"),
            ("win_rate", "Win rate"),
            ("average_pnl", "Average P/L per trade"),
            ("average_win_loss", "Average winner / loser"),
            ("profit_factor", "Profit factor"),
            ("return_on_risk", "Return on max risk"),
            ("max_drawdown", "Maximum drawdown"),
            ("max_losing_streak", "Maximum losing streak"),
        )
    )
    return f"""<!doctype html>
<html lang="en" data-upload-token="{DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER}">
<head>
  <meta charset="utf-8">
  <meta http-equiv="refresh" content="{INDEX_0DTE_DASHBOARD_REFRESH_SECONDS}">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(INDEX_0DTE_DASHBOARD_TITLE)} - {html.escape(month_label)}</title>
  <style>
    :root {{
      --bg: #f6f4ef;
      --surface: #ffffff;
      --ink: #1f2933;
      --muted: #667085;
      --line: #d6d3ca;
      --profit: #0b7a4b;
      --loss: #b42318;
      --flat: #475467;
      --accent: #2f5d8c;
      --warn: #b54708;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--ink);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      letter-spacing: 0;
    }}
    main {{
      width: min(1480px, calc(100vw - 32px));
      margin: 0 auto;
      padding: 24px 0 40px;
    }}
    .topbar {{
      display: flex;
      align-items: end;
      justify-content: space-between;
      gap: 16px;
      margin-bottom: 18px;
    }}
    h1 {{
      margin: 0;
      font-size: clamp(1.6rem, 2.3vw, 2.4rem);
      line-height: 1.1;
    }}
    .subtitle {{
      margin-top: 6px;
      color: var(--muted);
      font-size: .95rem;
    }}
    .topbar-actions {{
      display: flex;
      align-items: end;
      gap: 10px;
    }}
    .sync-control {{
      display: grid;
      justify-items: end;
      gap: 5px;
    }}
    .sync-control button {{
      border: 1px solid var(--accent);
      border-radius: 8px;
      background: var(--accent);
      color: #fff;
      padding: 9px 13px;
      font: inherit;
      font-size: .85rem;
      font-weight: 800;
      cursor: pointer;
      white-space: nowrap;
    }}
    .sync-control button:disabled {{
      cursor: wait;
      opacity: .6;
    }}
    .sync-control span {{
      max-width: 340px;
      color: var(--muted);
      font-size: .74rem;
      text-align: right;
    }}
    .sync-control span[data-state="success"] {{ color: var(--profit); }}
    .sync-control span[data-state="warning"] {{ color: var(--warn); }}
    .sync-control span[data-state="error"] {{ color: var(--loss); }}
    .filter-bar {{
      display: flex;
      align-items: center;
      gap: 6px;
      padding: 4px;
      border: 1px solid var(--line);
      background: var(--surface);
      border-radius: 8px;
    }}
    .filter-bar button {{
      border: 0;
      background: transparent;
      color: var(--muted);
      border-radius: 6px;
      padding: 8px 12px;
      font: inherit;
      font-size: .85rem;
      font-weight: 700;
      cursor: pointer;
    }}
    .filter-bar button[aria-pressed="true"] {{
      background: var(--accent);
      color: #fff;
    }}
    .filter-bar button:focus-visible {{
      outline: 3px solid color-mix(in srgb, var(--accent) 35%, transparent);
      outline-offset: 1px;
    }}
    .dashboard-tabs {{
      display: flex;
      gap: 4px;
      margin-bottom: 18px;
      border-bottom: 1px solid var(--line);
    }}
    .dashboard-tabs button {{
      border: 0;
      border-bottom: 3px solid transparent;
      background: transparent;
      color: var(--muted);
      padding: 10px 14px;
      font: inherit;
      font-weight: 750;
      cursor: pointer;
    }}
    .dashboard-tabs button[aria-selected="true"] {{
      border-bottom-color: var(--accent);
      color: var(--accent);
    }}
    .summary {{
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 10px;
      margin-bottom: 18px;
    }}
    .month-navigation {{
      display: grid;
      grid-template-columns: minmax(120px, 1fr) auto minmax(120px, 1fr);
      align-items: center;
      gap: 12px;
      margin-bottom: 14px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--surface);
      padding: 10px 12px;
    }}
    .month-navigation h2 {{ margin: 0; font-size: 1.35rem; text-align: center; }}
    .month-navigation a {{
      color: var(--accent);
      font-size: .85rem;
      font-weight: 800;
      text-decoration: none;
    }}
    .month-navigation a:last-child {{ text-align: right; }}
    .month-navigation a:hover, .month-navigation a:focus-visible {{ text-decoration: underline; }}
    .current-month-link {{ display: block; margin-top: 3px; text-align: center; font-size: .72rem !important; }}
    .metric {{
      border: 1px solid var(--line);
      background: var(--surface);
      border-radius: 8px;
      padding: 12px 14px;
      min-width: 0;
    }}
    .metric span, .week-total span, .day footer {{
      display: block;
      color: var(--muted);
      font-size: .78rem;
      line-height: 1.25;
    }}
    .metric strong {{
      display: block;
      margin-top: 4px;
      font-size: 1.35rem;
    }}
    .performance-panel {{
      margin-bottom: 18px;
      border: 1px solid var(--line);
      background: var(--surface);
      border-radius: 8px;
      overflow: hidden;
    }}
    .performance-heading {{
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 16px;
      padding: 13px 15px;
      border-bottom: 1px solid var(--line);
    }}
    .performance-heading h3 {{ margin: 0; font-size: 1rem; }}
    .performance-heading p {{ margin: 0; color: var(--muted); font-size: .78rem; }}
    .performance-wrap {{ overflow-x: auto; }}
    .performance-table {{
      width: 100%;
      min-width: 680px;
      border-collapse: collapse;
      table-layout: fixed;
    }}
    .performance-table th, .performance-table td {{
      padding: 10px 14px;
      border-top: 1px solid #ece9e1;
      text-align: right;
      vertical-align: middle;
    }}
    .performance-table thead th {{
      border-top: 0;
      background: #f8f7f3;
      color: #344054;
    }}
    .performance-table thead th:first-child, .performance-table tbody th {{
      width: 36%;
      text-align: left;
    }}
    .performance-table thead strong, .performance-table thead small {{
      display: block;
    }}
    .performance-table thead small {{
      margin-top: 3px;
      color: var(--muted);
      font-size: .72rem;
      font-weight: 600;
    }}
    .performance-table tbody th {{
      color: var(--muted);
      font-size: .78rem;
      font-weight: 700;
    }}
    .performance-table tbody td {{
      font-size: .95rem;
      font-weight: 800;
      white-space: nowrap;
    }}
    .analysis-header {{
      display: flex;
      align-items: end;
      justify-content: space-between;
      gap: 18px;
      margin-bottom: 14px;
    }}
    .analysis-header h2, .analysis-section h3 {{ margin: 0; }}
    .analysis-header p, .analysis-section > p {{ margin: 5px 0 0; color: var(--muted); }}
    .analysis-coverage {{ color: var(--accent); font-size: .82rem; font-weight: 800; text-align: right; }}
    .analysis-grid {{
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 10px;
      margin-bottom: 18px;
    }}
    .analysis-grid .metric small {{ display: block; margin-top: 5px; color: var(--muted); font-size: .72rem; }}
    .analysis-section {{
      margin-bottom: 18px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--surface);
      padding: 15px;
    }}
    .analysis-charts {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }}
    .analysis-chart {{ min-width: 0; }}
    .analysis-chart h3 {{ margin: 0 0 10px; font-size: .95rem; }}
    .analysis-chart svg {{ width: 100%; height: 230px; display: block; overflow: visible; }}
    .analysis-chart .chart-frame {{ fill: #fbfaf7; stroke: var(--line); }}
    .analysis-chart .chart-zero {{ stroke: #98a2b3; stroke-width: 1; }}
    .analysis-chart .chart-line {{ fill: none; stroke: var(--accent); stroke-width: 2.5; }}
    .analysis-chart .chart-area {{ fill: color-mix(in srgb, var(--accent) 12%, transparent); }}
    .analysis-chart .chart-profit {{ fill: color-mix(in srgb, var(--profit) 72%, white); }}
    .analysis-chart .chart-loss {{ fill: color-mix(in srgb, var(--loss) 72%, white); }}
    .analysis-chart text {{ fill: var(--muted); font-size: 11px; }}
    .analysis-empty {{ color: var(--muted); font-size: .85rem; text-align: center; padding: 80px 20px; }}
    .analysis-daily {{ display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 10px; margin-top: 12px; }}
    .analysis-daily div {{ border-left: 3px solid var(--line); padding-left: 10px; }}
    .analysis-daily span, .analysis-daily strong {{ display: block; }}
    .analysis-daily span {{ color: var(--muted); font-size: .75rem; }}
    .analysis-daily strong {{ margin-top: 4px; font-size: 1.05rem; }}
    .analysis-tables {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }}
    .analysis-table-wrap {{ overflow-x: auto; }}
    .analysis-table-wrap h3 {{ margin: 0 0 8px; font-size: .95rem; }}
    .analysis-table {{ width: 100%; border-collapse: collapse; font-size: .78rem; }}
    .analysis-table th, .analysis-table td {{ padding: 8px 7px; border-top: 1px solid #ece9e1; text-align: right; white-space: nowrap; }}
    .analysis-table th:first-child, .analysis-table td:first-child {{ text-align: left; }}
    .analysis-table thead th {{ border-top: 0; color: var(--muted); font-size: .68rem; text-transform: uppercase; }}
    .analysis-table tbody td {{ font-weight: 700; }}
    .calendar-wrap {{
      overflow-x: auto;
      border: 1px solid var(--line);
      background: var(--surface);
      border-radius: 8px;
    }}
    .calendar {{
      min-width: 1080px;
    }}
    .weekday-row, .week-row {{
      display: grid;
      grid-template-columns: repeat(7, minmax(132px, 1fr)) minmax(132px, .82fr);
    }}
    .weekday-row {{
      position: sticky;
      top: 0;
      z-index: 1;
      background: #ebe7dc;
      border-bottom: 1px solid var(--line);
    }}
    .weekday-row div {{
      padding: 10px;
      color: #344054;
      font-weight: 700;
      font-size: .78rem;
      text-transform: uppercase;
    }}
    .week-row + .week-row {{
      border-top: 1px solid var(--line);
    }}
    .day, .week-total {{
      min-height: 116px;
      border-right: 1px solid var(--line);
      padding: 10px;
    }}
    .day header {{
      display: flex;
      justify-content: space-between;
      gap: 8px;
      align-items: center;
      margin-bottom: 8px;
    }}
    .day header span {{
      font-weight: 800;
    }}
    .day ul {{
      list-style: none;
      margin: 0;
      padding: 0;
      display: grid;
      gap: 6px;
    }}
    .day li {{
      display: flex;
      align-items: center;
      justify-content: flex-start;
      background: #f9fafb;
      padding: 5px 8px;
      border-radius: 6px;
      min-width: 0;
    }}
    .day li em {{
      font-style: normal;
      font-weight: 800;
      font-size: .95rem;
      white-space: nowrap;
    }}
    .trade-card-link {{
      width: 100%;
      border: 0;
      background: transparent;
      padding: 0;
      text-align: left;
      cursor: pointer;
    }}
    .trade-card-link:hover em, .trade-card-link:focus-visible em {{ text-decoration: underline; }}
    .trade-card-link:focus-visible {{ outline: 2px solid var(--accent); outline-offset: 4px; }}
    .day footer {{
      margin-top: 8px;
      min-height: 1rem;
    }}
    .outside {{
      background: #f2f1ec;
      color: #98a2b3;
    }}
    .active {{
      background: #fffefa;
    }}
    .week-total {{
      border-right: 0;
      background: #f5f8fb;
      display: flex;
      flex-direction: column;
      justify-content: center;
      gap: 6px;
    }}
    .week-total strong {{
      font-size: 1.35rem;
    }}
    .week-total small {{
      color: var(--muted);
    }}
    .profit {{ color: var(--profit); }}
    .loss {{ color: var(--loss); }}
    .flat {{ color: var(--flat); }}
    .unknown {{ color: var(--warn); }}
    .unknown-note {{
      color: var(--warn);
      margin-top: 2px;
    }}
    .details-heading {{
      display: flex;
      align-items: end;
      justify-content: space-between;
      gap: 16px;
      margin-bottom: 12px;
    }}
    .details-heading h2 {{ margin: 0; }}
    .details-heading p {{
      margin: 4px 0 0;
      color: var(--muted);
      font-size: .9rem;
    }}
    .details-heading strong {{ color: var(--accent); }}
    .details-table-wrap {{
      overflow-x: auto;
      border: 1px solid var(--line);
      background: var(--surface);
      border-radius: 8px;
    }}
    .details-table {{
      width: 100%;
      min-width: 1260px;
      border-collapse: collapse;
      font-size: .86rem;
    }}
    .details-table th {{
      padding: 10px;
      background: #ebe7dc;
      color: #344054;
      font-size: .72rem;
      text-align: left;
      text-transform: uppercase;
      letter-spacing: .03em;
    }}
    .details-table td {{
      padding: 11px 10px;
      border-top: 1px solid var(--line);
      vertical-align: top;
    }}
    .details-table td > strong, .details-table td > small {{ display: block; }}
    .details-table td > small {{ margin-top: 3px; color: var(--muted); }}
    .detail-entry-time {{
      display: block;
      margin: 4px 0 6px;
      color: var(--accent);
      font-weight: 800;
      white-space: nowrap;
    }}
    .detail-leg {{
      display: block;
      white-space: nowrap;
      margin-bottom: 7px;
    }}
    .detail-leg small, .detail-order {{
      display: block;
      margin-top: 2px;
      color: var(--muted);
      font-size: .75rem;
    }}
    .detail-order {{ margin-top: 9px; }}
    .money-cell {{ white-space: nowrap; }}
    .money-cell strong, .money-cell small {{ display: block; }}
    .money-cell small {{ margin-top: 4px; color: var(--muted); }}
    .detail-status {{
      display: inline-block;
      border-radius: 999px;
      padding: 4px 8px;
      font-size: .7rem;
      font-weight: 800;
    }}
    .detail-status.match {{ background: #dcfae6; color: var(--profit); }}
    .detail-status.diff {{ background: #fee4e2; color: var(--loss); }}
    .detail-status.unresolved {{ background: #fef0c7; color: var(--warn); }}
    .detail-unresolved {{ color: var(--warn); }}
    .detail-card-link {{
      display: block;
      margin-top: 9px;
      border: 1px solid var(--accent);
      border-radius: 6px;
      background: transparent;
      color: var(--accent);
      padding: 5px 8px;
      font: inherit;
      font-size: .75rem;
      font-weight: 800;
      cursor: pointer;
    }}
    .details-empty {{
      padding: 28px;
      color: var(--muted);
      text-align: center;
    }}
    body.trade-card-open .topbar, body.trade-card-open .dashboard-tabs {{ display: none; }}
    .trade-card {{
      width: min(1120px, 100%);
      margin: 0 auto;
    }}
    .trade-card-back {{
      border: 0;
      background: transparent;
      color: var(--accent);
      padding: 0;
      font: inherit;
      font-weight: 800;
      cursor: pointer;
    }}
    .trade-card-header {{
      display: flex;
      justify-content: space-between;
      align-items: end;
      gap: 20px;
      margin: 28px 0 18px;
    }}
    .trade-card-header h2 {{ margin: 3px 0 0; font-size: clamp(1.8rem, 3vw, 2.6rem); }}
    .trade-card-header p {{ margin: 7px 0 0; color: var(--muted); }}
    .trade-card-kicker {{ color: var(--accent); font-size: .78rem; font-weight: 850; text-transform: uppercase; }}
    .trade-card-result {{ font-size: clamp(1.8rem, 3vw, 2.6rem); white-space: nowrap; }}
    .trade-card-layout {{
      display: grid;
      grid-template-columns: minmax(280px, .72fr) minmax(420px, 1.28fr);
      gap: 18px;
    }}
    .trade-card-metrics {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 10px;
      align-content: start;
    }}
    .trade-card-metrics > div {{
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--surface);
      padding: 16px;
    }}
    .trade-card-metrics span {{ display: block; color: var(--muted); font-size: .78rem; }}
    .trade-card-metrics strong {{ display: block; margin-top: 7px; font-size: 1.15rem; }}
    .trade-card-metrics .trade-card-result-metric {{ grid-column: 1 / -1; }}
    .trade-card-metrics .trade-card-result-metric strong {{ font-size: 1.7rem; }}
    .trade-card-metrics .trade-card-note {{ grid-column: 1 / -1; }}
    .trade-card-note label {{ display: block; margin-bottom: 8px; color: var(--text); font-size: .82rem; font-weight: 750; }}
    .trade-card-note textarea {{
      width: 100%; min-height: 120px; resize: vertical; box-sizing: border-box;
      border: 1px solid var(--line); border-radius: 6px; padding: 11px 12px;
      background: #fff; color: var(--text); font: inherit; line-height: 1.45;
    }}
    .trade-card-note textarea:focus {{ outline: 2px solid var(--accent); outline-offset: 1px; }}
    .trade-card-note [data-note-status] {{ margin-top: 7px; color: var(--muted); font-size: .75rem; }}
    .trade-screenshot-panel {{
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--surface);
      overflow: hidden;
    }}
    .trade-screenshot-frame {{
      min-height: 420px;
      display: grid;
      place-items: center;
      background: #ebe7dc;
    }}
    .trade-screenshot-frame img {{ width: 100%; max-height: 680px; object-fit: contain; display: block; }}
    .trade-screenshot-frame [data-screenshot-placeholder] {{
      display: grid;
      gap: 6px;
      padding: 30px;
      color: var(--muted);
      text-align: center;
    }}
    .trade-screenshot-actions {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 14px;
      padding: 12px 14px;
      border-top: 1px solid var(--line);
    }}
    .trade-screenshot-actions > span {{ color: var(--muted); font-size: .78rem; text-align: right; }}
    .attach-screenshot {{
      display: inline-block;
      border-radius: 6px;
      background: var(--accent);
      color: #fff;
      padding: 9px 12px;
      font-size: .82rem;
      font-weight: 800;
      cursor: pointer;
      white-space: nowrap;
    }}
    .attach-screenshot input {{ position: absolute; width: 1px; height: 1px; opacity: 0; pointer-events: none; }}
    [hidden] {{ display: none !important; }}
    @media (max-width: 720px) {{
      main {{ width: calc(100vw - 20px); padding-top: 14px; }}
      .topbar {{ display: block; }}
      .topbar-actions {{ align-items: start; flex-direction: column; margin-top: 14px; }}
      .sync-control {{ justify-items: start; }}
      .sync-control span {{ text-align: left; }}
      .filter-bar {{ margin-top: 14px; width: fit-content; }}
      .summary {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      .analysis-header {{ display: block; }}
      .analysis-coverage {{ margin-top: 6px; text-align: left; }}
      .analysis-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      .analysis-charts, .analysis-tables {{ grid-template-columns: 1fr; }}
      .analysis-daily {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      .performance-heading {{ display: block; }}
      .performance-heading p {{ margin-top: 4px; }}
      .month-navigation {{ grid-template-columns: 1fr auto 1fr; gap: 6px; }}
      .month-navigation h2 {{ font-size: 1.05rem; }}
      .month-navigation a {{ font-size: .75rem; }}
      .trade-card-header {{ align-items: start; }}
      .trade-card-layout {{ grid-template-columns: 1fr; }}
      .trade-screenshot-frame {{ min-height: 260px; }}
      .trade-screenshot-actions {{ align-items: start; flex-direction: column; }}
      .trade-screenshot-actions > span {{ text-align: left; }}
    }}
  </style>
</head>
<body>
  <main>
    <div class="topbar">
      <div>
        <h1>{html.escape(INDEX_0DTE_DASHBOARD_TITLE)}</h1>
        <div class="subtitle">{html.escape(month_label)} · two-leg vertical credit spreads · realised P/L by trade-open date · generated {html.escape(generated_at)}</div>
      </div>
      <div class="topbar-actions">
        <div class="sync-control">
          <button type="button" data-sync-journal>Sync journal</button>
          <span data-sync-status aria-live="polite">Checking sync service…</span>
        </div>
        <div class="filter-bar" role="group" aria-label="Filter trades by index">
          <button type="button" data-dashboard-filter="ALL" aria-pressed="true">All qualifying</button>
          <button type="button" data-dashboard-filter="SPX" aria-pressed="false">SPX</button>
          <button type="button" data-dashboard-filter="RUT" aria-pressed="false">RUT</button>
        </div>
      </div>
    </div>
    <nav class="dashboard-tabs" role="tablist" aria-label="Dashboard views">
      <button type="button" role="tab" data-dashboard-tab="calendar" aria-selected="true">Calendar</button>
      <button type="button" role="tab" data-dashboard-tab="analysis" aria-selected="false">All-time analysis</button>
      <button type="button" role="tab" data-dashboard-tab="transactions" aria-selected="false">Trade details <span data-detail-tab-count>{len(trade_details)}</span></button>
    </nav>
    <section data-dashboard-panel="calendar" role="tabpanel">
      <nav class="month-navigation" aria-label="Calendar month navigation">
        <a href="?month={previous_month:%Y-%m}" aria-label="Show {previous_month:%B %Y}">← {previous_month:%b %Y}</a>
        <div>
          <h2 data-calendar-month>{html.escape(month_label)}</h2>
          <a class="current-month-link" href="?month={current_month:%Y-%m}">Current month</a>
        </div>
        <a href="?month={next_month:%Y-%m}" aria-label="Show {next_month:%B %Y}">{next_month:%b %Y} →</a>
      </nav>
      <section class="summary">
        <div class="metric"><span>Month Net</span><strong data-month-net class="{pnl_class(dashboard.realised_pnl)}">{html.escape(format_money(dashboard.realised_pnl))}</strong></div>
        <div class="metric"><span>Total Trades</span><strong data-month-count>{dashboard.trade_count}</strong></div>
        <div class="metric"><span>Known P/L Trades</span><strong data-month-known>{dashboard.known_trade_count}</strong></div>
        <div class="metric"><span>Unresolved P/L</span><strong data-month-unresolved class="unknown">{dashboard.unknown_pnl_count}</strong></div>
      </section>
      <section class="performance-panel" aria-labelledby="performance-title">
        <div class="performance-heading">
          <h3 id="performance-title">Trade performance</h3>
          <p>Dashboard realised P/L · known-P/L trades only</p>
        </div>
        <div class="performance-wrap">
          <table class="performance-table">
            <thead>
              <tr>
                <th scope="col">Metric</th>
                <th scope="col">
                  <strong>{html.escape(month_label)}</strong>
                  <small data-performance-coverage="month">{html.escape(str(default_performance["month"]["coverage"]))}</small>
                </th>
                <th scope="col">
                  <strong>Since tracking</strong>
                  <small><span data-performance-coverage="all">{html.escape(str(default_performance["all"]["coverage"]))}</span> · <span data-performance-range>{html.escape(str(default_performance["all"]["range"]))}</span></small>
                </th>
              </tr>
            </thead>
            <tbody>{performance_rows}</tbody>
          </table>
        </div>
      </section>
      <section class="calendar-wrap">
        <div class="calendar">
          <div class="weekday-row">{week_headers}</div>
          {''.join(week_rows)}
        </div>
      </section>
    </section>
    <section data-dashboard-panel="analysis" role="tabpanel" hidden>
      <div class="analysis-header">
        <div>
          <h2>All-time trade analysis</h2>
          <p>Every qualifying 0DTE credit spread in the tracked dataset · known realised P/L only</p>
        </div>
        <div class="analysis-coverage"><span data-analysis-coverage>—</span> · <span data-analysis-range>—</span></div>
      </div>
      <section class="analysis-grid" aria-label="All-time performance metrics">
        <div class="metric"><span>Net P/L</span><strong data-analysis-metric="net_pnl">—</strong></div>
        <div class="metric"><span>Profit Factor</span><strong data-analysis-metric="profit_factor">—</strong></div>
        <div class="metric"><span>Expectancy / Trade</span><strong data-analysis-metric="expectancy">—</strong></div>
        <div class="metric"><span>Win / Loss / Breakeven</span><strong data-analysis-metric="record">—</strong></div>
        <div class="metric"><span>Payoff Ratio</span><strong data-analysis-metric="payoff_ratio">—</strong><small>Average winner ÷ average loser</small></div>
        <div class="metric"><span>Median Trade</span><strong data-analysis-metric="median_pnl">—</strong></div>
        <div class="metric"><span>Best / Worst Trade</span><strong data-analysis-best-worst>—</strong></div>
        <div class="metric"><span>Maximum Drawdown</span><strong data-analysis-metric="max_drawdown">—</strong></div>
        <div class="metric"><span>Recovery Factor</span><strong data-analysis-metric="recovery_factor">—</strong><small>Net P/L ÷ maximum drawdown</small></div>
        <div class="metric"><span>Longest Losing Streak</span><strong data-analysis-metric="max_losing_streak">—</strong></div>
        <div class="metric"><span>Current Streak</span><strong data-analysis-metric="current_streak">—</strong></div>
        <div class="metric"><span>Average Return on Risk</span><strong data-analysis-metric="average_trade_return">—</strong><small data-analysis-metric="risk_coverage">—</small></div>
      </section>
      <section class="analysis-section" aria-label="Trading day performance">
        <h3>Trading-day consistency</h3>
        <div class="analysis-daily">
          <div><span>Active days</span><strong data-analysis-daily="active_days">—</strong></div>
          <div><span>Profitable days</span><strong data-analysis-daily="profitable_day_rate">—</strong></div>
          <div><span>Average day</span><strong data-analysis-daily="average_pnl">—</strong></div>
          <div><span>Best day</span><strong data-analysis-daily="best_pnl">—</strong></div>
          <div><span>Worst day</span><strong data-analysis-daily="worst_pnl">—</strong></div>
        </div>
      </section>
      <section class="analysis-section analysis-charts" aria-label="All-time performance charts">
        <div class="analysis-chart"><h3>Cumulative realised P/L</h3><div data-equity-chart></div></div>
        <div class="analysis-chart"><h3>Monthly net P/L</h3><div data-monthly-chart></div></div>
      </section>
      <section class="analysis-section">
        <div class="analysis-table-wrap">
          <h3>Monthly performance</h3>
          <table class="analysis-table"><thead><tr><th>Month</th><th>Trades</th><th>Net P/L</th><th>Win rate</th><th>Avg trade</th><th>Profit factor</th></tr></thead><tbody data-analysis-monthly></tbody></table>
        </div>
      </section>
      <section class="analysis-section analysis-tables">
        <div class="analysis-table-wrap"><h3>By index</h3><table class="analysis-table"><thead><tr><th>Index</th><th>Trades</th><th>Net</th><th>Win rate</th><th>PF</th></tr></thead><tbody data-analysis-breakdown="index"></tbody></table></div>
        <div class="analysis-table-wrap"><h3>By strategy</h3><table class="analysis-table"><thead><tr><th>Strategy</th><th>Trades</th><th>Net</th><th>Win rate</th><th>PF</th></tr></thead><tbody data-analysis-breakdown="strategy"></tbody></table></div>
        <div class="analysis-table-wrap"><h3>By weekday</h3><table class="analysis-table"><thead><tr><th>Day</th><th>Trades</th><th>Net</th><th>Win rate</th><th>PF</th></tr></thead><tbody data-analysis-breakdown="weekday"></tbody></table></div>
      </section>
    </section>
    <section data-dashboard-panel="transactions" role="tabpanel" hidden>
      <div class="details-heading">
        <div>
          <h2>Trade details</h2>
          <p>Matched transaction legs from {html.escape(detail_start_label)} onward. Normal exits tally on gross fills; cash settlements use broker settlement totals.</p>
        </div>
        <strong><span data-detail-visible-count>{len(trade_details)}</span> matched trades</strong>
      </div>
      <div class="details-table-wrap">
        <table class="details-table">
          <thead>
            <tr><th>Trade / entry time</th><th>Entry legs</th><th>Entry credit</th><th>Exit legs</th><th>Exit cost</th><th>Transaction P/L</th><th>Dashboard P/L</th><th>Tally</th></tr>
          </thead>
          <tbody>{detail_rows}</tbody>
        </table>
        <div class="details-empty" data-details-empty{' hidden' if trade_details else ''}>No matching transaction details for this filter.</div>
      </div>
    </section>
    <section data-dashboard-panel="trade-card" role="tabpanel" hidden>
      {trade_cards}
      <div class="details-empty" data-trade-cards-empty{' hidden' if trade_details else ''}>No matched trade cards are available.</div>
    </section>
  </main>
  <script type="application/json" id="performance-data">{performance_json}</script>
  <script type="application/json" id="analysis-data">{analysis_json}</script>
  <script>
    (() => {{
      const storageKey = "index-0dte-dashboard-symbol-filter";
      const tabStorageKey = "index-0dte-dashboard-active-tab";
      const allowedFilters = new Set(["ALL", "SPX", "RUT"]);
      const allowedTabs = new Set(["calendar", "analysis", "transactions", "trade-card"]);
      const moneyFormatter = new Intl.NumberFormat("en-US", {{ maximumFractionDigits: 0 }});
      const uploadToken = document.documentElement.dataset.uploadToken || "";
      const uploadEnabled = uploadToken && !uploadToken.startsWith("__");
      const performanceData = JSON.parse(document.querySelector("#performance-data").textContent);
      const analysisData = JSON.parse(document.querySelector("#analysis-data").textContent);
      const syncButton = document.querySelector("[data-sync-journal]");
      const syncStatus = document.querySelector("[data-sync-status]");
      let lastDashboardTab = "calendar";
      let syncPollTimer = null;

      if (uploadEnabled) document.querySelector('meta[http-equiv="refresh"]')?.remove();

      const formatMoney = (value) => (value >= 0 ? "+$" : "-$") + moneyFormatter.format(Math.abs(value));
      const pnlClass = (value) => value > 0 ? "profit" : value < 0 ? "loss" : "flat";
      const setPnl = (element, value) => {{
        element.textContent = formatMoney(value);
        element.classList.remove("profit", "loss", "flat", "unknown");
        element.classList.add(pnlClass(value));
      }};
      const visibleTrades = (container) => Array.from(container.querySelectorAll(".trade-result:not([hidden])"));
      const knownTrades = (trades) => trades.filter((trade) => trade.dataset.known === "true");
      const realisedPnl = (trades) => knownTrades(trades).reduce((total, trade) => total + Number(trade.dataset.pnl), 0);
      const unresolvedCount = (trades) => trades.length - knownTrades(trades).length;
      const tradeCountLabel = (count) => count + " trade" + (count === 1 ? "" : "s");

      const renderSyncStatus = (result) => {{
        const state = result.state || "error";
        syncStatus.dataset.state = state;
        syncStatus.textContent = result.message || "Sync status unavailable.";
        syncButton.disabled = !result.available || state === "running";
        if (state === "running") {{
          window.clearTimeout(syncPollTimer);
          syncPollTimer = window.setTimeout(refreshSyncStatus, 1000);
          return;
        }}
        let pendingReload = false;
        try {{
          pendingReload = window.sessionStorage.getItem("dashboard-sync-pending") === "1";
          window.sessionStorage.removeItem("dashboard-sync-pending");
        }} catch (error) {{ /* Session storage may be unavailable. */ }}
        if (pendingReload && (state === "success" || state === "warning")) window.location.reload();
      }};

      const refreshSyncStatus = async () => {{
        if (!uploadEnabled) {{
          renderSyncStatus({{
            available: false,
            state: "unavailable",
            message: "Open the served dashboard to sync.",
          }});
          return;
        }}
        try {{
          const response = await fetch("/api/sync-journal/status", {{
            headers: {{ "X-Dashboard-Token": uploadToken }},
            cache: "no-store",
          }});
          const result = await response.json();
          if (!response.ok) throw new Error(result.error || "Sync status unavailable.");
          renderSyncStatus(result);
        }} catch (error) {{
          renderSyncStatus({{ available: false, state: "error", message: error.message || "Sync service unavailable." }});
        }}
      }};

      const startJournalSync = async () => {{
        syncButton.disabled = true;
        syncStatus.dataset.state = "running";
        syncStatus.textContent = "Starting journal sync…";
        try {{
          const response = await fetch("/api/sync-journal", {{
            method: "POST",
            headers: {{ "X-Dashboard-Token": uploadToken }},
          }});
          const result = await response.json();
          if (!response.ok && response.status !== 409) throw new Error(result.error || result.message || "Sync could not start.");
          try {{ window.sessionStorage.setItem("dashboard-sync-pending", "1"); }} catch (error) {{ /* optional */ }}
          renderSyncStatus(result);
        }} catch (error) {{
          renderSyncStatus({{ available: true, state: "error", message: error.message || "Sync could not start." }});
        }}
      }};

      const updateDay = (day) => {{
        if (day.classList.contains("outside")) return;
        const trades = visibleTrades(day);
        setPnl(day.querySelector("[data-day-net]"), realisedPnl(trades));
        day.querySelector("[data-day-count]").textContent = tradeCountLabel(trades.length);
        const unresolved = unresolvedCount(trades);
        const unresolvedElement = day.querySelector("[data-day-unresolved]");
        unresolvedElement.textContent = unresolved + " unresolved";
        unresolvedElement.hidden = unresolved === 0;
        day.classList.toggle("active", trades.length > 0);
      }};

      const updateWeek = (week) => {{
        const trades = visibleTrades(week);
        setPnl(week.querySelector("[data-week-net]"), realisedPnl(trades));
        week.querySelector("[data-week-count]").textContent = tradeCountLabel(trades.length);
        const unresolved = unresolvedCount(trades);
        const unresolvedElement = week.querySelector("[data-week-unresolved]");
        unresolvedElement.textContent = unresolved + " unresolved";
        unresolvedElement.hidden = unresolved === 0;
      }};

      const updateMonth = () => {{
        const trades = visibleTrades(document);
        setPnl(document.querySelector("[data-month-net]"), realisedPnl(trades));
        document.querySelector("[data-month-count]").textContent = trades.length;
        document.querySelector("[data-month-known]").textContent = knownTrades(trades).length;
        document.querySelector("[data-month-unresolved]").textContent = unresolvedCount(trades);
      }};

      const updatePerformance = (filter) => {{
        const periods = performanceData[filter] || performanceData.ALL;
        for (const period of ["month", "all"]) {{
          const summary = periods[period];
          document.querySelector(`[data-performance-coverage="${{period}}"]`).textContent = summary.coverage;
          for (const [metric, value] of Object.entries(summary.metrics)) {{
            const cell = document.querySelector(
              `[data-performance-period="${{period}}"][data-performance-metric="${{metric}}"]`
            );
            cell.textContent = value.text;
            cell.classList.remove("profit", "loss", "flat", "unknown");
            cell.classList.add(value.tone);
          }}
        }}
        document.querySelector("[data-performance-range]").textContent = periods.all.range;
      }};

      const formatAnalysisMoney = (value) => value == null ? "—" : formatMoney(value);
      const formatAnalysisPercent = (value) => value == null ? "—" : (value * 100).toFixed(1) + "%";
      const formatAnalysisRatio = (value) => value == null ? "—" : value === "∞" ? value : Number(value).toFixed(2);
      const setAnalysisTone = (element, value, invert = false) => {{
        element.classList.remove("profit", "loss", "flat", "unknown");
        if (value == null || typeof value !== "number") element.classList.add(value == null ? "unknown" : "flat");
        else element.classList.add(pnlClass(invert ? -value : value));
      }};
      const createCell = (row, value, className = "") => {{
        const cell = document.createElement("td");
        cell.textContent = value;
        if (className) cell.className = className;
        row.appendChild(cell);
      }};
      const renderAnalysisTable = (body, rows, detailed = false) => {{
        body.replaceChildren();
        for (const item of rows) {{
          const row = document.createElement("tr");
          createCell(row, detailed ? item.label : item.label);
          createCell(row, String(item.trades));
          createCell(row, formatAnalysisMoney(item.net_pnl), pnlClass(item.net_pnl || 0));
          createCell(row, formatAnalysisPercent(item.win_rate));
          if (detailed) createCell(row, formatAnalysisMoney(item.average_pnl), pnlClass(item.average_pnl || 0));
          createCell(row, formatAnalysisRatio(item.profit_factor));
          body.appendChild(row);
        }}
      }};
      const renderLineChart = (container, points) => {{
        if (!points.length) {{ container.innerHTML = '<div class="analysis-empty">No known P/L trades</div>'; return; }}
        const width = 640, height = 230, left = 54, right = 14, top = 14, bottom = 30;
        const values = points.map((point) => point.equity).concat([0]);
        const minimum = Math.min(...values), maximum = Math.max(...values);
        const span = Math.max(maximum - minimum, 1);
        const x = (index) => left + (points.length === 1 ? (width - left - right) / 2 : index * (width - left - right) / (points.length - 1));
        const y = (value) => top + (maximum - value) * (height - top - bottom) / span;
        const line = points.map((point, index) => `${{index ? "L" : "M"}} ${{x(index).toFixed(1)}} ${{y(point.equity).toFixed(1)}}`).join(" ");
        const area = `${{line}} L ${{x(points.length - 1).toFixed(1)}} ${{y(0).toFixed(1)}} L ${{x(0).toFixed(1)}} ${{y(0).toFixed(1)}} Z`;
        const start = points[0].date.slice(0, 7), end = points[points.length - 1].date.slice(0, 7);
        container.innerHTML = `<svg viewBox="0 0 ${{width}} ${{height}}" role="img" aria-label="Cumulative realised profit and loss from ${{start}} to ${{end}}">
          <rect class="chart-frame" x="${{left}}" y="${{top}}" width="${{width-left-right}}" height="${{height-top-bottom}}" />
          <line class="chart-zero" x1="${{left}}" x2="${{width-right}}" y1="${{y(0)}}" y2="${{y(0)}}" />
          <path class="chart-area" d="${{area}}"/><path class="chart-line" d="${{line}}"/>
          <text x="${{left-7}}" y="${{y(maximum)+4}}" text-anchor="end">${{formatAnalysisMoney(maximum)}}</text>
          <text x="${{left-7}}" y="${{y(minimum)+4}}" text-anchor="end">${{formatAnalysisMoney(minimum)}}</text>
          <text x="${{left}}" y="${{height-8}}">${{start}}</text><text x="${{width-right}}" y="${{height-8}}" text-anchor="end">${{end}}</text>
        </svg>`;
      }};
      const renderBarChart = (container, months) => {{
        if (!months.length) {{ container.innerHTML = '<div class="analysis-empty">No monthly results</div>'; return; }}
        const width = 640, height = 230, left = 54, right = 14, top = 14, bottom = 38;
        const values = months.map((month) => month.net_pnl || 0).concat([0]);
        const minimum = Math.min(...values), maximum = Math.max(...values), span = Math.max(maximum - minimum, 1);
        const y = (value) => top + (maximum - value) * (height - top - bottom) / span;
        const slot = (width - left - right) / months.length, barWidth = Math.max(3, Math.min(30, slot * .68));
        const bars = months.map((month, index) => {{
          const value = month.net_pnl || 0, zero = y(0), valueY = y(value), x = left + index * slot + (slot - barWidth) / 2;
          return `<rect class="${{value >= 0 ? "chart-profit" : "chart-loss"}}" x="${{x.toFixed(1)}}" y="${{Math.min(zero, valueY).toFixed(1)}}" width="${{barWidth.toFixed(1)}}" height="${{Math.max(Math.abs(zero-valueY), 1).toFixed(1)}}"><title>${{month.label}}: ${{formatAnalysisMoney(value)}}</title></rect>`;
        }}).join("");
        const labelIndexes = Array.from(new Set([0, Math.floor((months.length - 1) / 2), months.length - 1]));
        const labels = labelIndexes.map((index) => `<text x="${{(left + index * slot + slot / 2).toFixed(1)}}" y="${{height-10}}" text-anchor="middle">${{months[index].label}}</text>`).join("");
        container.innerHTML = `<svg viewBox="0 0 ${{width}} ${{height}}" role="img" aria-label="Monthly net realised profit and loss">
          <rect class="chart-frame" x="${{left}}" y="${{top}}" width="${{width-left-right}}" height="${{height-top-bottom}}" />
          <line class="chart-zero" x1="${{left}}" x2="${{width-right}}" y1="${{y(0)}}" y2="${{y(0)}}" />${{bars}}
          <text x="${{left-7}}" y="${{y(maximum)+4}}" text-anchor="end">${{formatAnalysisMoney(maximum)}}</text>
          <text x="${{left-7}}" y="${{y(minimum)+4}}" text-anchor="end">${{formatAnalysisMoney(minimum)}}</text>${{labels}}
        </svg>`;
      }};
      const updateAnalysis = (filter) => {{
        const analysis = analysisData[filter] || analysisData.ALL;
        document.querySelector("[data-analysis-coverage]").textContent = analysis.coverage;
        document.querySelector("[data-analysis-range]").textContent = analysis.range;
        const moneyMetrics = new Set(["net_pnl", "expectancy", "median_pnl", "best_trade", "worst_trade", "max_drawdown"]);
        const ratioMetrics = new Set(["profit_factor", "payoff_ratio", "recovery_factor"]);
        for (const [name, value] of Object.entries(analysis.metrics)) {{
          const element = document.querySelector(`[data-analysis-metric="${{name}}"]`);
          if (!element) continue;
          element.textContent = moneyMetrics.has(name) ? formatAnalysisMoney(name === "max_drawdown" && value ? -value : value)
            : ratioMetrics.has(name) ? formatAnalysisRatio(value)
            : name === "average_trade_return" ? formatAnalysisPercent(value)
            : name === "max_losing_streak" && value != null ? `${{value}} trade${{value === 1 ? "" : "s"}}`
            : value == null ? "—" : String(value);
          if (moneyMetrics.has(name) || name === "average_trade_return") setAnalysisTone(element, value, name === "max_drawdown");
        }}
        document.querySelector("[data-analysis-best-worst]").textContent = `${{formatAnalysisMoney(analysis.metrics.best_trade)}} / ${{formatAnalysisMoney(analysis.metrics.worst_trade)}}`;
        for (const [name, value] of Object.entries(analysis.daily)) {{
          const element = document.querySelector(`[data-analysis-daily="${{name}}"]`);
          element.textContent = name === "profitable_day_rate" ? formatAnalysisPercent(value)
            : name === "active_days" ? String(value)
            : formatAnalysisMoney(value);
          if (name !== "active_days" && name !== "profitable_day_rate") setAnalysisTone(element, value);
        }}
        renderLineChart(document.querySelector("[data-equity-chart]"), analysis.equity_curve);
        renderBarChart(document.querySelector("[data-monthly-chart]"), analysis.monthly);
        renderAnalysisTable(document.querySelector("[data-analysis-monthly]"), analysis.monthly, true);
        for (const [name, rows] of Object.entries(analysis.breakdowns)) {{
          renderAnalysisTable(document.querySelector(`[data-analysis-breakdown="${{name}}"]`), rows);
        }}
      }};

      const rememberFilter = (filter) => {{
        try {{ window.localStorage.setItem(storageKey, filter); }} catch (error) {{ /* local file storage may be unavailable */ }}
      }};
      const storedFilter = () => {{
        try {{ return window.localStorage.getItem(storageKey); }} catch (error) {{ return null; }}
      }};
      const updateDetailCount = () => {{
        const visible = document.querySelectorAll(".dashboard-detail:not([hidden])").length;
        document.querySelector("[data-detail-visible-count]").textContent = visible;
        document.querySelector("[data-detail-tab-count]").textContent = visible;
        document.querySelector("[data-details-empty]").hidden = visible !== 0;
      }};

      const applySymbolFilter = (filter, remember = true) => {{
        const selected = allowedFilters.has(filter) ? filter : "ALL";
        document.querySelectorAll(".trade-result").forEach((trade) => {{
          trade.hidden = selected !== "ALL" && trade.dataset.symbol !== selected;
        }});
        document.querySelectorAll(".dashboard-detail").forEach((detail) => {{
          detail.hidden = selected !== "ALL" && detail.dataset.detailSymbol !== selected;
        }});
        document.querySelectorAll("[data-dashboard-day]").forEach(updateDay);
        document.querySelectorAll(".week-row").forEach(updateWeek);
        updateMonth();
        updatePerformance(selected);
        updateAnalysis(selected);
        updateDetailCount();
        document.querySelectorAll("[data-dashboard-filter]").forEach((button) => {{
          button.setAttribute("aria-pressed", String(button.dataset.dashboardFilter === selected));
        }});
        if (remember) rememberFilter(selected);
      }};

      const applyDashboardTab = (tab, remember = true) => {{
        const selected = allowedTabs.has(tab) ? tab : "calendar";
        if (selected !== "trade-card") lastDashboardTab = selected;
        document.body.classList.toggle("trade-card-open", selected === "trade-card");
        document.querySelectorAll("[data-dashboard-tab]").forEach((button) => {{
          button.setAttribute("aria-selected", String(button.dataset.dashboardTab === selected));
        }});
        document.querySelectorAll("[data-dashboard-panel]").forEach((panel) => {{
          panel.hidden = panel.dataset.dashboardPanel !== selected;
        }});
        if (remember && selected !== "trade-card") {{
          try {{ window.localStorage.setItem(tabStorageKey, selected); }} catch (error) {{ /* local file storage may be unavailable */ }}
        }}
      }};

      const showScreenshot = (card, url) => {{
        const image = card.querySelector("[data-trade-screenshot]");
        const placeholder = card.querySelector("[data-screenshot-placeholder]");
        if (url) {{
          image.src = url;
          image.hidden = false;
          placeholder.hidden = true;
        }} else {{
          image.removeAttribute("src");
          image.hidden = true;
          placeholder.hidden = false;
        }}
      }};

      const refreshScreenshot = async (card) => {{
        if (!uploadEnabled) return;
        try {{
          const response = await fetch(`/api/trades/${{card.dataset.tradeCardId}}/screenshot`, {{
            headers: {{ "X-Dashboard-Token": uploadToken }},
            cache: "no-store",
          }});
          if (!response.ok) return;
          const result = await response.json();
          showScreenshot(card, result.url);
        }} catch (error) {{
          /* Keep the current card state if the local server is unavailable. */
        }}
      }};

      const openTradeCard = (cardId) => {{
        let selectedCard = null;
        document.querySelectorAll("[data-trade-card-id]").forEach((card) => {{
          card.hidden = card.dataset.tradeCardId !== cardId;
          if (!card.hidden) selectedCard = card;
        }});
        if (selectedCard) {{ refreshScreenshot(selectedCard); refreshTradeNote(selectedCard); }}
        applyDashboardTab("trade-card", false);
        window.scrollTo({{ top: 0, behavior: "smooth" }});
      }};

      const refreshTradeNote = async (card) => {{
        const input = card.querySelector("[data-trade-note]");
        if (!input || !uploadEnabled) return;
        try {{
          const response = await fetch(`/api/trades/${{input.dataset.cardId}}/note`, {{
            headers: {{ "X-Dashboard-Token": uploadToken }}, cache: "no-store",
          }});
          if (!response.ok) return;
          const result = await response.json();
          input.value = result.note || "";
        }} catch (error) {{ /* Keep the current note if the local server is unavailable. */ }}
      }};

      const saveTradeNote = async (input) => {{
        const status = input.parentElement.querySelector("[data-note-status]");
        if (!uploadEnabled) {{ status.textContent = "Start the dashboard with --serve to save notes."; return; }}
        status.textContent = "Saving…";
        try {{
          const response = await fetch(`/api/trades/${{input.dataset.cardId}}/note`, {{
            method: "POST",
            headers: {{ "Content-Type": "application/json", "X-Dashboard-Token": uploadToken }},
            body: JSON.stringify({{ note: input.value }}),
          }});
          const result = await response.json();
          if (!response.ok) throw new Error(result.error || "Trade note could not be saved.");
          status.textContent = "Saved";
        }} catch (error) {{ status.textContent = error.message || "Trade note could not be saved."; }}
      }};

      const closeTradeCard = () => {{
        applyDashboardTab(lastDashboardTab, false);
      }};

      const uploadScreenshot = async (input) => {{
        const card = input.closest("[data-trade-card-id]");
        const status = card.querySelector("[data-screenshot-status]");
        const file = input.files?.[0];
        if (!file) return;
        if (!uploadEnabled) {{
          status.textContent = "Start the dashboard with --serve to attach screenshots.";
          input.value = "";
          return;
        }}
        status.textContent = "Saving screenshot…";
        try {{
          const response = await fetch(`/api/trades/${{input.dataset.cardId}}/screenshot`, {{
            method: "POST",
            headers: {{ "Content-Type": file.type || "application/octet-stream", "X-Dashboard-Token": uploadToken }},
            body: file,
          }});
          const result = await response.json();
          if (!response.ok) throw new Error(result.error || "Screenshot upload failed.");
          showScreenshot(card, result.url);
          status.textContent = "Screenshot saved.";
        }} catch (error) {{
          status.textContent = error.message || "Screenshot upload failed.";
        }} finally {{
          input.value = "";
        }}
      }};

      document.querySelectorAll("[data-dashboard-filter]").forEach((button) => {{
        button.addEventListener("click", () => applySymbolFilter(button.dataset.dashboardFilter));
      }});
      document.querySelectorAll("[data-dashboard-tab]").forEach((button) => {{
        button.addEventListener("click", () => applyDashboardTab(button.dataset.dashboardTab));
      }});
      document.querySelectorAll("[data-open-trade-card]").forEach((button) => {{
        button.addEventListener("click", () => openTradeCard(button.dataset.openTradeCard));
      }});
      document.querySelectorAll("[data-close-trade-card]").forEach((button) => {{
        button.addEventListener("click", closeTradeCard);
      }});
      document.querySelectorAll("[data-screenshot-input]").forEach((input) => {{
        input.addEventListener("change", () => uploadScreenshot(input));
      }});
      document.querySelectorAll("[data-trade-note]").forEach((input) => {{
        let saveTimer = null;
        input.addEventListener("input", () => {{
          input.parentElement.querySelector("[data-note-status]").textContent = "Unsaved changes";
          window.clearTimeout(saveTimer);
          saveTimer = window.setTimeout(() => saveTradeNote(input), 600);
        }});
        input.addEventListener("blur", () => {{ window.clearTimeout(saveTimer); saveTradeNote(input); }});
      }});
      syncButton.addEventListener("click", startJournalSync);
      refreshSyncStatus();
      applySymbolFilter(storedFilter() || "ALL", false);
      let storedTab = null;
      try {{ storedTab = window.localStorage.getItem(tabStorageKey); }} catch (error) {{ /* local file storage may be unavailable */ }}
      applyDashboardTab(storedTab || "calendar", false);
    }})();
  </script>
</body>
</html>
"""


def history_trade_quality(trade: JournalTrade) -> tuple[int, int, int]:
    return (
        int("[HISTORY-BACKFILL]" in trade.tags),
        int("T" in trade.opened_at),
        sum(
            value is not None
            for value in (
                trade.net_opening_cashflow,
                trade.net_closing_cashflow,
                trade.max_risk,
                trade.premium_capture,
            )
        ),
    )


def deduplicate_closed_other_trades(trades: list[JournalTrade]) -> list[JournalTrade]:
    selected: list[JournalTrade] = []
    positions_by_signature: dict[tuple[str, str, str, int, str, str | None, str, float], int] = {}
    for trade in trades:
        signature = exact_closed_trade_signature(trade)
        if signature is None:
            selected.append(trade)
            continue
        existing_position = positions_by_signature.get(signature)
        if existing_position is None:
            positions_by_signature[signature] = len(selected)
            selected.append(trade)
            continue
        if history_trade_quality(trade) > history_trade_quality(selected[existing_position]):
            selected[existing_position] = trade
    return selected


def lifecycle_component_close_times(trade: JournalTrade) -> set[str]:
    if OTHER_HISTORY_LIFECYCLE_TAG not in trade.tags:
        return set()
    marker = re.search(
        rf"{re.escape(OTHER_HISTORY_COMPONENT_TIMES_NOTE)}\s*([^;]+)",
        trade.notes,
    )
    return {value for value in marker.group(1).split(",") if value} if marker else set()


def journal_leg_contract_keys(trade: JournalTrade) -> set[tuple[str, date, str, float]]:
    return {
        (leg.underlying.upper(), leg.expiration, leg.option_type.lower(), round(float(leg.strike), 3))
        for leg in parse_journal_legs(trade)
    }


def is_replaced_lifecycle_component(trade: JournalTrade, lifecycle: JournalTrade) -> bool:
    if trade.trade_id == lifecycle.trade_id or trade.symbol.upper() != lifecycle.symbol.upper():
        return False
    if trade.source_account != lifecycle.source_account or trade.status not in {"CLOSED", "EXPIRED"}:
        return False
    closed_at = history_close_time_key(trade.closed_at)
    if closed_at not in lifecycle_component_close_times(lifecycle):
        return False
    trade_legs = journal_leg_contract_keys(trade)
    lifecycle_legs = journal_leg_contract_keys(lifecycle)
    return bool(trade_legs) and trade_legs.issubset(lifecycle_legs)


def verified_lifecycle_components(
    lifecycle: JournalTrade,
    trades: list[JournalTrade],
) -> list[JournalTrade]:
    components = [
        trade
        for trade in trades
        if is_replaced_lifecycle_component(trade, lifecycle)
    ]
    if len(components) < 2 or lifecycle.realised_pnl is None:
        return []
    if any(trade.realised_pnl is None for trade in components):
        return []
    component_pnl = round(sum(float(trade.realised_pnl) for trade in components), 2)
    return components if component_pnl == round(float(lifecycle.realised_pnl), 2) else []


def other_trades_rows(trades: list[JournalTrade], account: str | None = None) -> list[JournalTrade]:
    rows = [
        trade
        for trade in trades
        if is_other_trades_dashboard_row(trade)
        and (account is None or trade.source_account == account)
    ]
    rows = deduplicate_closed_other_trades(rows)
    lifecycle_components = {
        lifecycle.trade_id: verified_lifecycle_components(lifecycle, rows)
        for lifecycle in rows
        if OTHER_HISTORY_LIFECYCLE_TAG in lifecycle.tags
    }
    verified_lifecycle_ids = {
        trade_id for trade_id, components in lifecycle_components.items() if components
    }
    replaced_component_ids = {
        component.trade_id
        for trade_id, components in lifecycle_components.items()
        if trade_id in verified_lifecycle_ids
        for component in components
    }
    # A lifecycle with no standalone rows to replace cannot double count, so it is shown as-is.
    standalone_lifecycle_ids = {
        lifecycle.trade_id
        for lifecycle in rows
        if lifecycle.trade_id in lifecycle_components
        and not any(is_replaced_lifecycle_component(trade, lifecycle) for trade in rows)
    }
    rows = [
        trade
        for trade in rows
        if trade.trade_id not in replaced_component_ids
        and (
            OTHER_HISTORY_LIFECYCLE_TAG not in trade.tags
            or trade.trade_id in verified_lifecycle_ids
            or trade.trade_id in standalone_lifecycle_ids
        )
    ]
    return sorted(rows, key=lambda trade: (trade.opened_at, trade.trade_id))


def build_other_trades_calendar(trades: list[JournalTrade], month_start: date) -> ZeroDteCalendar:
    end = month_end(month_start)
    grouped: dict[date, list[JournalTrade]] = {}
    # Placed on the close date so day, week and month totals match the close-month view.
    for trade in other_trades_rows(trades):
        closed_on = journal_date(trade.closed_at)
        if trade.status in {"CLOSED", "EXPIRED"} and closed_on is not None and month_start <= closed_on <= end:
            grouped.setdefault(closed_on, []).append(trade)
    cal = calendar.Calendar(firstweekday=calendar.MONDAY)
    weeks: list[tuple[ZeroDteCalendarDay, ...]] = []
    for week in cal.monthdatescalendar(month_start.year, month_start.month):
        days: list[ZeroDteCalendarDay] = []
        for day in week:
            rows = tuple(grouped.get(day, [])) if day.month == month_start.month else ()
            realised = round(sum(float(trade.realised_pnl or 0) for trade in rows), 2)
            unknown = sum(1 for trade in rows if trade.realised_pnl is None)
            days.append(ZeroDteCalendarDay(day, day.month == month_start.month, rows, realised, unknown))
        weeks.append(tuple(days))
    return ZeroDteCalendar("OTHER", month_start, tuple(weeks))


def other_trades_monthly_net(trades: list[JournalTrade], year: int) -> dict[date, float]:
    totals = {date(year, month, 1): 0.0 for month in range(1, 13)}
    for trade in other_trades_rows(trades):
        closed_on = journal_date(trade.closed_at)
        if trade.status not in {"CLOSED", "EXPIRED"} or closed_on is None or closed_on.year != year or trade.realised_pnl is None:
            continue
        month_start = closed_on.replace(day=1)
        totals[month_start] = round(totals[month_start] + float(trade.realised_pnl), 2)
    return totals


def other_trades_close_monthly_net(trades: list[JournalTrade], year: int) -> dict[date, float]:
    return other_trades_monthly_net(trades, year)


def other_trades_monthly_activity(trades: list[JournalTrade], year: int) -> dict[date, tuple[int, int]]:
    """Positions opened and closed per calendar month, each counted by its own date."""
    opened = {date(year, month, 1): 0 for month in range(1, 13)}
    closed = dict(opened)
    for trade in other_trades_rows(trades):
        opened_on = journal_date(trade.opened_at)
        if opened_on is not None and opened_on.year == year:
            opened[opened_on.replace(day=1)] += 1
        closed_on = journal_date(trade.closed_at)
        if trade.status in {"CLOSED", "EXPIRED"} and closed_on is not None and closed_on.year == year:
            closed[closed_on.replace(day=1)] += 1
    return {month: (opened[month], closed[month]) for month in opened}


def render_other_trades_month_cards(rows: list[JournalTrade], year: int, today: date) -> str:
    monthly_net = other_trades_close_monthly_net(rows, year)
    activity = other_trades_monthly_activity(rows, year)
    cards: list[str] = []
    ytd = 0.0
    for month, net in monthly_net.items():
        ytd = round(ytd + net, 2)
        opened, closed = activity[month]
        ytd_text = (
            f'<em>YTD <b class="{pnl_class(ytd)}">{html.escape(format_monthly_net(ytd))}</b></em>'
            if month <= today.replace(day=1) else "<em>YTD —</em>"
        )
        cards.append(
            f'<a class="month-summary {pnl_class(net)}" href="?month={month:%Y-%m}&amp;view=calendar">'
            f"<span>{month:%B}</span><strong>{html.escape(format_monthly_net(net))}</strong>"
            f"{ytd_text}<small>{opened} opened · {closed} closed</small></a>"
        )
    return "".join(cards)


def dashboard_account_for_rows(rows: list[JournalTrade], selected_account: str | None) -> str | None:
    if selected_account:
        return selected_account
    accounts = {trade.source_account for trade in rows}
    return next(iter(accounts)) if len(accounts) == 1 and None not in accounts else None


OTHER_PERFORMANCE_CSS = """
    .perf { --profit-fill:#3d9f72; --loss-fill:#d6564a; --profit-soft:#e3f3ea; --loss-soft:#fbe9e7; --accent-soft:#e8eef5; --soft-line:#e4e1d8 }
    .perf h2 { font-size:.92rem } .perf h3 { margin:14px 0 6px; font-size:.72rem; color:var(--muted); text-transform:uppercase; letter-spacing:.04em }
    .perf-toolbar { display:flex; gap:12px; align-items:center; flex-wrap:wrap; margin-bottom:12px } .perf-toolbar > span { color:var(--muted); font-size:.78rem }
    .perf-seg { display:inline-flex; border:1px solid var(--line); border-radius:8px; background:var(--surface); padding:2px }
    .perf-seg button { border:0; background:transparent; padding:6px 11px; border-radius:6px; font:inherit; font-size:.82rem; font-weight:700; color:var(--muted); cursor:pointer }
    .perf-seg button[aria-pressed="true"] { background:var(--accent); color:#fff }
    .perf-kpis { display:grid; grid-template-columns:repeat(6,minmax(0,1fr)); gap:10px; margin-bottom:12px }
    .perf-kpi { background:var(--surface); border:1px solid var(--line); border-radius:8px; padding:10px 14px }
    .perf-kpi > span { display:block; font-size:.76rem; color:var(--muted); font-weight:650 }
    .perf-kpi strong { display:block; font-size:1.4rem; font-variant-numeric:tabular-nums; margin-top:2px } .perf-kpi small { margin-top:1px }
    .perf-grid { display:grid; gap:12px; margin-bottom:12px } .perf-g21 { grid-template-columns:2fr 1fr } .perf-g111 { grid-template-columns:repeat(3,minmax(0,1fr)) }
    .perf-card { background:var(--surface); border:1px solid var(--line); border-radius:8px; padding:12px 14px; min-width:0 }
    .perf-head { display:flex; justify-content:space-between; align-items:baseline; gap:8px; margin-bottom:8px } .perf-head small { margin:0; text-align:right }
    .perf svg { display:block; width:100%; overflow:visible } .perf svg text { font-size:11px; fill:var(--muted); font-variant-numeric:tabular-nums }
    .perf-insights { list-style:none; margin:0; padding:0; display:grid; gap:8px }
    .perf-insights li { display:grid; grid-template-columns:22px 1fr; gap:8px; padding:8px 10px; border-radius:8px; font-size:.84rem }
    .perf-insights li.leak { background:var(--loss-soft) } .perf-insights li.edge { background:var(--profit-soft) } .perf-insights li.info { background:var(--accent-soft) }
    .perf-insights i { font-style:normal; font-weight:800; width:20px; height:20px; border-radius:50%; display:grid; place-items:center; font-size:.75rem; color:#fff }
    .perf-insights .leak i { background:var(--loss) } .perf-insights .edge i { background:var(--profit) } .perf-insights .info i { background:var(--accent) }
    .perf-rank { display:grid; gap:3px }
    .perf-row { display:grid; grid-template-columns:minmax(92px,1.1fr) 2fr 60px; gap:8px; align-items:center; font-size:.8rem; padding:2px 4px; border-radius:5px }
    .perf-row:hover { background:#f5f3ee } .perf-row > span:first-child { white-space:nowrap; overflow:hidden; text-overflow:ellipsis } .perf-row em { font-style:normal; color:#98a2b3; font-size:.72rem; margin-left:4px }
    .perf-row b { text-align:right; font-variant-numeric:tabular-nums } .perf-row.thin { opacity:.55 }
    .perf-bar { position:relative; height:12px; display:block } .perf-bar::before { content:""; position:absolute; left:50%; top:-2px; bottom:-2px; width:1px; background:var(--line) }
    .perf-bar i { position:absolute; top:1px; height:10px } .perf-bar i.p { left:50%; background:var(--profit-fill); border-radius:0 4px 4px 0 } .perf-bar i.n { right:50%; background:var(--loss-fill); border-radius:4px 0 0 4px }
    .perf-note { margin:6px 0 0; font-size:.72rem; color:#98a2b3 } .perf-split { display:grid; grid-template-columns:1fr 1fr; gap:14px } .perf-split h3 { margin-top:0 }
    .perf-open { display:grid; gap:6px; font-size:.82rem } .perf-open div { display:flex; justify-content:space-between; gap:8px; padding:6px 8px; background:#faf9f6; border-radius:6px } .perf-open small { display:inline; margin:0 }
    .perf-open .total { background:var(--accent-soft) }
    .perf-details { margin-bottom:12px } .perf-details summary { display:flex; align-items:baseline; gap:12px; cursor:pointer; list-style:none } .perf-details summary::-webkit-details-marker { display:none }
    .perf-details summary::before { content:"▸"; color:var(--accent) } .perf-details[open] summary::before { content:"▾" } .perf-details summary small { margin:0 }
    .perf-details[open] summary { margin-bottom:10px }
    .perf-search { padding:6px 10px; border:1px solid var(--line); border-radius:6px; font:inherit; font-size:.82rem; margin-bottom:8px }
    .perf-scroll { max-height:560px; overflow:auto; border:1px solid var(--soft-line); border-radius:8px }
    .perf table { min-width:760px; font-variant-numeric:tabular-nums; font-size:.82rem }
    .perf th { text-align:right; position:sticky; top:0; cursor:pointer; user-select:none; white-space:nowrap; padding:7px 8px } .perf th[aria-sort] { color:var(--accent) }
    .perf td { text-align:right; padding:6px 8px; border-top:1px solid var(--soft-line); vertical-align:middle } .perf th:first-child, .perf td:first-child { text-align:left }
    .perf tr.thin td { color:#98a2b3 } .perf td .perf-bar { display:inline-block; width:64px; vertical-align:middle; margin-left:6px }
    .perf-tip { position:fixed; pointer-events:none; z-index:50; background:#1f2933; color:#fff; padding:7px 9px; border-radius:6px; font-size:.76rem; line-height:1.35; opacity:0; max-width:260px; font-variant-numeric:tabular-nums }
    .perf-tip b { display:block }
    .perf-empty { color:var(--muted); font-size:.82rem; padding:12px 0 }
    .perf-filters { display:flex; gap:6px; align-items:center; flex-wrap:wrap } .perf-chips { display:contents } .perf-filter { position:relative }
    .perf-add { border:1px dashed var(--line); background:var(--surface); color:var(--accent); border-radius:999px; padding:5px 11px; font:inherit; font-size:.8rem; font-weight:700; cursor:pointer }
    .perf-add:hover:not(:disabled), .perf-add[aria-expanded="true"] { border-style:solid; border-color:var(--accent); background:var(--accent-soft) }
    .perf-add:disabled { color:var(--muted); cursor:not-allowed; opacity:.6 }
    .perf-add:focus-visible, .perf-chip button:focus-visible, .perf-clear:focus-visible { outline:2px solid var(--accent); outline-offset:2px }
    .perf-pop { position:absolute; z-index:40; top:calc(100% + 6px); left:0; width:250px; max-width:calc(100vw - 32px); background:var(--surface); border:1px solid var(--line); border-radius:8px; box-shadow:0 8px 24px rgba(31,41,51,.14); padding:8px }
    .perf-pop .perf-search { width:100%; margin-bottom:6px } .perf-pop ul { list-style:none; margin:0; padding:0; max-height:280px; overflow:auto }
    .perf-pop-head { display:flex; justify-content:space-between; padding:0 6px 4px; font-size:.7rem; color:var(--muted); text-transform:uppercase; letter-spacing:.04em }
    .perf-pop label { display:grid; grid-template-columns:16px 1fr auto; gap:8px; align-items:center; padding:5px 6px; border-radius:5px; font-size:.82rem; font-weight:500; color:var(--ink); cursor:pointer }
    .perf-pop label:hover, .perf-pop label:focus-within { background:#f5f3ee } .perf-pop input[type=checkbox] { margin:0; accent-color:var(--accent) }
    .perf-pop label em { font-style:normal; color:#98a2b3; font-size:.74rem; font-variant-numeric:tabular-nums } .perf-pop p { margin:6px; font-size:.78rem; color:var(--muted) }
    .perf-chip { display:inline-flex; align-items:center; gap:2px; background:var(--accent-soft); color:var(--accent); border-radius:999px; padding:3px 3px 3px 10px; font-size:.8rem; font-weight:700 }
    .perf-chip b { font-weight:600; color:var(--muted) }
    .perf-chip button { border:0; background:transparent; color:inherit; width:20px; height:20px; border-radius:50%; font:inherit; font-size:1rem; line-height:1; cursor:pointer } .perf-chip button:hover { background:#d5e0ec }
    .perf-clear { border:0; background:transparent; color:var(--muted); font:inherit; font-size:.78rem; font-weight:700; text-decoration:underline; cursor:pointer; padding:4px }
    .perf-filter-msg { font-size:.76rem; color:var(--muted) } .perf-filter-msg.error { color:var(--loss); font-weight:650 }
    .perf-filtered { flex-basis:100%; font-size:.8rem; font-weight:700; color:var(--accent) } .perf-filtered small { display:inline; margin-left:6px; font-weight:500 }
    .perf[aria-busy="true"] > :not(.perf-toolbar) { opacity:.5; transition:opacity .15s }
    .perf-report-btn { margin-left:auto; border:1px solid var(--accent); background:var(--surface); color:var(--accent); border-radius:6px; padding:6px 12px; font:inherit; font-size:.82rem; font-weight:750; cursor:pointer }
    .perf-report-btn:hover:not(:disabled) { background:var(--accent); color:#fff } .perf-report-btn:disabled { opacity:.6; cursor:wait }
    .perf-vix-toggle { display:inline-flex; align-items:center; gap:5px; font-size:.76rem; font-weight:700; color:var(--warn); cursor:pointer; user-select:none }
    .perf-vix-toggle input { margin:0; accent-color:var(--warn) }
    .perf-g11 { grid-template-columns:repeat(2,minmax(0,1fr)) }
    .perf-yoy { margin-bottom:12px }
    .perf-yoy-controls { display:flex; align-items:center; gap:6px; flex-wrap:wrap; font-size:.8rem; color:var(--muted) }
    .perf-yoy-controls select { display:inline-block; margin:0; padding:4px 8px; font-size:.8rem; font-weight:700; color:var(--ink) }
    .perf-yoy-kpis { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px; margin-bottom:12px }
    .perf-yoy-kpi { background:#faf9f6; border:1px solid var(--soft-line); border-radius:8px; padding:8px 11px }
    .perf-yoy-kpi > span { display:block; font-size:.72rem; color:var(--muted); font-weight:650; text-transform:uppercase; letter-spacing:.03em }
    .perf-yoy-kpi .pair { display:flex; align-items:baseline; justify-content:space-between; gap:6px; margin-top:3px; font-variant-numeric:tabular-nums }
    .perf-yoy-kpi strong { font-size:1.12rem } .perf-yoy-kpi em { font-style:normal; font-size:.78rem; color:var(--muted) }
    .perf-yoy-kpi small { margin-top:2px; font-size:.74rem }
    .perf-yoy-grid { display:grid; grid-template-columns:1fr 1fr; gap:14px; margin-top:10px }
    .perf-yoy-sub { background:#faf9f6; border:1px solid var(--soft-line); border-radius:8px; padding:10px 12px; min-width:0 }
    .perf-yoy-sub h3 { margin:0 0 6px }
    .perf-yoy-note { margin:8px 0 0; padding:7px 9px; border-radius:6px; background:var(--surface); border:1px solid var(--soft-line); font-size:.76rem; color:var(--muted); display:flex; justify-content:space-between; gap:8px; flex-wrap:wrap; font-variant-numeric:tabular-nums }
    .perf-yoy-note b { color:var(--ink) } .perf-yoy-note b.profit { color:var(--profit) } .perf-yoy-note b.loss { color:var(--loss) }
    .perf-yoy-legend { display:flex; gap:10px; font-size:.72rem; color:var(--muted); align-items:center }
    .perf-yoy-dot { display:inline-block; width:8px; height:8px; border-radius:2px; margin-right:4px; vertical-align:-1px }
    .perf-yoy table { min-width:0; width:100%; font-size:.78rem }
    .perf-yoy th { position:static; cursor:default; font-size:.68rem; padding:5px 6px; background:#ebe7dc }
    .perf-yoy td { padding:5px 6px }
    .perf-modal { position:fixed; inset:0; z-index:80; background:rgba(31,41,51,.55); display:grid; place-items:center; padding:16px }
    .perf-modal-card { width:min(1020px,100%); height:min(88vh,860px); background:var(--surface); border-radius:10px; border:1px solid var(--line); box-shadow:0 16px 40px rgba(0,0,0,.25); display:flex; flex-direction:column; overflow:hidden }
    .perf-modal-head { display:flex; align-items:center; gap:8px; flex-wrap:wrap; padding:12px 14px; border-bottom:1px solid var(--line); background:#f6f4ef }
    .perf-modal-head h2 { font-size:.98rem; margin-right:auto }
    .perf-modal-actions { display:flex; gap:6px; flex-wrap:wrap }
    .perf-modal-actions button { border:1px solid var(--line); background:var(--surface); color:var(--ink); border-radius:6px; padding:6px 10px; font:inherit; font-size:.8rem; font-weight:700; cursor:pointer }
    .perf-modal-actions button.primary { border-color:var(--accent); background:var(--accent); color:#fff }
    .perf-modal-actions button:hover { filter:brightness(.96) }
    .perf-modal-frame { flex:1; border:0; width:100%; background:#f6f4ef }
    @media(max-width:1100px) { .perf-kpis { grid-template-columns:repeat(3,1fr) } .perf-g21,.perf-g111,.perf-g11,.perf-yoy-grid { grid-template-columns:1fr } .perf-yoy-kpis { grid-template-columns:repeat(2,1fr) } }
    @media(max-width:560px) { .perf-kpis,.perf-yoy-kpis { grid-template-columns:repeat(2,1fr) } .perf-split { grid-template-columns:1fr } .perf-report-btn { margin-left:0 } }
"""

OTHER_PERFORMANCE_SCRIPT = r"""(()=>{
  const panel = document.querySelector('[data-panel="performance"]');
  const INITIAL = JSON.parse(document.getElementById('perf-data').textContent);
  let DATA = INITIAL;
  const $ = (s, r=panel) => r.querySelector(s), $$ = (s, r=panel) => [...r.querySelectorAll(s)];
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const money = v => v == null ? '—' : (v < 0 ? '−$' : v > 0 ? '+$' : '$') + Math.abs(Math.round(v)).toLocaleString('en-US');
  const plain = v => v == null ? '—' : '$' + Math.abs(Math.round(v)).toLocaleString('en-US');
  const pct = v => v == null ? '—' : Math.round(v * 100) + '%';
  const pf = v => v == null ? '—' : v === 'inf' ? '∞' : v.toFixed(2);
  const cls = v => v > 0 ? 'profit' : v < 0 ? 'loss' : '';
  const NS = 'http://www.w3.org/2000/svg';
  const el = (tag, attrs, parent) => { const n = document.createElementNS(NS, tag); for (const k in attrs) n.setAttribute(k, attrs[k]); parent && parent.appendChild(n); return n; };
  const color = { profit:'#3d9f72', loss:'#d6564a', lossText:'#b42318', accent:'#2f5d8c', soft:'#e8eef5', line:'#e4e1d8', ink:'#1f2933' };
  const tip = document.createElement('div'); tip.className = 'perf-tip'; document.body.appendChild(tip);
  const showTip = (e, html) => { tip.innerHTML = html; tip.style.opacity = 1; tip.style.left = Math.min(e.clientX + 14, innerWidth - tip.offsetWidth - 8) + 'px'; tip.style.top = (e.clientY + 14) + 'px'; };
  const hideTip = () => { tip.style.opacity = 0; };
  const hover = (node, html) => { node.addEventListener('mousemove', e => showTip(e, html)); node.addEventListener('mouseleave', hideTip); };
  const empty = (host, text=isFiltered() ? 'No closed trades with known P/L match these filters in this period.' : 'No closed trades with known P/L in this period.') => { host.innerHTML = `<div class="perf-empty">${text}</div>`; };
  // The page reloads itself on a timer, so the chosen period and open scorecards live in the URL.
  const params = new URLSearchParams(location.search);
  let period = DATA.periods[params.get('perf')] ? params.get('perf') : 'all';
  let yoyCurr = params.get('yoyCurr') || '';
  let yoyBase = params.get('yoyBase') || '';
  let showVix = params.get('perfVix') !== '0';
  const P = () => DATA.periods[period];
  const remember = () => {
    const url = new URL(location.href), open = $$('[data-perf-details]').filter(d => d.open).map(d => d.dataset.perfDetails);
    url.searchParams.set('perf', period); url.searchParams.set('perfOpen', open.join(','));
    yoyCurr ? url.searchParams.set('yoyCurr', yoyCurr) : url.searchParams.delete('yoyCurr');
    yoyBase ? url.searchParams.set('yoyBase', yoyBase) : url.searchParams.delete('yoyBase');
    showVix ? url.searchParams.delete('perfVix') : url.searchParams.set('perfVix', '0');
    DIMS.forEach(([d,, p]) => chosen[d].length ? url.searchParams.set(p, chosen[d].join(',')) : url.searchParams.delete(p));
    history.replaceState(null, '', url);
  };
  (params.get('perfOpen') || '').split(',').forEach(name => { const d = name && $(`[data-perf-details="${name}"]`); if (d) d.open = true; });

  function kpis() {
    const s = P().summary, wipes = s.aw && s.al ? Math.abs(s.al) / s.aw : null;
    const tiles = [
      ['Net P/L', `<strong class="${cls(s.net)}">${money(s.net)}</strong>`, `${s.n} closed trades${s.roc != null ? ' · ' + (s.roc * 100).toFixed(1) + '% on risk' : ''}`],
      ['Win rate', `<strong>${pct(s.win)}</strong>`, s.breakeven != null ? `Needs ${pct(s.breakeven)} to break even` : 'Break-even needs wins and losses'],
      ['Avg win / avg loss', `<strong><span class="profit">${plain(s.aw)}</span> / <span class="loss">${plain(s.al)}</span></strong>`, wipes ? `One loss wipes ${wipes.toFixed(1)} wins` : '—'],
      ['Profit factor', `<strong>${pf(s.pf)}</strong>`, '$ won per $1 lost'],
      ['Expectancy', `<strong class="${cls(s.avg)}">${money(s.avg)}</strong>`, 'Average per closed trade'],
      ['Max drawdown', `<strong class="${s.dd < 0 ? 'loss' : ''}">${money(s.dd)}</strong>`, `Longest losing run ${s.streak} · avg hold ${s.hold ?? '—'} days`],
    ];
    $('[data-perf-kpis]').innerHTML = tiles.map(([label, value, note]) => `<div class="perf-kpi"><span>${label}</span>${value}<small>${note}</small></div>`).join('');
    const unknown = s.closed - s.n, notes = [];
    if (unknown) notes.push(`${unknown} closed row(s) have unknown P/L and are left out`);
    if (P().undated) notes.push(`${P().undated} known-P/L row(s) without a close date count in totals but not the charts`);
    if (P().adj_unknown) notes.push(`${P().adj_unknown} closed row(s) tagged adjustment P/L unknown`);
    $('[data-perf-coverage]').textContent = notes.join(' · ');
  }

  function insights() {
    $('[data-perf-insights]').innerHTML = P().insights.map(item =>
      `<li class="${esc(item.kind)}"><i>${item.kind === 'leak' ? '!' : item.kind === 'edge' ? '✓' : 'i'}</i><div><b>${esc(item.subject)}</b> ${esc(item.text)}<small>${esc(item.detail)}</small></div></li>`).join('');
  }

  function equity(host, height) {
    const pts = P().equity, n = pts.length; host.innerHTML = '';
    if (n < 2) return empty(host, 'Need at least two dated closed trades to draw a curve.');
    const hasVix = showVix && pts.some(p => p[6] != null);
    const W = host.clientWidth || 800, padL = 50, padR = hasVix ? 34 : 10, eqH = height * .68, gap = 18, ddH = height - eqH - gap - 18;
    const svg = el('svg', { viewBox:`0 0 ${W} ${height}`, height, role:'img', 'aria-label':'Equity curve and drawdown' }, host);
    const x = i => padL + i / (n - 1) * (W - padL - padR);
    let peak = 0; const dd = pts.map(p => { peak = Math.max(peak, p[1]); return p[1] - peak; });
    const minDD = Math.min(0, ...dd), maxE = Math.max(0, ...pts.map(p => p[1])), minE = Math.min(0, ...pts.map(p => p[1]));
    const span = (maxE - minE) || 1, y = v => 6 + (maxE - v) / span * (eqH - 6);
    if (hasVix) {
      const vVals = pts.map(p => p[6]).filter(v => v != null);
      const minV = 10, maxV = Math.max(35, Math.ceil(Math.max(...vVals) / 5) * 5);
      const yV = v => 6 + (maxV - v) / (maxV - minV) * (eqH - 6);
      let inHigh = false, bandStart = 0;
      pts.forEach((p, i) => {
        const high = p[6] != null && p[6] >= 20;
        if (high && !inHigh) { inHigh = true; bandStart = x(i); }
        if ((!high || i === n - 1) && inHigh) {
          inHigh = false;
          el('rect', { x:bandStart, y:6, width:Math.max(x(i) - bandStart, 3), height:eqH - 6, fill:color.loss, opacity:.08 }, svg);
        }
      });
      el('line', { x1:padL, x2:W - padR, y1:yV(20), y2:yV(20), stroke:'#b54708', 'stroke-dasharray':'4 3', opacity:.45 }, svg);
      [15, 20, maxV].forEach(v => {
        el('text', { x:W - padR + 5, y:yV(v) + 4, 'text-anchor':'start', style: v === 20 ? 'fill:#b54708;font-weight:700;font-size:10px' : 'fill:#98a2b3;font-size:10px' }, svg).textContent = v;
      });
      let dv = '', openSeg = false;
      pts.forEach((p, i) => {
        if (p[6] == null) { openSeg = false; return; }
        dv += (openSeg ? 'L' : 'M') + x(i).toFixed(1) + ',' + yV(p[6]).toFixed(1);
        openSeg = true;
      });
      if (dv) el('path', { d:dv, fill:'none', stroke:'#c26d1f', 'stroke-width':1.5, opacity:.85 }, svg);
    }
    const step = [100, 250, 500, 1000, 2500, 5000, 10000].find(s => span / s <= 5) || 25000;
    for (let v = Math.ceil(minE / step) * step; v <= maxE; v += step) {
      el('line', { x1:padL, x2:W - padR, y1:y(v), y2:y(v), stroke:color.line }, svg);
      el('text', { x:padL - 6, y:y(v) + 4, 'text-anchor':'end' }, svg).textContent = money(v).replace('+', '');
    }
    let d = ''; pts.forEach((p, i) => { d += (i ? 'L' : 'M') + x(i).toFixed(1) + ',' + y(p[1]).toFixed(1); });
    el('path', { d:`${d}L${x(n - 1)},${y(0)}L${x(0)},${y(0)}Z`, fill:color.soft, opacity:.7 }, svg);
    el('path', { d, fill:'none', stroke:color.accent, 'stroke-width':2, 'stroke-linejoin':'round' }, svg);
    const last = pts[n - 1];
    el('circle', { cx:x(n - 1), cy:y(last[1]), r:4, fill:color.accent, stroke:'#fff', 'stroke-width':2 }, svg);
    el('text', { x:x(n - 1) - 6, y:y(last[1]) - 9, 'text-anchor':'end', style:`font-weight:700;fill:${color.ink}` }, svg).textContent = money(last[1]);
    const top = eqH + gap, yd = v => top + (minDD ? v / minDD : 0) * ddH;
    el('line', { x1:padL, x2:W - padR, y1:top, y2:top, stroke:color.line }, svg);
    let dp = `M${x(0)},${top}`; dd.forEach((v, i) => { dp += `L${x(i).toFixed(1)},${yd(v).toFixed(1)}`; }); dp += `L${x(n - 1)},${top}Z`;
    el('path', { d:dp, fill:color.loss, opacity:.35 }, svg);
    el('text', { x:padL + 4, y:top + 12, style:'font-size:10px' }, svg).textContent = 'DRAWDOWN';
    el('text', { x:padL - 6, y:top + ddH + 4, 'text-anchor':'end' }, svg).textContent = money(minDD);
    if (minDD < 0) { const wi = dd.indexOf(minDD), right = x(wi) > W * .7;
      el('text', { x:x(wi) + (right ? -6 : 6), y:yd(minDD) + 2, 'text-anchor':right ? 'end' : 'start', style:`fill:${color.lossText};font-weight:700` }, svg).textContent = `Worst ${money(minDD)} · ${pts[wi][0]}`; }
    el('text', { x:padL, y:top + ddH + 16 }, svg).textContent = pts[0][0];
    el('text', { x:W - padR, y:top + ddH + 16, 'text-anchor':'end' }, svg).textContent = pts[n - 1][0];
    const cross = el('line', { y1:0, y2:top + ddH, stroke:color.ink, 'stroke-dasharray':'3 3', opacity:0 }, svg);
    const hit = el('rect', { x:padL, y:0, width:W - padL - padR, height:top + ddH, fill:'transparent' }, svg);
    hit.addEventListener('mousemove', e => {
      const r = svg.getBoundingClientRect(), mx = (e.clientX - r.left) * W / r.width;
      const i = Math.max(0, Math.min(n - 1, Math.round((mx - padL) / (W - padL - padR) * (n - 1)))), p = pts[i];
      cross.setAttribute('x1', x(i)); cross.setAttribute('x2', x(i)); cross.setAttribute('opacity', .5);
      const vixLine = p[5] != null && p[6] != null ? `<br>VIX ${p[5].toFixed(1)} → ${p[6].toFixed(1)} (${p[6] - p[5] >= 0 ? '+' : ''}${(p[6] - p[5]).toFixed(1)})` : p[6] != null ? `<br>Close VIX ${p[6].toFixed(1)}` : '';
      showTip(e, `<b>${esc(p[0])} · ${esc(p[2])}</b>${esc(p[3])}<br>Trade ${money(p[4])}<br>Cumulative ${money(p[1])}<br>Below peak ${money(dd[i])}${vixLine}`);
    });
    hit.addEventListener('mouseleave', () => { cross.setAttribute('opacity', 0); hideTip(); });
  }

  function months(host) {
    const m = P().months; host.innerHTML = '';
    if (!m.some(row => row.n)) return empty(host);
    const H = 190, W = host.clientWidth || 400, padL = 46, padB = 18, max = Math.max(1, ...m.map(row => Math.abs(row.net)));
    const svg = el('svg', { viewBox:`0 0 ${W} ${H}`, height:H, role:'img', 'aria-label':'Net P/L by close month' }, host);
    const mid = (H - padB) / 2, s = v => v / max * (mid - 6), bw = (W - padL) / m.length;
    el('line', { x1:padL, x2:W, y1:mid, y2:mid, stroke:color.line }, svg);
    [max, -max].forEach(v => { el('text', { x:padL - 6, y:mid - s(v) + 4, 'text-anchor':'end' }, svg).textContent = money(v); });
    const every = Math.ceil(m.length / 8);
    m.forEach((row, i) => {
      const h = Math.abs(s(row.net)), w = Math.max(2, Math.min(28, bw * .64)), x0 = padL + i * bw + (bw - w) / 2;
      if (row.n) el('rect', { x:x0, y:row.net >= 0 ? mid - h : mid, width:w, height:Math.max(h, 1), rx:3, fill:row.net >= 0 ? color.profit : color.loss }, svg);
      const name = new Date(row.month + '-01T12:00:00').toLocaleDateString('en-GB', { month:'short', year:'2-digit' });
      if (i % every === 0) el('text', { x:x0 + w / 2, y:H - 4, 'text-anchor':'middle' }, svg).textContent = name;
      hover(el('rect', { x:padL + i * bw, y:0, width:bw, height:H - padB, fill:'transparent' }, svg),
        `<b>${name}</b>Net ${money(row.net)}<br>${row.n} trades${row.n ? ' · ' + pct(row.win) + ' win · PF ' + pf(row.pf) : ''}`);
    });
  }

  function hist(host) {
    const pnls = P().pnls; host.innerHTML = '';
    if (!pnls.length) return empty(host);
    const step = 25, lo = Math.floor(Math.min(0, ...pnls) / step) * step, hi = Math.ceil(Math.max(step, ...pnls) / step) * step + step;
    const nb = (hi - lo) / step, bins = Array(nb).fill(0); pnls.forEach(p => bins[Math.min(nb - 1, Math.floor((p - lo) / step))]++);
    const H = 190, W = host.clientWidth || 400, padB = 18, max = Math.max(...bins), bw = W / nb, y = v => (H - padB) - v / max * (H - padB - 16);
    const svg = el('svg', { viewBox:`0 0 ${W} ${H}`, height:H, role:'img', 'aria-label':'Distribution of trade P/L' }, host);
    bins.forEach((c, i) => { if (!c) return; const from = lo + i * step;
      el('rect', { x:i * bw + 1, y:y(c), width:Math.max(1, bw - 2), height:(H - padB) - y(c), rx:2, fill:from >= 0 ? color.profit : color.loss }, svg);
      hover(el('rect', { x:i * bw, y:0, width:bw, height:H - padB, fill:'transparent' }, svg), `<b>${money(from)} to ${money(from + step)}</b>${c} trade${c === 1 ? '' : 's'}`); });
    const xv = v => (v - lo) / (hi - lo) * W;
    el('line', { x1:0, x2:W, y1:H - padB, y2:H - padB, stroke:color.line }, svg);
    const tick = [50, 100, 200, 250, 500, 1000, 2500].find(t => (hi - lo) / t <= 6) || 5000;
    for (let v = Math.ceil(lo / tick) * tick; v <= hi; v += tick) el('text', { x:Math.max(16, Math.min(W - 16, xv(v))), y:H - 4, 'text-anchor':'middle' }, svg).textContent = money(v);
    const s = P().summary;
    [[s.al, 'Avg loss', color.lossText], [s.aw, 'Avg win', '#0b7a4b']].forEach(([v, label, c], k) => { if (v == null) return;
      el('line', { x1:xv(v), x2:xv(v), y1:10, y2:H - padB, stroke:c, 'stroke-dasharray':'3 3' }, svg);
      el('text', { x:xv(v) + (k ? 4 : -4), y:8, 'text-anchor':k ? 'start' : 'end', style:`fill:${c};font-weight:700` }, svg).textContent = `${label} ${money(v)}`; });
  }

  function rank(host, rows, { min=0, max } = {}) {
    if (!rows.length) return empty(host);
    const top = max || Math.max(1, ...rows.map(r => Math.abs(r.net)));
    host.innerHTML = rows.map(r => `<div class="perf-row${r.n < min ? ' thin' : ''}"><span>${esc(r.label)}<em>${r.n}</em></span><span class="perf-bar"><i class="${r.net >= 0 ? 'p' : 'n'}" style="width:${Math.abs(r.net) / top * 50}%"></i></span><b class="${cls(r.net)}">${money(r.net)}</b></div>`).join('');
    $$('.perf-row', host).forEach((row, i) => { const r = rows[i];
      hover(row, `<b>${esc(r.label)}</b>${r.n} trades · ${pct(r.win)} win<br>Avg win ${plain(r.aw)} · avg loss ${plain(r.al)}<br>PF ${pf(r.pf)} · ${r.roc == null ? '—' : (r.roc * 100).toFixed(1) + '%'} on risk`); });
  }

  const columns = [['label', 'Name'], ['n', 'Trades'], ['net', 'Net P/L'], ['win', 'Win %'], ['breakeven', 'Break-even win %'], ['avg', 'Avg / trade'], ['aw', 'Avg win'], ['al', 'Avg loss'], ['pf', 'Profit factor'], ['roc', 'Return on risk'], ['hold', 'Avg hold (d)']];
  const sorts = { strategy:{ key:'net', dir:-1 }, symbol:{ key:'net', dir:-1 } };
  function table(name) {
    const host = $(`[data-perf-table="${name}"]`), st = sorts[name], filter = name === 'symbol' ? $('[data-perf-symbol-search]').value.trim().toLowerCase() : '';
    const all = P().groups[name], top = Math.max(1, ...all.map(r => Math.abs(r.net)));
    const value = (r, k) => k === 'pf' ? (r.pf === 'inf' ? Infinity : r.pf) : r[k];
    const rows = all.filter(r => r.label.toLowerCase().includes(filter)).sort((a, b) => {
      const av = value(a, st.key), bv = value(b, st.key);
      if (av == null || bv == null) return av == null ? (bv == null ? 0 : 1) : -1;
      return (av > bv ? 1 : av < bv ? -1 : 0) * st.dir; });
    if (!all.length) return empty(host);
    host.innerHTML = `<table><thead><tr>${columns.map(([k, t]) => `<th data-key="${k}"${st.key === k ? ` aria-sort="${st.dir > 0 ? 'ascending' : 'descending'}"` : ''}>${t}${st.key === k ? (st.dir > 0 ? ' ↑' : ' ↓') : ''}</th>`).join('')}</tr></thead><tbody>${rows.map(r => {
      const below = r.breakeven != null && r.win != null && r.win < r.breakeven;
      return `<tr class="${r.n < 5 ? 'thin' : ''}"><td>${esc(r.label)}</td><td>${r.n}</td><td class="${cls(r.net)}"><b>${money(r.net)}</b><span class="perf-bar"><i class="${r.net >= 0 ? 'p' : 'n'}" style="width:${Math.abs(r.net) / top * 50}%"></i></span></td><td>${pct(r.win)}</td><td class="${r.breakeven == null ? '' : below ? 'loss' : 'profit'}">${pct(r.breakeven)}</td><td class="${cls(r.avg)}">${money(r.avg)}</td><td>${plain(r.aw)}</td><td>${plain(r.al)}</td><td class="${typeof r.pf === 'number' && r.pf < 1 ? 'loss' : ''}">${pf(r.pf)}</td><td class="${cls(r.roc)}">${r.roc == null ? '—' : (r.roc * 100).toFixed(1) + '%'}</td><td>${r.hold ?? '—'}</td></tr>`; }).join('')}</tbody></table>`;
    $$('th', host).forEach(th => th.addEventListener('click', () => { const k = th.dataset.key; sorts[name] = { key:k, dir:st.key === k ? -st.dir : (k === 'label' ? 1 : -1) }; table(name); }));
  }

  function openRisk() {
    const rows = DATA.open, host = $('[data-perf-open]');
    if (!rows.length) return empty(host, isFiltered() ? 'No open trades match these filters.' : 'No open trades.');
    const known = rows.filter(r => r.risk != null).reduce((a, r) => a + r.risk, 0), unknown = rows.filter(r => r.risk == null).length;
    host.innerHTML = rows.map(r => `<div><span><b>${esc(r.symbol)}</b> ${esc(r.strategy)} <small>exp ${esc(r.expiration)}</small></span><span>${esc(r.risk_text)}</span></div>`).join('')
      + `<div class="total"><b>Total known risk</b><b>${plain(known)}${unknown ? ` + ${unknown} undefined/unknown` : ''}</b></div>`;
  }

  function resolveYoy() {
    const yrs = DATA.year_periods || [];
    if (yrs.length < 2) return null;
    const byKey = new Map(yrs.map(y => [y.key, y]));
    const curr = byKey.get(yoyCurr) || yrs[0];
    let base = byKey.get(yoyBase) || yrs.find(y => y.key !== curr.key);
    if (!base || base.key === curr.key) base = yrs.find(y => y.key !== curr.key);
    if (!base) return null;
    yoyCurr = curr.key; yoyBase = base.key;
    return { base, curr, baseP: DATA.periods[base.key], currP: DATA.periods[curr.key], yrs };
  }

  function yoyWaterfall(host, baseMeta, currMeta, bs, cs) {
    host.innerHTML = '';
    if (!bs.n || !cs.n) return empty(host, 'Need closed trades in both selected years to decompose the P/L change.');
    const n1 = bs.n, n2 = cs.n, avg1 = bs.avg || 0;
    const w1 = bs.wins / n1, w2 = cs.wins / n2, l1 = bs.losses / n1, l2 = cs.losses / n2;
    const aw1 = bs.aw || 0, aw2 = cs.aw || 0, al1 = bs.al || 0, al2 = cs.al || 0;
    const dVol = (n2 - n1) * avg1;
    const dWr = n2 * ((w2 - w1) * aw1 + (l2 - l1) * al1);
    const dAw = n2 * w2 * (aw2 - aw1);
    const dAl = n2 * l2 * (al2 - al1);
    const s1 = bs.net, s2 = s1 + dVol, s3 = s2 + dWr, s4 = s3 + dAw, s5 = cs.net;
    const steps = [
      { label: baseMeta.label, sub: `${n1} trades`, start: 0, end: s1, total: true },
      { label: 'Volume', sub: `${n1}→${n2}`, start: s1, end: s2, delta: dVol },
      { label: 'Win rate', sub: `${pct(bs.win)}→${pct(cs.win)}`, start: s2, end: s3, delta: dWr },
      { label: 'Avg win', sub: `${plain(bs.aw)}→${plain(cs.aw)}`, start: s3, end: s4, delta: dAw },
      { label: 'Avg loss', sub: `${plain(bs.al)}→${plain(cs.al)}`, start: s4, end: s5, delta: dAl },
      { label: currMeta.label, sub: `${n2} trades`, start: 0, end: s5, total: true },
    ];
    const H = 195, W = host.clientWidth || 460, padL = 48, padR = 10, padT = 20, padB = 34;
    const vals = [0, s1, s2, s3, s4, s5];
    const hi = Math.max(100, ...vals) * 1.15, lo = Math.min(0, ...vals) * 1.15;
    const span = (hi - lo) || 1, y = v => padT + (hi - v) / span * (H - padT - padB);
    const svg = el('svg', { viewBox:`0 0 ${W} ${H}`, height:H, role:'img', 'aria-label':'Year over year P/L bridge waterfall' }, host);
    el('line', { x1:padL, x2:W - padR, y1:y(0), y2:y(0), stroke:color.line }, svg);
    [hi / 1.15, 0, lo < 0 ? lo / 1.15 : null].filter(v => v != null).forEach(v => {
      el('line', { x1:padL, x2:W - padR, y1:y(v), y2:y(v), stroke:color.line, 'stroke-dasharray': v === 0 ? '' : '2 3' }, svg);
      el('text', { x:padL - 5, y:y(v) + 4, 'text-anchor':'end' }, svg).textContent = money(v);
    });
    const bw = (W - padL - padR) / steps.length;
    const totalDelta = cs.net - bs.net;
    steps.forEach((st, i) => {
      const x0 = padL + i * bw + bw * .16, w = bw * .68;
      const yTop = y(Math.max(st.start, st.end)), yBot = y(Math.min(st.start, st.end)), h = Math.max(yBot - yTop, 3);
      const fill = st.total ? (i === 0 ? color.accent : '#2f8c7a') : (st.delta >= 0 ? color.profit : color.loss);
      const rect = el('rect', { x:x0, y:yTop, width:w, height:h, rx:3, fill }, svg);
      if (i < steps.length - 1 && !steps[i + 1].total) {
        el('line', { x1:x0 + w, x2:padL + (i + 1) * bw + bw * .16, y1:y(st.end), y2:y(st.end), stroke:color.line, 'stroke-dasharray':'2 2' }, svg);
      }
      const val = st.total ? st.end : st.delta;
      el('text', { x:x0 + w / 2, y:yTop - 5, 'text-anchor':'middle', style:`font-weight:700;font-size:10px;fill:${!st.total && val < 0 ? color.lossText : color.ink}` }, svg).textContent = money(val);
      el('text', { x:x0 + w / 2, y:H - 18, 'text-anchor':'middle', style:`font-weight:700;font-size:10px;fill:${color.ink}` }, svg).textContent = st.label;
      el('text', { x:x0 + w / 2, y:H - 5, 'text-anchor':'middle', style:'font-size:9px' }, svg).textContent = st.sub;
      const share = !st.total && totalDelta ? ` (${Math.round(val / totalDelta * 100)}% of ${money(totalDelta)} swing)` : '';
      hover(rect, `<b>${esc(st.label)}</b>${money(val)}${esc(share)}<br>${esc(st.sub)}`);
    });
  }

  function yoySeverity(host, baseMeta, currMeta, bl, cl) {
    host.innerHTML = '';
    if (!bl.covered && !cl.covered) return empty(host, 'No defined-risk losing trades in the selected years.');
    const H = 195, W = host.clientWidth || 460, padL = 28, padR = 8, padT = 18, padB = 24;
    const svg = el('svg', { viewBox:`0 0 ${W} ${H}`, height:H, role:'img', 'aria-label':'Loss severity as percent of max risk' }, host);
    const maxN = Math.max(1, ...bl.buckets.map(b => b.n), ...cl.buckets.map(b => b.n));
    const y = v => padT + (maxN - v) / maxN * (H - padT - padB);
    [0, Math.ceil(maxN / 2), maxN].forEach(v => {
      el('line', { x1:padL, x2:W - padR, y1:y(v), y2:y(v), stroke:color.line, 'stroke-dasharray': v === 0 ? '' : '2 3' }, svg);
      el('text', { x:padL - 5, y:y(v) + 4, 'text-anchor':'end' }, svg).textContent = v;
    });
    const gw = (W - padL - padR) / bl.buckets.length;
    bl.buckets.forEach((b1, i) => {
      const b2 = cl.buckets[i], cx = padL + i * gw, w = gw * .34;
      [[b1, cx + gw * .12, color.accent, baseMeta.label], [b2, cx + gw * .12 + w + 3, i >= 3 ? color.loss : '#2f8c7a', currMeta.label]].forEach(([b, xPos, fill, yrLbl]) => {
        if (!b.n) return;
        const h = (H - padB) - y(b.n);
        const r = el('rect', { x:xPos, y:y(b.n), width:w, height:Math.max(h, 2), rx:2.5, fill }, svg);
        el('text', { x:xPos + w / 2, y:y(b.n) - 4, 'text-anchor':'middle', style:`font-size:10px;font-weight:700;fill:${fill === color.loss ? color.lossText : color.ink}` }, svg).textContent = b.n;
        hover(r, `<b>${esc(yrLbl)} · ${esc(b.label)} of max risk</b>${b.n} losing trade${b.n === 1 ? '' : 's'}<br>Total ${money(b.net)}`);
      });
      el('text', { x:cx + gw / 2, y:H - 6, 'text-anchor':'middle' }, svg).textContent = b1.label;
    });
  }

  function yoySection() {
    const section = $('[data-perf-yoy]');
    if (!section) return;
    const resolved = resolveYoy();
    if (!resolved) { section.hidden = true; return; }
    section.hidden = false;
    const { base, curr, baseP, currP, yrs } = resolved;
    const bs = baseP.summary, cs = currP.summary, bl = baseP.loss_severity, cl = currP.loss_severity;
    const bp = baseP.plan_adherence, cp = currP.plan_adherence;
    const currSel = $('[data-yoy-curr]'), baseSel = $('[data-yoy-base]');
    const opts = yrs.map(y => `<option value="${esc(y.key)}">${esc(y.label)}</option>`).join('');
    if (currSel.innerHTML !== opts) currSel.innerHTML = opts;
    if (baseSel.innerHTML !== opts) baseSel.innerHTML = opts;
    currSel.value = curr.key; baseSel.value = base.key;

    const bMargin = bs.win != null && bs.breakeven != null ? (bs.win - bs.breakeven) * 100 : null;
    const cMargin = cs.win != null && cs.breakeven != null ? (cs.win - cs.breakeven) * 100 : null;
    const deltaNet = cs.net - bs.net;
    const cards = [
      ['Net P/L', `<strong class="${cls(cs.net)}">${money(cs.net)}</strong><em>vs ${money(bs.net)}</em>`, `${money(deltaNet)} YoY · ${cs.n} vs ${bs.n} trades`],
      ['Win rate &amp; margin', `<strong>${pct(cs.win)}</strong><em>vs ${pct(bs.win)}</em>`, `Over break-even: ${cMargin == null ? '—' : (cMargin >= 0 ? '+' : '') + cMargin.toFixed(1) + 'pp'} (was ${bMargin == null ? '—' : (bMargin >= 0 ? '+' : '') + bMargin.toFixed(1) + 'pp'})`],
      ['Avg win / avg loss', `<strong><span class="profit">${plain(cs.aw)}</span> / <span class="loss">${plain(cs.al)}</span></strong>`, `${base.label}: ${plain(bs.aw)} / ${plain(bs.al)}`],
      ['Profit factor &amp; DD', `<strong>${pf(cs.pf)}</strong><em>vs ${pf(bs.pf)}</em>`, `Max DD ${money(cs.dd)} (was ${money(bs.dd)})`],
    ];
    $('[data-yoy-kpis]').innerHTML = cards.map(([label, pair, note]) => `<div class="perf-yoy-kpi"><span>${label}</span><div class="pair">${pair}</div><small>${note}</small></div>`).join('');
    yoyWaterfall($('[data-yoy-waterfall]'), base, curr, bs, cs);
    yoySeverity($('[data-yoy-severity]'), base, curr, bl, cl);
    $('[data-yoy-sev-legend]').innerHTML = `<span><i class="perf-yoy-dot" style="background:${color.accent}"></i>${esc(base.label)}</span><span><i class="perf-yoy-dot" style="background:#2f8c7a"></i>${esc(curr.label)}</span><span><i class="perf-yoy-dot" style="background:${color.loss}"></i>${esc(curr.label)} ≥70%</span>`;
    $('[data-yoy-sev-note]').innerHTML = `<span>≥90% max risk: <b>${bl.max_n}</b> in ${esc(base.label)} (${money(bl.max_net)}) → <b class="${cl.max_n > bl.max_n ? 'loss' : ''}">${cl.max_n}</b> in ${esc(curr.label)} (${money(cl.max_net)})</span><span>Median loss: <b>${bl.median_pct == null ? '—' : Math.round(bl.median_pct * 100) + '%'}</b> → <b>${cl.median_pct == null ? '—' : Math.round(cl.median_pct * 100) + '%'}</b> of risk</span>`;

    // Strategy YoY table (sorted by largest absolute swing)
    const bStrats = new Map(baseP.groups.strategy.map(r => [r.key, r]));
    const cStrats = new Map(currP.groups.strategy.map(r => [r.key, r]));
    const keys = [...new Set([...bStrats.keys(), ...cStrats.keys()])];
    const stratRows = keys.map(k => {
      const a = bStrats.get(k), b = cStrats.get(k);
      const aNet = a ? a.net : 0, bNet = b ? b.net : 0;
      return { label: (b || a).label, an: a ? a.n : 0, aNet, bn: b ? b.n : 0, bNet, delta: bNet - aNet };
    }).sort((x, y) => Math.abs(y.delta) - Math.abs(x.delta)).slice(0, 8);
    $('[data-yoy-strategies]').innerHTML = stratRows.length
      ? `<table><thead><tr><th>Strategy</th><th>${esc(base.label)}</th><th>${esc(curr.label)}</th><th>YoY Δ</th></tr></thead><tbody>${stratRows.map(r => `<tr><td>${esc(r.label)}</td><td class="${cls(r.aNet)}">${money(r.aNet)} <small style="display:inline">(${r.an})</small></td><td class="${cls(r.bNet)}"><b>${money(r.bNet)}</b> <small style="display:inline">(${r.bn})</small></td><td class="${cls(r.delta)}"><b>${money(r.delta)}</b></td></tr>`).join('')}</tbody></table>`
      : '<div class="perf-empty">No closed trades to compare.</div>';

    // Trade-plan adherence & DTE YoY table
    const fmtCell = blk => blk.n ? `<b class="${cls(blk.net)}">${money(blk.net)}</b> <small style="display:inline">${blk.n} · ${pct(blk.win)}</small>` : '—';
    const planRows = [
      ['30+ DTE closed ≥21 DTE left', bp.dte_21_closed_ge_21, cp.dte_21_closed_ge_21],
      ['30+ DTE held <21 DTE left', bp.dte_21_held_lt_21, cp.dte_21_held_lt_21],
      ['Short-dated (≤7 DTE)', bp.short_dated, cp.short_dated],
      ['Swing entries (8+ DTE)', bp.swing, cp.swing],
      ['Rolled defined-risk', bp.rolled_defined_risk, cp.rolled_defined_risk],
    ];
    if (DATA.vix_available) {
      planRows.push(['Entry VIX < 20 (calm/normal)', bp.vix_lt_20, cp.vix_lt_20]);
      planRows.push(['Entry VIX ≥ 20 (elevated+)', bp.vix_ge_20, cp.vix_ge_20]);
    }
    $('[data-yoy-plan]').innerHTML = `<table><thead><tr><th>Trade-plan checkpoint</th><th>${esc(base.label)}</th><th>${esc(curr.label)}</th></tr></thead><tbody>${planRows.map(([lbl, a, b]) => `<tr><td>${esc(lbl)}</td><td>${fmtCell(a)}</td><td>${fmtCell(b)}</td></tr>`).join('')}</tbody></table>`;
  }

  function draw() {
    if (panel.hidden) return;
    const p = P(), groups = p.groups, symbols = groups.symbol;
    $$('[data-perf-period]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.perfPeriod === period)));
    const vixToggle = $('[data-perf-vix-toggle]');
    if (vixToggle) {
      vixToggle.hidden = !DATA.vix_available;
      const box = $('input', vixToggle);
      if (box) box.checked = showVix;
    }
    const vixSection = $('[data-perf-vix-section]');
    if (vixSection) {
      vixSection.hidden = !DATA.vix_available;
      if (DATA.vix_available) {
        rank($('[data-perf-rank="vix"]'), groups.vix || [], { min:5 });
        rank($('[data-perf-rank="vix-change"]'), groups.vix_change || [], { min:5 });
      }
    }
    kpis(); insights(); filteredLine(); yoySection();
    equity($('[data-perf-chart="equity"]'), 330); months($('[data-perf-chart="months"]')); hist($('[data-perf-chart="hist"]'));
    rank($('[data-perf-rank="strategy"]'), p.strategy_compact);
    rank($('[data-perf-rank="dte"]'), groups.dte, { min:5 }); rank($('[data-perf-rank="hold"]'), groups.hold, { min:5 }); rank($('[data-perf-rank="weekday"]'), groups.weekday, { min:5 });
    const top = Math.max(1, ...symbols.map(r => Math.abs(r.net)));
    rank($('[data-perf-rank="symbol-best"]'), symbols.filter(r => r.net > 0).slice(0, 7), { max:top });
    rank($('[data-perf-rank="symbol-worst"]'), symbols.filter(r => r.net < 0).reverse().slice(0, 7), { max:top });
    $('[data-perf-symbol-count]').textContent = `${symbols.length} traded · best and worst 7`;
    table('strategy'); table('symbol'); openRisk();
  }

  // Strategy / symbol / DTE filters. The server recomputes the whole payload for a filter set,
  // so the page only swaps DATA and redraws. Selections live in the URL to survive the reload timer.
  const DIMS = [['strategy', 'Strategy', 'perfStrategy'], ['symbol', 'Symbol', 'perfSymbol'], ['dte', 'DTE', 'perfDte'], ['vix', 'VIX', 'perfVixFilter']];
  const OPTIONS = INITIAL.filter_options || null;
  const token = document.documentElement.dataset.uploadToken || '';
  // Not the literal placeholder: the server swaps every copy of it in the page, this script included.
  // Built in pieces so the server's placeholder rewrite leaves this comparison alone.
  const served = !!token && token !== ['__INDEX', '0DTE', 'UPLOAD', 'TOKEN__'].join('_');
  const labels = Object.fromEntries(DIMS.map(([d]) => [d, new Map(((OPTIONS || {})[d] || []).map(o => [o.key, o.label]))]));
  const tidy = (d, keys) => ((OPTIONS || {})[d] || []).map(o => o.key).filter(k => keys.includes(k));
  const copy = f => Object.fromEntries(DIMS.map(([d]) => [d, [...f[d]]]));
  const same = (a, b) => DIMS.every(([d]) => a[d].join(',') === b[d].join(','));
  let applied = Object.fromEntries(DIMS.map(([d]) => [d, tidy(d, (INITIAL.filters || {})[d] || [])]));
  let chosen = OPTIONS && served ? Object.fromEntries(DIMS.map(([d,, p]) => [d, tidy(d, (params.get(p) || '').split(','))])) : copy(applied);
  const isFiltered = () => DIMS.some(([d]) => applied[d].length);
  const msgHost = $('[data-perf-filter-msg]'), chipsHost = $('[data-perf-chips]'), clearButton = $('[data-perf-clear]');
  const message = (text, error=false) => { msgHost.textContent = text; msgHost.classList.toggle('error', error); };
  const describe = (f, d) => { const keys = f[d];
    return keys.length > 3 ? `${keys.length} ${d === 'symbol' ? 'symbols' : d === 'strategy' ? 'strategies' : d === 'vix' ? 'VIX regimes' : 'DTE buckets'}` : keys.map(k => labels[d].get(k) || k).join(' or '); };

  function filteredLine() {
    const host = $('[data-perf-filtered]'), parts = DIMS.filter(([d]) => applied[d].length).map(([d]) => describe(applied, d));
    host.hidden = !parts.length;
    host.innerHTML = parts.length ? `Filtered: ${esc(parts.join(' · '))}<small>Every number below covers matching trades only.</small>` : '';
  }

  const failure = (status, body) => status === 403 ? 'The dashboard rejected the request; reload the page.'
    : status === 404 ? "This dashboard server doesn't support filters yet."
    : status === 400 ? `Filter not accepted${body && body.error ? ': ' + body.error : ''}.`
    : status ? `Server error (${status}).` : "Couldn't reach the dashboard server.";
  let requestId = 0, controller = null, pending = null, loadedOnce = false;
  async function load() {
    clearTimeout(pending); controller && controller.abort();
    const id = ++requestId, want = copy(chosen);
    if (!DIMS.some(([d]) => want[d].length) && !DIMS.some(([d]) => (INITIAL.filters || {})[d]?.length)) {
      // Back to no filters: the page's own embedded data is already the unfiltered answer.
      DATA = INITIAL; applied = want; loadedOnce = true; panel.removeAttribute('aria-busy'); message(''); return draw();
    }
    const query = new URLSearchParams(); DIMS.forEach(([d]) => want[d].forEach(k => query.append(d, k)));
    controller = new AbortController(); panel.setAttribute('aria-busy', 'true'); message('Updating…');
    let status = 0, body = null;
    try {
      const response = await fetch('/api/performance?' + query, { headers:{ 'X-Dashboard-Token':token }, cache:'no-store', signal:controller.signal });
      status = response.status; body = await response.json().catch(() => null);
      if (id !== requestId) return;
      if (!response.ok || !body || !body.periods) throw new Error();
      DATA = body; applied = want; loadedOnce = true; if (!DATA.periods[period]) period = 'all';
      panel.removeAttribute('aria-busy'); message(''); draw();
    } catch (error) {
      if (id !== requestId || (error && error.name === 'AbortError')) return;
      panel.removeAttribute('aria-busy');
      const reason = status >= 200 && status < 300 ? 'Unexpected reply from the server.' : failure(status, body);
      // Straight after a reload nothing is applied yet: keep the saved filters so the next refresh retries them.
      if (!loadedOnce) return message(`${reason} Showing unfiltered numbers until the next refresh.`, true);
      chosen = copy(applied); remember(); renderChips();
      message(`${reason} Showing the previous results.`, true);
    }
  }
  const changed = (wait=0) => { remember(); renderChips(); clearTimeout(pending); controller && controller.abort(); pending = setTimeout(load, wait); };

  const chip = (d, name, text, key, title='') => `<span class="perf-chip"${title ? ` title="${esc(title)}"` : ''}><span><b>${name}:</b> ${esc(text)}</span><button type="button" data-chip-dim="${d}"${key == null ? '' : ` data-chip-key="${esc(key)}"`} aria-label="Remove ${name} filter ${esc(text)}">×</button></span>`;
  function renderChips() {
    const parts = [];
    DIMS.forEach(([d, name]) => {
      const keys = chosen[d];
      if (keys.length > 3) parts.push(chip(d, name, `${keys.length} selected`, null, keys.map(k => labels[d].get(k)).join(', ')));
      else keys.forEach(k => parts.push(chip(d, name, labels[d].get(k) || k, k)));
    });
    chipsHost.innerHTML = parts.join(''); clearButton.hidden = !parts.length;
    if (openDim) syncChecks(openDim);
  }

  let openDim = null;
  const pop = d => $(`#perf-pop-${d}`), trigger = d => $(`[data-perf-filter="${d}"] .perf-add`);
  const syncChecks = d => $$('input[type=checkbox]', pop(d)).forEach(box => { box.checked = chosen[d].includes(box.value); });
  const visibleBoxes = d => $$('li:not([hidden]) input[type=checkbox]', pop(d));
  function closePop(focus=false) {
    if (!openDim) return; const d = openDim; openDim = null;
    pop(d).hidden = true; trigger(d).setAttribute('aria-expanded', 'false'); if (focus) trigger(d).focus();
  }
  function openPop(d) {
    closePop(); openDim = d; syncChecks(d); pop(d).hidden = false; trigger(d).setAttribute('aria-expanded', 'true');
    ($('.perf-search', pop(d)) || visibleBoxes(d)[0])?.focus();
  }
  if (OPTIONS) {
    $('[data-perf-filters]').hidden = false;
    DIMS.forEach(([d, name]) => {
      const host = pop(d), options = OPTIONS[d] || [];
      const wrap = $(`[data-perf-filter="${d}"]`);
      if (d === 'vix' && !options.length && wrap) { wrap.hidden = true; return; }
      host.innerHTML = (d === 'symbol' ? `<input type="search" class="perf-search" placeholder="Search symbols…" aria-label="Search symbols">` : '')
        + `<div class="perf-pop-head"><span>${name}</span><span>Closed trades</span></div>`
        + (options.length ? `<ul>${options.map(o => `<li data-label="${esc(String(o.label).toLowerCase())}"><label><input type="checkbox" value="${esc(o.key)}"><span>${esc(o.label)}</span><em>${o.n}</em></label></li>`).join('')}</ul>` : '')
        + `<p${options.length ? ' hidden' : ''} data-perf-pop-empty>${options.length ? 'No matches.' : 'Nothing to filter yet.'}</p>`;
      trigger(d).addEventListener('click', () => openDim === d ? closePop(true) : openPop(d));
      host.addEventListener('change', e => {
        if (!e.target.matches('input[type=checkbox]')) return;
        chosen[d] = tidy(d, e.target.checked ? [...chosen[d], e.target.value] : chosen[d].filter(k => k !== e.target.value));
        changed(250);
      });
      const search = $('.perf-search', host);
      search && search.addEventListener('input', () => {
        const q = search.value.trim().toLowerCase(); let shown = 0;
        $$('li', host).forEach(li => { li.hidden = !li.dataset.label.includes(q); shown += !li.hidden; });
        $('[data-perf-pop-empty]', host).hidden = shown > 0;
      });
      host.addEventListener('keydown', e => {
        const boxes = [search, ...visibleBoxes(d)].filter(Boolean), i = boxes.indexOf(document.activeElement);
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); boxes[Math.max(0, Math.min(boxes.length - 1, i + (e.key === 'ArrowDown' ? 1 : -1)))]?.focus(); }
        else if (e.key === 'Enter' && e.target === search) { e.preventDefault(); visibleBoxes(d)[0]?.click(); }
      });
      $(`[data-perf-filter="${d}"]`).addEventListener('focusout', e => { if (openDim === d && e.relatedTarget && !e.currentTarget.contains(e.relatedTarget)) closePop(); });
    });
    document.addEventListener('mousedown', e => { if (openDim && !$(`[data-perf-filter="${openDim}"]`).contains(e.target)) closePop(); });
    panel.addEventListener('keydown', e => { if (e.key === 'Escape' && openDim) { e.preventDefault(); closePop(true); } });
    chipsHost.addEventListener('click', e => {
      const button = e.target.closest('button[data-chip-dim]'); if (!button) return;
      const d = button.dataset.chipDim, key = button.dataset.chipKey;
      chosen[d] = key == null ? [] : chosen[d].filter(k => k !== key);
      changed(); trigger(d).focus();
    });
    clearButton.addEventListener('click', () => { DIMS.forEach(([d]) => { chosen[d] = []; }); changed(); trigger('strategy').focus(); });
    renderChips();
    if (!served) { DIMS.forEach(([d]) => { trigger(d).disabled = true; }); message('Filters need the served dashboard, not a saved copy of the page.'); }
    else if (!same(chosen, applied)) load();
  }

  const reportBtn = $('[data-perf-report]'), reportModal = $('[data-perf-report-modal]'), reportFrame = $('[data-perf-report-frame]');
  let currentReport = null;
  function downloadText(filename, content, mime) {
    const blob = new Blob([content], { type: mime }), url = URL.createObjectURL(blob);
    const a = document.createElement('a'); a.href = url; a.download = filename; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function buildOfflineReport() {
    const p = P(), s = p.summary, asOf = DATA.as_of || new Date().toISOString().slice(0, 10);
    const lines = [
      `# All Other Trades — Performance Report (${p.label})`,
      '', `- **As of:** ${asOf}`, `- **Net P/L:** ${money(s.net)} (${s.n} closed trades)`,
      `- **Win Rate:** ${pct(s.win)} (break-even ${pct(s.breakeven)})`,
      `- **Avg Win / Avg Loss:** ${plain(s.aw)} / ${plain(s.al)} · **PF:** ${pf(s.pf)} · **Max DD:** ${money(s.dd)}`,
      '', '## Insights', '', ...p.insights.map(i => `- **${i.subject}** ${i.text} — ${i.detail}`),
      '', '## Strategies', '', '| Strategy | Trades | Net P/L | Win % | PF |', '| --- | ---: | ---: | ---: | ---: |',
      ...p.groups.strategy.map(r => `| ${r.label} | ${r.n} | ${money(r.net)} | ${pct(r.win)} | ${pf(r.pf)} |`),
    ];
    const markdown = lines.join('\n') + '\n';
    const htmlDoc = `<!doctype html><html><head><meta charset="utf-8"><title>Performance Report (${esc(p.label)})</title><style>body{font-family:-apple-system,sans-serif;max-width:860px;margin:24px auto;padding:0 16px;color:#1f2933}table{width:100%;border-collapse:collapse}th,td{padding:6px 8px;border-top:1px solid #d6d3ca;text-align:left}th{background:#ebe7dc}</style></head><body><h1>All Other Trades — Performance Report (${esc(p.label)})</h1><p>Net ${money(s.net)} · ${s.n} trades · ${pct(s.win)} win · PF ${pf(s.pf)} · Max DD ${money(s.dd)}</p><h2>Strategies</h2><table><thead><tr><th>Strategy</th><th>Trades</th><th>Net P/L</th><th>Win %</th><th>PF</th></tr></thead><tbody>${p.groups.strategy.map(r => `<tr><td>${esc(r.label)}</td><td>${r.n}</td><td>${money(r.net)}</td><td>${pct(r.win)}</td><td>${pf(r.pf)}</td></tr>`).join('')}</tbody></table></body></html>`;
    return { title: `All Other Trades Performance Report (${p.label})`, filename_html: `other-trades-performance-report-${asOf}.html`, filename_md: `other-trades-performance-report-${asOf}.md`, html: htmlDoc, markdown };
  }
  function openReport(report) {
    currentReport = report;
    $('#perf-report-title').textContent = report.title || 'Performance Report';
    reportFrame.srcdoc = report.html;
    reportModal.hidden = false;
  }
  function closeReport() { reportModal.hidden = true; }
  reportBtn && reportBtn.addEventListener('click', async () => {
    reportBtn.disabled = true; const prevLabel = reportBtn.textContent; reportBtn.textContent = 'Building…';
    try {
      if (!served) { openReport(buildOfflineReport()); return; }
      const query = new URLSearchParams();
      query.set('period', period);
      if (yoyBase) query.set('fromYear', yoyBase);
      if (yoyCurr) query.set('toYear', yoyCurr);
      DIMS.forEach(([d]) => applied[d].forEach(k => query.append(d, k)));
      const response = await fetch('/api/performance-report?' + query, { headers:{ 'X-Dashboard-Token':token }, cache:'no-store' });
      const body = await response.json().catch(() => null);
      if (!response.ok || !body || !body.html) throw new Error((body && body.error) || `Server error (${response.status})`);
      openReport(body);
    } catch (error) {
      message(`Report failed: ${error.message || 'unknown error'}`, true);
    } finally {
      reportBtn.disabled = false; reportBtn.textContent = prevLabel;
    }
  });
  $('[data-report-download-html]')?.addEventListener('click', () => currentReport && downloadText(currentReport.filename_html, currentReport.html, 'text/html;charset=utf-8'));
  $('[data-report-download-md]')?.addEventListener('click', () => currentReport && downloadText(currentReport.filename_md, currentReport.markdown, 'text/markdown;charset=utf-8'));
  $('[data-report-print]')?.addEventListener('click', () => reportFrame?.contentWindow?.print());
  $('[data-report-close]')?.addEventListener('click', closeReport);
  reportModal?.addEventListener('click', e => { if (e.target === reportModal) closeReport(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && reportModal && !reportModal.hidden) closeReport(); });

  $('[data-yoy-curr]')?.addEventListener('change', e => {
    yoyCurr = e.target.value;
    if (yoyBase === yoyCurr) yoyBase = (DATA.year_periods || []).find(y => y.key !== yoyCurr)?.key || '';
    remember(); yoySection();
  });
  $('[data-yoy-base]')?.addEventListener('change', e => {
    yoyBase = e.target.value;
    if (yoyBase === yoyCurr) yoyCurr = (DATA.year_periods || []).find(y => y.key !== yoyBase)?.key || '';
    remember(); yoySection();
  });

  $('[data-perf-vix-toggle] input')?.addEventListener('change', e => {
    showVix = !!e.target.checked; remember(); equity($('[data-perf-chart="equity"]'), 330);
  });

  $$('[data-perf-period]').forEach(button => button.addEventListener('click', () => {
    period = button.dataset.perfPeriod; remember(); draw();
  }));
  $$('[data-perf-details]').forEach(d => d.addEventListener('toggle', remember));
  $('[data-perf-symbol-search]').addEventListener('input', () => table('symbol'));
  new MutationObserver(draw).observe(panel, { attributes:true, attributeFilter:['hidden'] });
  let resizeTimer; addEventListener('resize', () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(draw, 150); });
  draw();
})();"""


OTHER_PERFORMANCE_DTE_ORDER = ("0DTE", "1-7", "8-30", "31+", "UNKNOWN")
OTHER_PERFORMANCE_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
OTHER_PERFORMANCE_GROUP_LABELS = {
    "0DTE": "0 DTE", "1-7": "1–7 DTE", "8-30": "8–30 DTE", "31+": "31+ DTE", "UNKNOWN": "Unknown",
    "0-1d": "0–1 days", "2-7d": "2–7 days", "8-21d": "8–21 days", "22-45d": "22–45 days", "45d+": "45+ days",
    "OTHER": "Other (small samples)",
    **VIX_REGIME_LABELS,
    **VIX_CHANGE_LABELS,
}
# Groups smaller than this are too noisy to call an edge or a leak.
OTHER_PERFORMANCE_INSIGHT_MIN_TRADES = 10
OTHER_PERFORMANCE_COMPACT_MIN_TRADES = 5


def format_dollars(value: float) -> str:
    """Unsigned amount, for sizes such as an average loss or a risk figure."""
    return f"${abs(value):,.0f}"


def performance_group_label(key: str, group: str) -> str:
    if group == "vix" and key in VIX_REGIME_LABELS:
        return VIX_REGIME_LABELS[key]
    if group == "vix_change" and key in VIX_CHANGE_LABELS:
        return VIX_CHANGE_LABELS[key]
    if key in OTHER_PERFORMANCE_GROUP_LABELS:
        return OTHER_PERFORMANCE_GROUP_LABELS[key]
    return key.replace("-", " ").capitalize() if group == "strategy" else key


def trade_entry_vix(trade: JournalTrade, vix_history: dict[date, VixBar] | None) -> float | None:
    if not vix_history:
        return None
    return vix_close_on_or_near(vix_history, journal_date(trade.opened_at))


def trade_close_vix(trade: JournalTrade, vix_history: dict[date, VixBar] | None) -> float | None:
    if not vix_history:
        return None
    return vix_close_on_or_near(vix_history, close_date(trade))


def breakeven_win_rate(block: PerformanceBlock) -> float | None:
    if not block.average_winner or not block.average_loser:
        return None
    loss = abs(block.average_loser)
    return loss / (block.average_winner + loss)


def performance_block_payload(block: PerformanceBlock) -> dict[str, object]:
    profit_factor = block.profit_factor
    return {
        "n": block.known_closed,
        "closed": block.total_closed,
        "wins": block.wins,
        "losses": block.losses,
        "net": block.net_pnl,
        "win": block.win_rate,
        "avg": block.average_pnl,
        "aw": block.average_winner,
        "al": block.average_loser,
        "pf": None if profit_factor is None else "inf" if math.isinf(profit_factor) else round(profit_factor, 2),
        "roc": block.return_on_capital,
        "roc_covered": block.capital_covered,
        "dd": block.max_drawdown,
        "streak": block.losing_streak,
        "hold": None if block.average_hold_days is None else round(block.average_hold_days, 1),
        "breakeven": breakeven_win_rate(block),
    }


def performance_loss_severity_payload(trades: list[JournalTrade]) -> dict[str, object]:
    known_losses = [
        trade for trade in realized_trades(trades)
        if trade.realised_pnl is not None and trade.realised_pnl < 0
    ]
    bucket_counts = {label: 0 for label in LOSS_RISK_BUCKETS}
    bucket_nets = {label: 0.0 for label in LOSS_RISK_BUCKETS}
    ratios: list[float] = []
    severe_n = 0
    severe_net = 0.0
    max_n = 0
    max_net = 0.0
    for trade in known_losses:
        ratio = loss_risk_ratio(trade)
        bucket = loss_risk_bucket(trade)
        if ratio is None or bucket is None:
            continue
        pnl = float(trade.realised_pnl)
        ratios.append(ratio)
        bucket_counts[bucket] += 1
        bucket_nets[bucket] += pnl
        if ratio >= 0.70:
            severe_n += 1
            severe_net += pnl
        if ratio >= 0.90:
            max_n += 1
            max_net += pnl
    return {
        "covered": len(ratios),
        "total_losses": len(known_losses),
        "avg_pct": round(mean(ratios), 4) if ratios else None,
        "median_pct": round(median(ratios), 4) if ratios else None,
        "severe_n": severe_n,
        "severe_net": round(severe_net, 2),
        "max_n": max_n,
        "max_net": round(max_net, 2),
        "buckets": [
            {"key": label, "label": label, "n": bucket_counts[label], "net": round(bucket_nets[label], 2)}
            for label in LOSS_RISK_BUCKETS
        ],
    }


def performance_plan_adherence_payload(
    trades: list[JournalTrade], vix_history: dict[date, VixBar] | None = None,
) -> dict[str, object]:
    known = [trade for trade in realized_trades(trades) if trade.realised_pnl is not None]
    dte30 = [trade for trade in known if trade.dte_at_entry is not None and trade.dte_at_entry >= 30]
    closed_ge_21 = [
        trade for trade in dte30
        if (rem := dte_remaining_at_close(trade)) is not None and rem >= 21
    ]
    held_lt_21 = [
        trade for trade in dte30
        if (rem := dte_remaining_at_close(trade)) is not None and rem < 21
    ]
    short_dated = [trade for trade in known if dte_bucket(trade.dte_at_entry) in {"0DTE", "1-7"}]
    swing = [trade for trade in known if dte_bucket(trade.dte_at_entry) in {"8-30", "31+"}]
    rolled = [trade for trade in known if is_rolled_defined_risk(trade)]
    vix_lt_20 = [
        trade for trade in known
        if (ev := trade_entry_vix(trade, vix_history)) is not None and ev < 20.0
    ]
    vix_ge_20 = [
        trade for trade in known
        if (ev := trade_entry_vix(trade, vix_history)) is not None and ev >= 20.0
    ]
    return {
        "dte_21_closed_ge_21": performance_block_payload(performance_block(closed_ge_21)),
        "dte_21_held_lt_21": performance_block_payload(performance_block(held_lt_21)),
        "short_dated": performance_block_payload(performance_block(short_dated)),
        "swing": performance_block_payload(performance_block(swing)),
        "rolled_defined_risk": performance_block_payload(performance_block(rolled)),
        "vix_lt_20": performance_block_payload(performance_block(vix_lt_20)),
        "vix_ge_20": performance_block_payload(performance_block(vix_ge_20)),
    }


def performance_yoy_bridge(base: dict[str, object], curr: dict[str, object]) -> dict[str, object] | None:
    """Exact algebraic decomposition of net P/L change from base period to curr period."""
    n1, n2 = int(base["n"]), int(curr["n"])
    if n1 <= 0 or n2 <= 0:
        return None
    net1, net2 = float(base["net"]), float(curr["net"])
    avg1 = float(base["avg"] or 0.0)
    w1, w2 = int(base["wins"]) / n1, int(curr["wins"]) / n2
    l1, l2 = int(base["losses"]) / n1, int(curr["losses"]) / n2
    aw1, aw2 = float(base["aw"] or 0.0), float(curr["aw"] or 0.0)
    al1, al2 = float(base["al"] or 0.0), float(curr["al"] or 0.0)
    volume = round((n2 - n1) * avg1, 2)
    win_rate = round(n2 * ((w2 - w1) * aw1 + (l2 - l1) * al1), 2)
    avg_win = round(n2 * w2 * (aw2 - aw1), 2)
    avg_loss = round(n2 * l2 * (al2 - al1), 2)
    return {
        "base_net": round(net1, 2),
        "curr_net": round(net2, 2),
        "delta": round(net2 - net1, 2),
        "volume": volume,
        "win_rate": win_rate,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
    }


def performance_group_payload(
    trades: list[JournalTrade], group: str, key: Callable[[JournalTrade], str | None], order: tuple[str, ...] | None = None,
) -> list[dict[str, object]]:
    blocks = {label: block for label, block in group_performance_by(trades, key).items() if block.known_closed}
    labels = [label for label in order if label in blocks] if order else sorted(blocks, key=lambda label: -blocks[label].net_pnl)
    return [{"key": label, "label": performance_group_label(label, group), **performance_block_payload(blocks[label])} for label in labels]


def compact_strategy_payload(trades: list[JournalTrade]) -> list[dict[str, object]]:
    """Strategy chart rows, with rarely traded strategies pooled so the chart stays short."""
    blocks = group_performance_by(trades, lambda trade: trade.strategy_type or "UNKNOWN")
    small = {label for label, block in blocks.items() if 0 < block.known_closed < OTHER_PERFORMANCE_COMPACT_MIN_TRADES}
    pooled = lambda trade: "OTHER" if (trade.strategy_type or "UNKNOWN") in small else (trade.strategy_type or "UNKNOWN")
    return performance_group_payload(trades, "strategy", pooled if len(small) > 1 else lambda trade: trade.strategy_type or "UNKNOWN")


def performance_insights(groups: dict[str, list[dict[str, object]]], summary: PerformanceBlock) -> list[dict[str, str]]:
    """Plain-English call-outs: the biggest leaks and edges among groups with enough trades."""
    group_names = {"strategy": "", "dte": "", "hold": "holding period", "weekday": "entry day", "vix": "entry regime"}
    candidates = [
        (name, row) for name in group_names for row in groups.get(name, [])
        if row["n"] >= OTHER_PERFORMANCE_INSIGHT_MIN_TRADES
    ]
    leaks = sorted(
        (item for item in candidates if item[1]["pf"] not in (None, "inf") and item[1]["pf"] < 1.05),
        key=lambda item: item[1]["net"],
    )[:3]
    edges = sorted(
        (item for item in candidates if item[1]["pf"] == "inf" or (item[1]["pf"] is not None and item[1]["pf"] >= 2)),
        key=lambda item: -item[1]["net"],
    )[:2]
    insights: list[dict[str, str]] = []
    for name, row in leaks:
        verb = "is losing" if row["net"] < 0 else "is only breaking even at"
        insights.append({
            "kind": "leak",
            "subject": f"{row['label']}" + (f" ({group_names[name]})" if group_names[name] else ""),
            "text": f"{verb} {format_money(row['net'])} over {row['n']} trades",
            "detail": f"{format_percent(row['win'])} win rate, but avg loss {format_dollars(row['al'] or 0)} vs avg win "
            f"{format_dollars(row['aw'] or 0)} · profit factor {row['pf']}",
        })
    for name, row in edges:
        insights.append({
            "kind": "edge",
            "subject": f"{row['label']}" + (f" ({group_names[name]})" if group_names[name] else ""),
            "text": f"made {format_money(row['net'])} over {row['n']} trades",
            "detail": f"{format_percent(row['win'])} win · profit factor {format_profit_factor(math.inf if row['pf'] == 'inf' else row['pf'])}"
            f" · {format_percent(row['roc'])} on risk",
        })
    breakeven = breakeven_win_rate(summary)
    if breakeven is not None and summary.win_rate is not None:
        margin = summary.win_rate - breakeven
        verdict = (
            "so the high win rate is what carries the profit." if margin >= 0.05
            else "so there's very little room: a few more losses and this turns negative." if margin >= 0
            else "so the losses outweigh the wins: cut loss size or win more often."
        )
        insights.append({
            "kind": "info",
            "subject": f"{format_percent(summary.win_rate)} win rate",
            "text": f"vs {format_percent(breakeven)} needed to break even",
            "detail": f"Your average loss ({format_dollars(summary.average_loser)}) is "
            f"{abs(summary.average_loser) / summary.average_winner:.1f}× your average win ({format_dollars(summary.average_winner)}), "
            + verdict,
        })
    if not insights:
        insights.append({"kind": "info", "subject": "Not enough trades yet", "text": "", "detail": f"Call-outs need groups with {OTHER_PERFORMANCE_INSIGHT_MIN_TRADES}+ closed trades."})
    return insights


def performance_months_payload(trades: list[JournalTrade], start: date | None, end: date | None) -> list[dict[str, object]]:
    blocks = group_performance_by(trades, lambda trade: close_date(trade).strftime("%Y-%m") if close_date(trade) else None)
    if not blocks and start is None:
        return []
    first = start or date.fromisoformat(min(blocks) + "-01")
    last = end or date.fromisoformat(max(blocks) + "-01")
    months: list[dict[str, object]] = []
    cursor = first.replace(day=1)
    while cursor <= last:
        block = blocks.get(f"{cursor:%Y-%m}")
        months.append({"month": f"{cursor:%Y-%m}", "n": block.known_closed if block else 0, "net": block.net_pnl if block else 0.0,
                       "win": block.win_rate if block else None, "pf": performance_block_payload(block)["pf"] if block else None})
        cursor = shift_dashboard_month(cursor, 1)
    return months


def performance_period_payload(
    trades: list[JournalTrade],
    label: str,
    month_start: date | None,
    month_end: date | None,
    vix_history: dict[date, VixBar] | None = None,
) -> dict[str, object]:
    summary = performance_block(trades)
    known = [trade for trade in realized_trades(trades) if trade.realised_pnl is not None]
    cumulative = 0.0
    equity: list[list[object]] = []
    dated = sorted((trade for trade in known if close_date(trade)), key=close_order_key)
    for trade in dated:
        cumulative += float(trade.realised_pnl)
        entry_v = trade_entry_vix(trade, vix_history)
        close_v = trade_close_vix(trade, vix_history)
        point: list[object] = [
            close_date(trade).isoformat(), round(cumulative, 2), trade.symbol.upper(),
            performance_group_label(trade.strategy_type, "strategy"), round(float(trade.realised_pnl), 2),
        ]
        if vix_history:
            point.extend([
                round(entry_v, 2) if entry_v is not None else None,
                round(close_v, 2) if close_v is not None else None,
            ])
        equity.append(point)
    groups = {
        "strategy": performance_group_payload(trades, "strategy", lambda trade: trade.strategy_type or "UNKNOWN"),
        "symbol": performance_group_payload(trades, "symbol", lambda trade: trade.symbol.upper() or "UNKNOWN"),
        "dte": performance_group_payload(trades, "dte", lambda trade: dte_bucket(trade.dte_at_entry), OTHER_PERFORMANCE_DTE_ORDER),
        "hold": performance_group_payload(trades, "hold", holding_bucket, HOLDING_BUCKETS),
        "weekday": performance_group_payload(trades, "weekday", entry_weekday, OTHER_PERFORMANCE_WEEKDAYS),
        "vix": (
            performance_group_payload(
                trades, "vix", lambda trade: vix_regime(trade_entry_vix(trade, vix_history)), VIX_REGIME_ORDER,
            )
            if vix_history else []
        ),
        "vix_change": (
            performance_group_payload(
                trades,
                "vix_change",
                lambda trade: vix_change_bucket(trade_entry_vix(trade, vix_history), trade_close_vix(trade, vix_history)),
                VIX_CHANGE_ORDER,
            )
            if vix_history else []
        ),
    }
    vix_series = (
        vix_series_for_range(vix_history, close_date(dated[0]), close_date(dated[-1]))
        if vix_history and dated else []
    )
    return {
        "label": label,
        "summary": performance_block_payload(summary),
        "undated": sum(1 for trade in known if close_date(trade) is None),
        "adj_unknown": sum(1 for trade in known if has_unknown_adjustment_pnl(trade)),
        "equity": equity,
        "vix_series": vix_series,
        "months": performance_months_payload(trades, month_start, month_end),
        "pnls": [round(float(trade.realised_pnl), 2) for trade in known],
        "groups": groups,
        "strategy_compact": compact_strategy_payload(trades),
        "insights": performance_insights(groups, summary),
        "loss_severity": performance_loss_severity_payload(trades),
        "plan_adherence": performance_plan_adherence_payload(trades, vix_history),
    }


PERFORMANCE_FILTER_KEYS: dict[str, Callable[[JournalTrade], str]] = {
    "strategy": lambda trade: trade.strategy_type or "UNKNOWN",
    "symbol": lambda trade: trade.symbol.upper(),
    "dte": lambda trade: dte_bucket(trade.dte_at_entry),
}
PERFORMANCE_ALL_FILTER_GROUPS = ("strategy", "symbol", "dte", "vix")


def normalize_performance_filters(filters: dict[str, list[str]] | None) -> dict[str, list[str]]:
    """Clean requested filter keys; raises ValueError for a DTE or VIX bucket that does not exist."""
    normalized: dict[str, list[str]] = {}
    for group in PERFORMANCE_ALL_FILTER_GROUPS:
        values = [value.strip() for value in (filters or {}).get(group, []) if value and value.strip()]
        if group == "symbol":
            values = [value.upper() for value in values]
        unknown_dte = [value for value in values if group == "dte" and value not in OTHER_PERFORMANCE_DTE_ORDER]
        if unknown_dte:
            raise ValueError(f"Unknown DTE filter {unknown_dte[0]!r}; use one of {', '.join(OTHER_PERFORMANCE_DTE_ORDER)}.")
        unknown_vix = [value for value in values if group == "vix" and value not in VIX_REGIME_ORDER]
        if unknown_vix:
            raise ValueError(f"Unknown VIX filter {unknown_vix[0]!r}; use one of {', '.join(VIX_REGIME_ORDER)}.")
        normalized[group] = list(dict.fromkeys(values))
    return normalized


def filter_performance_rows(
    rows: list[JournalTrade],
    strategies: set[str],
    symbols: set[str],
    dtes: set[str],
    vixes: set[str] | None = None,
    vix_history: dict[date, VixBar] | None = None,
) -> list[JournalTrade]:
    """OR within a dimension, AND across them; an empty set leaves that dimension unfiltered."""
    wanted = {"strategy": strategies, "symbol": symbols, "dte": dtes}
    vix_wanted = vixes or set()
    return [
        trade for trade in rows
        if all(not values or PERFORMANCE_FILTER_KEYS[group](trade) in values for group, values in wanted.items())
        and (not vix_wanted or vix_regime(trade_entry_vix(trade, vix_history)) in vix_wanted)
    ]


def performance_filter_options(
    rows: list[JournalTrade], vix_history: dict[date, VixBar] | None = None,
) -> dict[str, list[dict[str, object]]]:
    """Every filter value present in the rows, with its all-time count of closed trades with known P/L."""
    options: dict[str, list[dict[str, object]]] = {}
    for group, key in PERFORMANCE_FILTER_KEYS.items():
        counts = {label: block.known_closed for label, block in group_performance_by(rows, key).items()}
        if group == "dte":
            ordered = [label for label in OTHER_PERFORMANCE_DTE_ORDER if label in counts]
        else:
            ordered = sorted(counts, key=lambda label: (-counts[label], label))
        options[group] = [{"key": label, "label": performance_group_label(label, group), "n": counts[label]} for label in ordered]
    if vix_history:
        vix_counts = {
            label: block.known_closed
            for label, block in group_performance_by(
                rows, lambda trade: vix_regime(trade_entry_vix(trade, vix_history)),
            ).items()
        }
        options["vix"] = [
            {"key": label, "label": performance_group_label(label, "vix"), "n": vix_counts[label]}
            for label in VIX_REGIME_ORDER
            if label in vix_counts
        ]
    else:
        options["vix"] = []
    return options


def other_trades_performance_payload(
    rows: list[JournalTrade],
    today: date,
    filters: dict[str, list[str]] | None = None,
    vix_history: dict[date, VixBar] | None = None,
) -> dict[str, object]:
    if vix_history is None:
        vix_history = load_vix_history(DEFAULT_VIX_HISTORY_PATH)
    active = normalize_performance_filters(filters)
    filter_options = performance_filter_options(rows, vix_history)
    # Keep year buttons stable across filter selections by discovering years from unfiltered rows.
    closed_years = sorted(
        {
            day.year
            for trade in realized_trades(rows)
            if trade.realised_pnl is not None and (day := close_date(trade)) is not None
        },
        reverse=True,
    )
    rows = filter_performance_rows(
        rows, set(active["strategy"]), set(active["symbol"]), set(active["dte"]), set(active["vix"]), vix_history,
    )
    closed_on = lambda trade: close_date(trade)
    year_rows = [trade for trade in rows if (day := closed_on(trade)) and day.year == today.year]
    recent_start = today - timedelta(days=90)
    recent_rows = [trade for trade in rows if (day := closed_on(trade)) and recent_start <= day <= today]
    open_rows = [trade for trade in rows if trade.status in {"OPEN", "ADJUSTED", "REVIEW"} and not is_marker_excluded(trade)]
    periods: dict[str, dict[str, object]] = {
        "all": performance_period_payload(rows, "All time", None, None, vix_history),
        "ytd": performance_period_payload(year_rows, f"{today.year} YTD", date(today.year, 1, 1), today.replace(day=1), vix_history),
    }
    year_periods: list[dict[str, object]] = []
    if today.year in closed_years or not closed_years:
        year_periods.append({"year": today.year, "key": "ytd", "label": f"{today.year} YTD"})
    for yr in closed_years:
        if yr == today.year:
            continue
        key = f"y{yr}"
        yr_rows = [trade for trade in rows if (day := closed_on(trade)) and day.year == yr]
        periods[key] = performance_period_payload(yr_rows, str(yr), date(yr, 1, 1), date(yr, 12, 1), vix_history)
        year_periods.append({"year": yr, "key": key, "label": str(yr)})
    periods["last90"] = performance_period_payload(recent_rows, "Last 90 days", recent_start.replace(day=1), today.replace(day=1), vix_history)
    return {
        "as_of": today.isoformat(),
        "vix_available": bool(vix_history),
        "periods": periods,
        "year_periods": year_periods,
        "open": [
            {
                "symbol": trade.symbol.upper(),
                "strategy": performance_group_label(trade.strategy_type, "strategy"),
                "expiration": trade.expiration,
                "risk": trade.max_risk,
                "risk_text": format_dollars(trade.max_risk) if trade.max_risk is not None
                else "Undefined" if other_trade_has_undefined_risk(trade) else "Unknown",
            }
            for trade in sorted(open_rows, key=lambda trade: trade.expiration)
        ],
        "filters": active,
        "filter_options": filter_options,
    }


def _report_pf_text(value: object) -> str:
    if value is None:
        return "—"
    if value == "inf":
        return "∞"
    return f"{float(value):.2f}"


def _report_pct_text(value: object) -> str:
    return "—" if value is None else f"{float(value) * 100:.1f}%"


def _report_money_text(value: object) -> str:
    return "—" if value is None else format_money(float(value))


def _report_plain_dollars(value: object) -> str:
    return "—" if value is None else format_dollars(float(value))


def _resolve_report_yoy_pair(
    payload: dict[str, object], from_year: str | None, to_year: str | None,
) -> tuple[dict[str, object], dict[str, object]] | None:
    year_periods = payload.get("year_periods") or []
    if len(year_periods) < 2:
        return None
    by_year = {str(item["year"]): item for item in year_periods}
    by_key = {str(item["key"]): item for item in year_periods}
    curr = by_year.get(str(to_year or "")) or by_key.get(str(to_year or "")) or year_periods[0]
    base = by_year.get(str(from_year or "")) or by_key.get(str(from_year or "")) or next(
        (item for item in year_periods if item["key"] != curr["key"]), year_periods[1],
    )
    if base["key"] == curr["key"]:
        base = next((item for item in year_periods if item["key"] != curr["key"]), None)
        if base is None:
            return None
    return base, curr


def build_other_trades_performance_report(
    payload: dict[str, object],
    snapshot: AccountBalanceSnapshot | None = None,
    period_key: str = "all",
    from_year: str | None = None,
    to_year: str | None = None,
    generated_at: str | None = None,
) -> dict[str, str]:
    """Build standalone HTML and Markdown performance reports from a performance payload."""
    periods = payload["periods"]
    selected_key = period_key if period_key in periods else "all"
    period = periods[selected_key]
    summary = period["summary"]
    as_of = str(payload.get("as_of") or date.today().isoformat())
    stamp = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    filters = payload.get("filters") or {}
    filter_parts = [
        f"{dim.title()}: {', '.join(values)}"
        for dim in ("strategy", "symbol", "dte", "vix")
        if (values := filters.get(dim))
    ]
    filter_text = " · ".join(filter_parts) if filter_parts else "None (all trades)"

    pair = _resolve_report_yoy_pair(payload, from_year, to_year)
    yoy_bridge = None
    yoy_base = yoy_curr = None
    yoy_base_meta = yoy_curr_meta = None
    if pair is not None:
        yoy_base_meta, yoy_curr_meta = pair
        yoy_base = periods[yoy_base_meta["key"]]
        yoy_curr = periods[yoy_curr_meta["key"]]
        yoy_bridge = performance_yoy_bridge(yoy_base["summary"], yoy_curr["summary"])

    # --- Markdown report ---
    md: list[str] = [
        f"# All Other Trades — Performance Report ({period['label']})",
        "",
        f"- **Generated:** {stamp}",
        f"- **Period:** {period['label']}",
        f"- **Active filters:** {filter_text}",
    ]
    if snapshot is not None:
        md.append(f"- **Latest verified NLV:** ${snapshot.net_liquidating_value:,.2f} (captured {snapshot.captured_at})")
    md.extend([
        "",
        f"## 1. Summary — {period['label']}",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
        f"| Net P/L | {_report_money_text(summary['net'])} |",
        f"| Closed Trades (known P/L) | {summary['n']} / {summary['closed']} |",
        f"| Win Rate | {_report_pct_text(summary['win'])} |",
        f"| Break-Even Win Rate | {_report_pct_text(summary['breakeven'])} |",
        f"| Avg Win / Avg Loss | {_report_plain_dollars(summary['aw'])} / {_report_plain_dollars(summary['al'])} |",
        f"| Expectancy / Trade | {_report_money_text(summary['avg'])} |",
        f"| Profit Factor | {_report_pf_text(summary['pf'])} |",
        f"| Return on Risk | {_report_pct_text(summary['roc'])} |",
        f"| Max Drawdown | {_report_money_text(summary['dd'])} |",
        f"| Max Losing Streak | {summary['streak']} |",
        f"| Avg Hold Days | {summary['hold'] if summary['hold'] is not None else '—'} |",
    ])

    if yoy_base is not None and yoy_curr is not None and yoy_base_meta and yoy_curr_meta:
        bs, cs = yoy_base["summary"], yoy_curr["summary"]
        bl, cl = yoy_base["loss_severity"], yoy_curr["loss_severity"]
        bp, cp = yoy_base["plan_adherence"], yoy_curr["plan_adherence"]
        b_margin = (bs["win"] - bs["breakeven"]) if bs["win"] is not None and bs["breakeven"] is not None else None
        c_margin = (cs["win"] - cs["breakeven"]) if cs["win"] is not None and cs["breakeven"] is not None else None
        md.extend([
            "",
            f"## 2. Year-over-Year Comparison ({yoy_curr_meta['label']} vs {yoy_base_meta['label']})",
            "",
            f"| Metric | {yoy_base_meta['label']} | {yoy_curr_meta['label']} |",
            "| --- | ---: | ---: |",
            f"| Net P/L | {_report_money_text(bs['net'])} | {_report_money_text(cs['net'])} |",
            f"| Closed Trades | {bs['n']} | {cs['n']} |",
            f"| Win Rate | {_report_pct_text(bs['win'])} | {_report_pct_text(cs['win'])} |",
            f"| Break-Even Margin | {f'{b_margin * 100:+.1f}pp' if b_margin is not None else '—'} | {f'{c_margin * 100:+.1f}pp' if c_margin is not None else '—'} |",
            f"| Avg Win / Avg Loss | {_report_plain_dollars(bs['aw'])} / {_report_plain_dollars(bs['al'])} | {_report_plain_dollars(cs['aw'])} / {_report_plain_dollars(cs['al'])} |",
            f"| Profit Factor | {_report_pf_text(bs['pf'])} | {_report_pf_text(cs['pf'])} |",
            f"| Max Drawdown | {_report_money_text(bs['dd'])} | {_report_money_text(cs['dd'])} |",
            f"| Losses ≥70% Max Risk | {bl['severe_n']} ({_report_money_text(bl['severe_net'])}) | {cl['severe_n']} ({_report_money_text(cl['severe_net'])}) |",
            f"| Losses ≥90% Max Risk | {bl['max_n']} ({_report_money_text(bl['max_net'])}) | {cl['max_n']} ({_report_money_text(cl['max_net'])}) |",
        ])
        if yoy_bridge is not None:
            md.extend([
                "",
                "### P&L Bridge Decomposition",
                "",
                "| Driver | Impact |",
                "| --- | ---: |",
                f"| {yoy_base_meta['label']} Net P/L | {_report_money_text(yoy_bridge['base_net'])} |",
                f"| Trade Volume ({bs['n']} → {cs['n']}) | {_report_money_text(yoy_bridge['volume'])} |",
                f"| Win Rate ({_report_pct_text(bs['win'])} → {_report_pct_text(cs['win'])}) | {_report_money_text(yoy_bridge['win_rate'])} |",
                f"| Avg Win Size ({_report_plain_dollars(bs['aw'])} → {_report_plain_dollars(cs['aw'])}) | {_report_money_text(yoy_bridge['avg_win'])} |",
                f"| Avg Loss Size ({_report_plain_dollars(bs['al'])} → {_report_plain_dollars(cs['al'])}) | {_report_money_text(yoy_bridge['avg_loss'])} |",
                f"| **{yoy_curr_meta['label']} Net P/L** | **{_report_money_text(yoy_bridge['curr_net'])}** |",
            ])
        md.extend([
            "",
            "### Trade-Plan Adherence",
            "",
            f"| Checkpoint | {yoy_base_meta['label']} | {yoy_curr_meta['label']} |",
            "| --- | ---: | ---: |",
            f"| 30+ DTE closed ≥21 DTE left | {bp['dte_21_closed_ge_21']['n']} trades · {_report_money_text(bp['dte_21_closed_ge_21']['net'])} ({_report_pct_text(bp['dte_21_closed_ge_21']['win'])}) | {cp['dte_21_closed_ge_21']['n']} trades · {_report_money_text(cp['dte_21_closed_ge_21']['net'])} ({_report_pct_text(cp['dte_21_closed_ge_21']['win'])}) |",
            f"| 30+ DTE held <21 DTE left | {bp['dte_21_held_lt_21']['n']} trades · {_report_money_text(bp['dte_21_held_lt_21']['net'])} ({_report_pct_text(bp['dte_21_held_lt_21']['win'])}) | {cp['dte_21_held_lt_21']['n']} trades · {_report_money_text(cp['dte_21_held_lt_21']['net'])} ({_report_pct_text(cp['dte_21_held_lt_21']['win'])}) |",
            f"| Short-dated (≤7 DTE) | {bp['short_dated']['n']} trades · {_report_money_text(bp['short_dated']['net'])} ({_report_pct_text(bp['short_dated']['win'])}) | {cp['short_dated']['n']} trades · {_report_money_text(cp['short_dated']['net'])} ({_report_pct_text(cp['short_dated']['win'])}) |",
            f"| Swing (8+ DTE) | {bp['swing']['n']} trades · {_report_money_text(bp['swing']['net'])} ({_report_pct_text(bp['swing']['win'])}) | {cp['swing']['n']} trades · {_report_money_text(cp['swing']['net'])} ({_report_pct_text(cp['swing']['win'])}) |",
            f"| Rolled defined-risk lifecycles | {bp['rolled_defined_risk']['n']} trades · {_report_money_text(bp['rolled_defined_risk']['net'])} ({_report_pct_text(bp['rolled_defined_risk']['win'])}) | {cp['rolled_defined_risk']['n']} trades · {_report_money_text(cp['rolled_defined_risk']['net'])} ({_report_pct_text(cp['rolled_defined_risk']['win'])}) |",
        ])
        if payload.get("vix_available"):
            md.extend([
                f"| Entry VIX < 20 (calm/normal) | {bp['vix_lt_20']['n']} trades · {_report_money_text(bp['vix_lt_20']['net'])} ({_report_pct_text(bp['vix_lt_20']['win'])}) | {cp['vix_lt_20']['n']} trades · {_report_money_text(cp['vix_lt_20']['net'])} ({_report_pct_text(cp['vix_lt_20']['win'])}) |",
                f"| Entry VIX ≥ 20 (elevated+) | {bp['vix_ge_20']['n']} trades · {_report_money_text(bp['vix_ge_20']['net'])} ({_report_pct_text(bp['vix_ge_20']['win'])}) | {cp['vix_ge_20']['n']} trades · {_report_money_text(cp['vix_ge_20']['net'])} ({_report_pct_text(cp['vix_ge_20']['win'])}) |",
            ])

    # Insights
    insights = period.get("insights") or []
    if insights:
        md.extend(["", f"## Key Call-outs ({period['label']})", ""])
        for item in insights:
            md.append(f"- **{item['subject']}** {item['text']} — {item['detail']}")

    # Strategy scorecard
    strategies = period["groups"]["strategy"]
    if strategies:
        md.extend([
            "",
            f"## Strategy Scorecard ({period['label']})",
            "",
            "| Strategy | Trades | Net P/L | Win % | Avg Win | Avg Loss | PF | ROC |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for row in strategies:
            md.append(
                f"| {row['label']} | {row['n']} | {_report_money_text(row['net'])} | {_report_pct_text(row['win'])} | "
                f"{_report_plain_dollars(row['aw'])} | {_report_plain_dollars(row['al'])} | {_report_pf_text(row['pf'])} | {_report_pct_text(row['roc'])} |"
            )

    # DTE, Hold, and Entry VIX
    for title_label, grp_key in (("By DTE at Entry", "dte"), ("By Holding Period", "hold"), ("By Entry VIX Regime", "vix"), ("By VIX Change During Hold", "vix_change")):
        grp_rows = period["groups"].get(grp_key) or []
        if grp_rows:
            md.extend([
                "",
                f"## {title_label} ({period['label']})",
                "",
                "| Bucket | Trades | Net P/L | Win % | PF |",
                "| --- | ---: | ---: | ---: | ---: |",
            ])
            for row in grp_rows:
                md.append(f"| {row['label']} | {row['n']} | {_report_money_text(row['net'])} | {_report_pct_text(row['win'])} | {_report_pf_text(row['pf'])} |")

    # Monthly table
    months_with_trades = [m for m in period["months"] if m["n"]]
    if months_with_trades:
        md.extend([
            "",
            f"## Monthly Breakdown ({period['label']})",
            "",
            "| Month | Trades | Net P/L | Win % | PF |",
            "| --- | ---: | ---: | ---: | ---: |",
        ])
        for m in months_with_trades:
            md.append(f"| {m['month']} | {m['n']} | {_report_money_text(m['net'])} | {_report_pct_text(m['win'])} | {_report_pf_text(m['pf'])} |")

    # Symbols (top 5 & bottom 5)
    symbols = period["groups"]["symbol"]
    if symbols:
        best_syms = [r for r in symbols if r["net"] > 0][:5]
        worst_syms = [r for r in reversed(symbols) if r["net"] < 0][:5]
        md.extend(["", f"## Top & Bottom Symbols ({period['label']})", ""])
        if best_syms:
            md.append("**Best:** " + ", ".join(f"{r['label']} ({_report_money_text(r['net'])}, {r['n']} trades)" for r in best_syms))
        if worst_syms:
            md.append("**Worst:** " + ", ".join(f"{r['label']} ({_report_money_text(r['net'])}, {r['n']} trades)" for r in worst_syms))

    # Open exposure
    open_rows = payload.get("open") or []
    if open_rows:
        known_risk = sum(float(r["risk"]) for r in open_rows if r["risk"] is not None)
        md.extend([
            "",
            "## Open Exposure Now",
            "",
            f"- **Open lifecycles:** {len(open_rows)} · **Total known max risk:** {format_dollars(known_risk)}",
        ])
        for row in open_rows:
            md.append(f"  - {row['symbol']} {row['strategy']} (exp {row['expiration']}): {row['risk_text']}")

    markdown = "\n".join(md) + "\n"

    # --- Standalone printable HTML report ---
    def _cls(val: object) -> str:
        if val is None:
            return ""
        v = float(val)
        return "profit" if v > 0 else "loss" if v < 0 else ""

    yoy_html = ""
    if yoy_base is not None and yoy_curr is not None and yoy_base_meta and yoy_curr_meta:
        bs, cs = yoy_base["summary"], yoy_curr["summary"]
        bl, cl = yoy_base["loss_severity"], yoy_curr["loss_severity"]
        bp, cp = yoy_base["plan_adherence"], yoy_curr["plan_adherence"]
        bridge_rows = ""
        if yoy_bridge is not None:
            for lbl, val in (
                (f"{yoy_base_meta['label']} Net P/L", yoy_bridge["base_net"]),
                (f"Volume ({bs['n']} → {cs['n']} trades)", yoy_bridge["volume"]),
                (f"Win Rate ({_report_pct_text(bs['win'])} → {_report_pct_text(cs['win'])})", yoy_bridge["win_rate"]),
                (f"Avg Win ({_report_plain_dollars(bs['aw'])} → {_report_plain_dollars(cs['aw'])})", yoy_bridge["avg_win"]),
                (f"Avg Loss ({_report_plain_dollars(bs['al'])} → {_report_plain_dollars(cs['al'])})", yoy_bridge["avg_loss"]),
                (f"{yoy_curr_meta['label']} Net P/L", yoy_bridge["curr_net"]),
            ):
                bridge_rows += f'<tr><td>{html.escape(lbl)}</td><td class="num {_cls(val)}"><strong>{html.escape(_report_money_text(val))}</strong></td></tr>'
        yoy_html = f'''
        <section class="card">
          <h2>Year-over-Year Comparison ({html.escape(str(yoy_curr_meta["label"]))} vs {html.escape(str(yoy_base_meta["label"]))})</h2>
          <div class="two-col">
            <div>
              <h3>Headline Metrics</h3>
              <table>
                <thead><tr><th>Metric</th><th class="num">{html.escape(str(yoy_base_meta["label"]))}</th><th class="num">{html.escape(str(yoy_curr_meta["label"]))}</th></tr></thead>
                <tbody>
                  <tr><td>Net P/L</td><td class="num {_cls(bs['net'])}"><strong>{html.escape(_report_money_text(bs['net']))}</strong></td><td class="num {_cls(cs['net'])}"><strong>{html.escape(_report_money_text(cs['net']))}</strong></td></tr>
                  <tr><td>Closed Trades</td><td class="num">{bs['n']}</td><td class="num">{cs['n']}</td></tr>
                  <tr><td>Win Rate (Break-Even)</td><td class="num">{html.escape(_report_pct_text(bs['win']))} ({html.escape(_report_pct_text(bs['breakeven']))})</td><td class="num">{html.escape(_report_pct_text(cs['win']))} ({html.escape(_report_pct_text(cs['breakeven']))})</td></tr>
                  <tr><td>Avg Win / Avg Loss</td><td class="num">{html.escape(_report_plain_dollars(bs['aw']))} / {html.escape(_report_plain_dollars(bs['al']))}</td><td class="num">{html.escape(_report_plain_dollars(cs['aw']))} / {html.escape(_report_plain_dollars(cs['al']))}</td></tr>
                  <tr><td>Profit Factor</td><td class="num">{html.escape(_report_pf_text(bs['pf']))}</td><td class="num">{html.escape(_report_pf_text(cs['pf']))}</td></tr>
                  <tr><td>Max Drawdown</td><td class="num loss">{html.escape(_report_money_text(bs['dd']))}</td><td class="num loss">{html.escape(_report_money_text(cs['dd']))}</td></tr>
                  <tr><td>Losses ≥70% Max Risk</td><td class="num">{bl['severe_n']} ({html.escape(_report_money_text(bl['severe_net']))})</td><td class="num loss">{cl['severe_n']} ({html.escape(_report_money_text(cl['severe_net']))})</td></tr>
                  <tr><td>Losses ≥90% Max Risk</td><td class="num">{bl['max_n']} ({html.escape(_report_money_text(bl['max_net']))})</td><td class="num loss">{cl['max_n']} ({html.escape(_report_money_text(cl['max_net']))})</td></tr>
                </tbody>
              </table>
            </div>
            <div>
              <h3>P&amp;L Bridge Decomposition</h3>
              {f'<table><thead><tr><th>Driver</th><th class="num">Impact</th></tr></thead><tbody>{bridge_rows}</tbody></table>' if bridge_rows else '<p class="muted">Need closed trades in both years to decompose the P&amp;L swing.</p>'}
            </div>
          </div>
          <h3>Trade-Plan Adherence</h3>
          <table>
            <thead><tr><th>Checkpoint</th><th class="num">{html.escape(str(yoy_base_meta["label"]))}</th><th class="num">{html.escape(str(yoy_curr_meta["label"]))}</th></tr></thead>
            <tbody>
              <tr><td>30+ DTE closed ≥21 DTE left</td><td class="num {_cls(bp['dte_21_closed_ge_21']['net'])}">{bp['dte_21_closed_ge_21']['n']} trades · {html.escape(_report_money_text(bp['dte_21_closed_ge_21']['net']))} ({html.escape(_report_pct_text(bp['dte_21_closed_ge_21']['win']))})</td><td class="num {_cls(cp['dte_21_closed_ge_21']['net'])}">{cp['dte_21_closed_ge_21']['n']} trades · {html.escape(_report_money_text(cp['dte_21_closed_ge_21']['net']))} ({html.escape(_report_pct_text(cp['dte_21_closed_ge_21']['win']))})</td></tr>
              <tr><td>30+ DTE held &lt;21 DTE left</td><td class="num {_cls(bp['dte_21_held_lt_21']['net'])}">{bp['dte_21_held_lt_21']['n']} trades · {html.escape(_report_money_text(bp['dte_21_held_lt_21']['net']))} ({html.escape(_report_pct_text(bp['dte_21_held_lt_21']['win']))})</td><td class="num {_cls(cp['dte_21_held_lt_21']['net'])}">{cp['dte_21_held_lt_21']['n']} trades · {html.escape(_report_money_text(cp['dte_21_held_lt_21']['net']))} ({html.escape(_report_pct_text(cp['dte_21_held_lt_21']['win']))})</td></tr>
              <tr><td>Short-dated (≤7 DTE)</td><td class="num {_cls(bp['short_dated']['net'])}">{bp['short_dated']['n']} trades · {html.escape(_report_money_text(bp['short_dated']['net']))} ({html.escape(_report_pct_text(bp['short_dated']['win']))})</td><td class="num {_cls(cp['short_dated']['net'])}">{cp['short_dated']['n']} trades · {html.escape(_report_money_text(cp['short_dated']['net']))} ({html.escape(_report_pct_text(cp['short_dated']['win']))})</td></tr>
              <tr><td>Swing (8+ DTE)</td><td class="num {_cls(bp['swing']['net'])}">{bp['swing']['n']} trades · {html.escape(_report_money_text(bp['swing']['net']))} ({html.escape(_report_pct_text(bp['swing']['win']))})</td><td class="num {_cls(cp['swing']['net'])}">{cp['swing']['n']} trades · {html.escape(_report_money_text(cp['swing']['net']))} ({html.escape(_report_pct_text(cp['swing']['win']))})</td></tr>
              <tr><td>Rolled defined-risk lifecycles</td><td class="num {_cls(bp['rolled_defined_risk']['net'])}">{bp['rolled_defined_risk']['n']} trades · {html.escape(_report_money_text(bp['rolled_defined_risk']['net']))} ({html.escape(_report_pct_text(bp['rolled_defined_risk']['win']))})</td><td class="num {_cls(cp['rolled_defined_risk']['net'])}">{cp['rolled_defined_risk']['n']} trades · {html.escape(_report_money_text(cp['rolled_defined_risk']['net']))} ({html.escape(_report_pct_text(cp['rolled_defined_risk']['win']))})</td></tr>
              {f'''<tr><td>Entry VIX &lt; 20 (calm/normal)</td><td class="num {_cls(bp['vix_lt_20']['net'])}">{bp['vix_lt_20']['n']} trades · {html.escape(_report_money_text(bp['vix_lt_20']['net']))} ({html.escape(_report_pct_text(bp['vix_lt_20']['win']))})</td><td class="num {_cls(cp['vix_lt_20']['net'])}">{cp['vix_lt_20']['n']} trades · {html.escape(_report_money_text(cp['vix_lt_20']['net']))} ({html.escape(_report_pct_text(cp['vix_lt_20']['win']))})</td></tr>
              <tr><td>Entry VIX ≥ 20 (elevated+)</td><td class="num {_cls(bp['vix_ge_20']['net'])}">{bp['vix_ge_20']['n']} trades · {html.escape(_report_money_text(bp['vix_ge_20']['net']))} ({html.escape(_report_pct_text(bp['vix_ge_20']['win']))})</td><td class="num {_cls(cp['vix_ge_20']['net'])}">{cp['vix_ge_20']['n']} trades · {html.escape(_report_money_text(cp['vix_ge_20']['net']))} ({html.escape(_report_pct_text(cp['vix_ge_20']['win']))})</td></tr>''' if payload.get("vix_available") else ""}
            </tbody>
          </table>
        </section>'''

    strat_rows_html = "".join(
        f"<tr><td>{html.escape(str(r['label']))}</td><td class='num'>{r['n']}</td><td class='num {_cls(r['net'])}'><strong>{html.escape(_report_money_text(r['net']))}</strong></td>"
        f"<td class='num'>{html.escape(_report_pct_text(r['win']))}</td><td class='num'>{html.escape(_report_plain_dollars(r['aw']))}</td>"
        f"<td class='num'>{html.escape(_report_plain_dollars(r['al']))}</td><td class='num'>{html.escape(_report_pf_text(r['pf']))}</td>"
        f"<td class='num {_cls(r['roc'])}'>{html.escape(_report_pct_text(r['roc']))}</td></tr>"
        for r in strategies
    )
    vix_rows_html = "".join(
        f"<tr><td>{html.escape(str(r['label']))}</td><td class='num'>{r['n']}</td><td class='num {_cls(r['net'])}'><strong>{html.escape(_report_money_text(r['net']))}</strong></td>"
        f"<td class='num'>{html.escape(_report_pct_text(r['win']))}</td><td class='num'>{html.escape(_report_pf_text(r['pf']))}</td></tr>"
        for r in (period["groups"].get("vix") or [])
    )
    month_rows_html = "".join(
        f"<tr><td>{html.escape(str(m['month']))}</td><td class='num'>{m['n']}</td><td class='num {_cls(m['net'])}'><strong>{html.escape(_report_money_text(m['net']))}</strong></td>"
        f"<td class='num'>{html.escape(_report_pct_text(m['win']))}</td><td class='num'>{html.escape(_report_pf_text(m['pf']))}</td></tr>"
        for m in months_with_trades
    )
    insights_html = "".join(
        f"<li class='{html.escape(str(item['kind']))}'><strong>{html.escape(str(item['subject']))}</strong> {html.escape(str(item['text']))}<small>{html.escape(str(item['detail']))}</small></li>"
        for item in insights
    )
    open_html = ""
    if open_rows:
        known_risk = sum(float(r["risk"]) for r in open_rows if r["risk"] is not None)
        open_items = "".join(
            f"<tr><td><strong>{html.escape(str(r['symbol']))}</strong></td><td>{html.escape(str(r['strategy']))}</td><td>{html.escape(str(r['expiration']))}</td><td class='num'>{html.escape(str(r['risk_text']))}</td></tr>"
            for r in open_rows
        )
        open_html = f'''
        <section class="card">
          <h2>Open Exposure Now ({len(open_rows)} trades · {html.escape(format_dollars(known_risk))} known risk)</h2>
          <table><thead><tr><th>Symbol</th><th>Strategy</th><th>Expiration</th><th class="num">Max Risk</th></tr></thead><tbody>{open_items}</tbody></table>
        </section>'''

    snapshot_line = (
        f" · Verified NLV ${snapshot.net_liquidating_value:,.2f} ({html.escape(snapshot.captured_at)})"
        if snapshot is not None else ""
    )
    report_html = f'''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>All Other Trades Performance Report — {html.escape(str(period["label"]))}</title>
  <style>
    :root {{ --bg:#f6f4ef; --surface:#fff; --ink:#1f2933; --muted:#667085; --line:#d6d3ca; --profit:#0b7a4b; --loss:#b42318; --accent:#2f5d8c; }}
    * {{ box-sizing:border-box }}
    body {{ margin:0; background:var(--bg); color:var(--ink); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; font-size:14px; line-height:1.45 }}
    main {{ max-width:980px; margin:0 auto; padding:24px 18px 40px }}
    h1 {{ margin:0 0 4px; font-size:1.45rem }} h2 {{ margin:0 0 10px; font-size:1.05rem }} h3 {{ margin:12px 0 6px; font-size:.82rem; text-transform:uppercase; letter-spacing:.04em; color:var(--muted) }}
    .meta {{ color:var(--muted); font-size:.82rem; margin-bottom:16px }}
    .kpis {{ display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px; margin-bottom:14px }}
    .kpi,.card {{ background:var(--surface); border:1px solid var(--line); border-radius:8px; padding:12px 14px }}
    .card {{ margin-bottom:14px }}
    .kpi span {{ display:block; font-size:.74rem; color:var(--muted); font-weight:650 }}
    .kpi strong {{ display:block; font-size:1.3rem; margin-top:2px; font-variant-numeric:tabular-nums }}
    .kpi small {{ display:block; color:var(--muted); font-size:.76rem; margin-top:2px }}
    .profit {{ color:var(--profit) }} .loss {{ color:var(--loss) }} .muted {{ color:var(--muted) }}
    .two-col {{ display:grid; grid-template-columns:1fr 1fr; gap:14px }}
    table {{ width:100%; border-collapse:collapse; font-size:.84rem; font-variant-numeric:tabular-nums }}
    th,td {{ padding:6px 8px; border-top:1px solid #e4e1d8; text-align:left }}
    th {{ background:#ebe7dc; font-size:.72rem; text-transform:uppercase; color:var(--ink); border-top:0 }}
    .num {{ text-align:right }}
    ul.insights {{ list-style:none; margin:0; padding:0; display:grid; gap:8px }}
    ul.insights li {{ padding:8px 10px; border-radius:6px; background:#e8eef5 }}
    ul.insights li.leak {{ background:#fbe9e7 }} ul.insights li.edge {{ background:#e3f3ea }}
    ul.insights small {{ display:block; color:var(--muted); margin-top:2px }}
    @media(max-width:720px) {{ .kpis {{ grid-template-columns:repeat(2,1fr) }} .two-col {{ grid-template-columns:1fr }} }}
    @media print {{ body {{ background:#fff }} main {{ padding:0; max-width:none }} .card,.kpi {{ break-inside:avoid }} }}
  </style>
</head>
<body><main>
  <h1>All Other Trades — Performance Report ({html.escape(str(period["label"]))})</h1>
  <div class="meta">Generated {html.escape(stamp)} · Filters: {html.escape(filter_text)}{snapshot_line}</div>
  <div class="kpis">
    <div class="kpi"><span>Net P/L</span><strong class="{_cls(summary['net'])}">{html.escape(_report_money_text(summary['net']))}</strong><small>{summary['n']} closed · {html.escape(_report_pct_text(summary['roc']))} on risk</small></div>
    <div class="kpi"><span>Win Rate</span><strong>{html.escape(_report_pct_text(summary['win']))}</strong><small>Break-even: {html.escape(_report_pct_text(summary['breakeven']))}</small></div>
    <div class="kpi"><span>Avg Win / Avg Loss</span><strong><span class="profit">{html.escape(_report_plain_dollars(summary['aw']))}</span> / <span class="loss">{html.escape(_report_plain_dollars(summary['al']))}</span></strong><small>Expectancy {html.escape(_report_money_text(summary['avg']))}</small></div>
    <div class="kpi"><span>Profit Factor / Max DD</span><strong>{html.escape(_report_pf_text(summary['pf']))}</strong><small>DD {html.escape(_report_money_text(summary['dd']))} · streak {summary['streak']}</small></div>
  </div>
  {yoy_html}
  {f'<section class="card"><h2>Key Call-outs ({html.escape(str(period["label"]))})</h2><ul class="insights">{insights_html}</ul></section>' if insights_html else ''}
  {f'<section class="card"><h2>Strategy Scorecard ({html.escape(str(period["label"]))})</h2><table><thead><tr><th>Strategy</th><th class="num">Trades</th><th class="num">Net P/L</th><th class="num">Win %</th><th class="num">Avg Win</th><th class="num">Avg Loss</th><th class="num">PF</th><th class="num">ROC</th></tr></thead><tbody>{strat_rows_html}</tbody></table></section>' if strat_rows_html else ''}
  {f'<section class="card"><h2>By Entry VIX Regime ({html.escape(str(period["label"]))})</h2><table><thead><tr><th>VIX Regime</th><th class="num">Trades</th><th class="num">Net P/L</th><th class="num">Win %</th><th class="num">PF</th></tr></thead><tbody>{vix_rows_html}</tbody></table></section>' if vix_rows_html else ''}
  {f'<section class="card"><h2>Monthly Breakdown ({html.escape(str(period["label"]))})</h2><table><thead><tr><th>Month</th><th class="num">Trades</th><th class="num">Net P/L</th><th class="num">Win %</th><th class="num">PF</th></tr></thead><tbody>{month_rows_html}</tbody></table></section>' if month_rows_html else ''}
  {open_html}
</main></body></html>'''

    return {
        "title": f"All Other Trades Performance Report ({period['label']})",
        "period": selected_key,
        "generated_at": stamp,
        "filename_html": f"other-trades-performance-report-{as_of}.html",
        "filename_md": f"other-trades-performance-report-{as_of}.md",
        "html": report_html,
        "markdown": markdown,
    }


def render_other_trades_projection_html(rows: list[JournalTrade], snapshot: AccountBalanceSnapshot | None) -> str:
    projection = account_projection(rows, snapshot.net_liquidating_value if snapshot else None, date.today())
    snapshot_text = f"Verified NLV ${snapshot.net_liquidating_value:,.2f} captured {html.escape(snapshot.captured_at)}" if snapshot else "No verified broker NLV snapshot"
    projection_coverage = (
        f"Window {projection.window_start:%b %Y}–{projection.window_end:%b %Y} · "
        f"{projection.lookback_months} completed months · P/L coverage {projection.known_closed}/{projection.total_closed} closed rows"
        if projection.window_start and projection.window_end else "No completed-month window"
    )
    projection_text = (
        f"{projection_coverage} · known journal P/L {format_money(projection.known_pnl)} · monthly run rate {format_money(projection.monthly_run_rate)}"
        if projection.available else f"{projection_coverage} · {html.escape((projection.reason or 'Unavailable').rstrip('.'))}"
    )
    projection_values = "" if not projection.available else (
        f"<div class=\"projection-values\"><span>3 mo <strong>{html.escape(format_money(projection.horizon_3))}</strong></span><span>6 mo <strong>{html.escape(format_money(projection.horizon_6))}</strong></span><span>12 mo <strong>{html.escape(format_money(projection.horizon_12))}</strong></span></div>"
    )
    return (
        '<div class="projection"><h2>Account NLV + journal P/L scenario (excluding SPX/RUT 0DTE spreads)</h2>'
        f"<p>{snapshot_text}. {projection_text}. This is a simple additive scenario, not a forecast; deposits and withdrawals do not affect the P/L trend.</p>{projection_values}</div>"
    )


def render_other_trades_performance_html(
    rows: list[JournalTrade],
    snapshot: AccountBalanceSnapshot | None,
    today: date | None = None,
    vix_history: dict[date, VixBar] | None = None,
) -> str:
    today = today or date.today()
    payload = other_trades_performance_payload(rows, today, vix_history=vix_history)
    payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    period_buttons = "".join(
        f'<button type="button" data-perf-period="{key}" aria-pressed="{str(key == "all").lower()}">{html.escape(str(period["label"]))}</button>'
        for key, period in payload["periods"].items()
    )
    # The page script fills the popovers and reveals this block only when the payload carries filter_options.
    filter_controls = "".join(
        f'<div class="perf-filter" data-perf-filter="{key}"><button type="button" class="perf-add" aria-haspopup="true" aria-expanded="false" '
        f'aria-controls="perf-pop-{key}">+ {label}</button><div class="perf-pop" id="perf-pop-{key}" role="dialog" aria-label="Filter by {label}" hidden></div></div>'
        for key, label in (("strategy", "Strategy"), ("symbol", "Symbol"), ("dte", "DTE"), ("vix", "VIX"))
    )
    return f'''<section data-panel="performance" class="perf" hidden>
    <div class="perf-toolbar"><div class="perf-seg" role="group" aria-label="Performance period">{period_buttons}</div><div class="perf-filters" data-perf-filters hidden>{filter_controls}<span class="perf-chips" data-perf-chips></span><button type="button" class="perf-clear" data-perf-clear hidden>Clear all</button><span class="perf-filter-msg" data-perf-filter-msg role="status" aria-live="polite"></span></div><button type="button" class="perf-report-btn" data-perf-report>Build report</button><span data-perf-coverage></span><div class="perf-filtered" data-perf-filtered hidden></div></div>
    <div class="perf-kpis" data-perf-kpis></div>
    <section class="perf-card perf-yoy" data-perf-yoy hidden>
      <div class="perf-head"><h2>Year-over-year comparison</h2><div class="perf-yoy-controls"><label>Compare <select data-yoy-curr aria-label="Compare year"></select></label><label>vs <select data-yoy-base aria-label="Baseline year"></select></label></div></div>
      <div class="perf-yoy-kpis" data-yoy-kpis></div>
      <div class="perf-yoy-grid">
        <div class="perf-yoy-sub"><h3>P&amp;L bridge decomposition</h3><div data-yoy-waterfall></div></div>
        <div class="perf-yoy-sub"><div class="perf-head"><h3>Loss severity (% of max risk)</h3><div class="perf-yoy-legend" data-yoy-sev-legend></div></div><div data-yoy-severity></div><div class="perf-yoy-note" data-yoy-sev-note></div></div>
      </div>
      <div class="perf-yoy-grid">
        <div class="perf-yoy-sub"><h3>Largest strategy swings</h3><div data-yoy-strategies></div></div>
        <div class="perf-yoy-sub"><h3>Trade-plan adherence</h3><div data-yoy-plan></div></div>
      </div>
    </section>
    <div class="perf-grid perf-g21">
      <div class="perf-card"><div class="perf-head"><h2>Equity curve &amp; drawdown</h2><label class="perf-vix-toggle" data-perf-vix-toggle hidden><input type="checkbox" checked> Overlay VIX</label><small>Cumulative realised P/L by close date · hover for each trade</small></div><div data-perf-chart="equity"></div></div>
      <div class="perf-card"><div class="perf-head"><h2>What the numbers are saying</h2><small>Groups with {OTHER_PERFORMANCE_INSIGHT_MIN_TRADES}+ closed trades</small></div><ul class="perf-insights" data-perf-insights></ul></div>
    </div>
    <div class="perf-grid perf-g11" data-perf-vix-section hidden>
      <div class="perf-card"><div class="perf-head"><h2>By entry VIX regime</h2><small>CBOE daily VIX close at trade entry · Net P/L · trades</small></div><div class="perf-rank" data-perf-rank="vix"></div></div>
      <div class="perf-card"><div class="perf-head"><h2>By VIX change during hold</h2><small>Close VIX minus entry VIX · Net P/L · trades</small></div><div class="perf-rank" data-perf-rank="vix-change"></div></div>
    </div>
    <div class="perf-grid perf-g111">
      <div class="perf-card"><div class="perf-head"><h2>Net by close month</h2><small>Hover for trades and win rate</small></div><div data-perf-chart="months"></div></div>
      <div class="perf-card"><div class="perf-head"><h2>By strategy</h2><small>Net P/L · trades</small></div><div class="perf-rank" data-perf-rank="strategy"></div><p class="perf-note">Strategies with fewer than {OTHER_PERFORMANCE_COMPACT_MIN_TRADES} trades are pooled as Other.</p></div>
      <div class="perf-card"><div class="perf-head"><h2>By DTE at entry</h2><small>Net P/L · trades</small></div><div class="perf-rank" data-perf-rank="dte"></div><h3>By holding period</h3><div class="perf-rank" data-perf-rank="hold"></div></div>
    </div>
    <div class="perf-grid perf-g111">
      <div class="perf-card"><div class="perf-head"><h2>Win/loss size</h2><small>Each trade's P/L, $25 buckets</small></div><div data-perf-chart="hist"></div></div>
      <div class="perf-card"><div class="perf-head"><h2>Symbols</h2><small data-perf-symbol-count></small></div><div class="perf-split"><div><h3>Best</h3><div class="perf-rank" data-perf-rank="symbol-best"></div></div><div><h3>Worst</h3><div class="perf-rank" data-perf-rank="symbol-worst"></div></div></div></div>
      <div class="perf-card"><div class="perf-head"><h2>By entry weekday</h2><small>Net P/L · trades</small></div><div class="perf-rank" data-perf-rank="weekday"></div><h3>Open risk now</h3><div class="perf-open" data-perf-open></div></div>
    </div>
    <details class="perf-card perf-details" data-perf-details="strategy"><summary><h2>Strategy scorecard</h2><small>Every strategy · click a column to sort</small></summary><div class="perf-scroll" data-perf-table="strategy"></div></details>
    <details class="perf-card perf-details" data-perf-details="symbol"><summary><h2>Symbol scorecard</h2><small>Every symbol · click a column to sort</small></summary><input class="perf-search" type="search" placeholder="Filter symbols…" aria-label="Filter symbols" data-perf-symbol-search><div class="perf-scroll" data-perf-table="symbol"></div></details>
    {render_other_trades_projection_html(rows, snapshot)}
    <div class="perf-modal" data-perf-report-modal hidden role="dialog" aria-modal="true" aria-labelledby="perf-report-title">
      <div class="perf-modal-card">
        <div class="perf-modal-head"><h2 id="perf-report-title">Performance Report</h2><div class="perf-modal-actions"><button type="button" class="primary" data-report-download-html>Download HTML</button><button type="button" data-report-download-md>Download Markdown</button><button type="button" data-report-print>Print / Save PDF</button><button type="button" data-report-close aria-label="Close report">Close</button></div></div>
        <iframe class="perf-modal-frame" data-perf-report-frame title="Performance report preview"></iframe>
      </div>
    </div>
    <script type="application/json" id="perf-data">{payload_json}</script>
    <script>{OTHER_PERFORMANCE_SCRIPT}</script>
  </section>'''


def format_monthly_net(value: float) -> str:
    return "$0" if value == 0 else format_money(value)


def format_profit_factor(value: float | None) -> str:
    return "—" if value is None else "∞ (no gross loss)" if math.isinf(value) else f"{value:.2f}"


def other_trade_return(trade: JournalTrade) -> float | None:
    if trade.realised_pnl is None:
        return None
    if trade.opening_side == "DEBIT" and trade.entry_debit:
        basis = trade.entry_debit * max(abs(trade.quantity), 1) * CONTRACT_MULTIPLIER
    else:
        basis = trade.max_risk
    return None if basis in {None, 0} else trade.realised_pnl / basis


def other_trade_result_display(trade: JournalTrade) -> str:
    if trade.status in {"OPEN", "ADJUSTED", "REVIEW"}:
        return "OPEN"
    return "UNRECONCILED" if trade.realised_pnl is None else format_money(trade.realised_pnl)


def other_trade_return_display(trade: JournalTrade) -> str:
    if trade.status in {"OPEN", "ADJUSTED", "REVIEW"}:
        return "N/A"
    if trade.max_risk is None:
        return "N/A" if other_trade_has_undefined_risk(trade) else "UNKNOWN"
    value = other_trade_return(trade)
    return "UNKNOWN" if value is None else format_percent(value)


def other_trade_capture_display(trade: JournalTrade) -> str:
    if trade.status in {"OPEN", "ADJUSTED", "REVIEW"} or trade.opening_side == "DEBIT":
        return "N/A"
    value = premium_capture(trade)
    return "UNKNOWN" if value is None else format_percent(value)


def other_trade_source_display(trade: JournalTrade) -> str:
    if trade.status in {"OPEN", "ADJUSTED", "REVIEW"}:
        return "Not realised"
    if trade.realised_pnl is None:
        return "No matched close"
    return trade.realised_pnl_source.replace("_", " ").title() if trade.realised_pnl_source else "Unknown"


def other_trade_has_undefined_risk(trade: JournalTrade) -> bool:
    return trade.strategy_type in {"short-call", "short-put", "short-strangle"}


def render_other_trade_history_row(trade: JournalTrade) -> str:
    opened = journal_date(trade.opened_at)
    closed = journal_date(trade.closed_at)
    opening = (
        f"Credit ${trade.entry_credit:,.2f}"
        if trade.entry_credit is not None
        else f"Debit ${trade.entry_debit:,.2f}"
        if trade.entry_debit is not None
        else "Unknown"
    )
    strategy = trade.strategy_type.replace("-", " ").title()
    source = other_trade_source_display(trade)
    opened_label = f"{opened:%d %b %Y}" if opened else "Unknown"
    closed_label = (
        f"{closed:%d %b %Y} close"
        if closed
        else "Close date unavailable" if trade.status in {"CLOSED", "EXPIRED"} else "Open"
    )
    return (
        f'<tr data-symbol="{html.escape(trade.symbol.upper())}" data-strategy="{html.escape(trade.strategy_type)}">'
        f"<td><strong>{opened_label}</strong><small>{closed_label}</small></td>"
        f"<td><strong>{html.escape(trade.symbol)}</strong><small>{html.escape(strategy)}</small></td>"
        f"<td>{html.escape(trade.expiration)}<small>{trade.dte_at_entry if trade.dte_at_entry is not None else '—'} DTE</small></td>"
        f"<td>{html.escape(trade.strikes)}<small>{abs(trade.quantity)} contract{'s' if abs(trade.quantity) != 1 else ''}</small></td>"
        f"<td>{html.escape(opening)}<small>Risk {'UNDEFINED' if trade.max_risk is None and other_trade_has_undefined_risk(trade) else 'UNKNOWN' if trade.max_risk is None else html.escape(format_money(trade.max_risk))}</small></td>"
        f'<td><strong class="{pnl_class(trade.realised_pnl)}">{html.escape(other_trade_result_display(trade))}</strong>'
        f"<small>Return {html.escape(other_trade_return_display(trade))}</small></td>"
        f"<td>{html.escape(other_trade_capture_display(trade))}<small>{html.escape(source)}</small></td>"
        f"<td><span class=\"status\">{html.escape(trade.status)}</span></td></tr>"
    )


def render_other_trades_dashboard_html(
    trades: list[JournalTrade],
    month_start: date,
    snapshot: AccountBalanceSnapshot | None = None,
) -> str:
    eligible_count = sum(is_other_trades_dashboard_row(trade) for trade in trades)
    rows = other_trades_rows(trades)
    duplicate_count = eligible_count - len(rows)
    dashboard = build_other_trades_calendar(rows, month_start)
    stats = stat_block(rows)
    month_label = month_start.strftime("%B %Y")
    previous_month = shift_dashboard_month(month_start, -1)
    next_month = shift_dashboard_month(month_start, 1)
    previous_year = month_start.year - 1
    next_year = month_start.year + 1
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    symbols = sorted({trade.symbol.upper() for trade in rows})
    strategies = sorted({trade.strategy_type for trade in rows})
    symbol_options = "".join(f'<option value="{html.escape(symbol)}">{html.escape(symbol)}</option>' for symbol in symbols)
    strategy_options = "".join(
        f'<option value="{html.escape(strategy)}">{html.escape(strategy.replace("-", " ").title())}</option>'
        for strategy in strategies
    )
    week_headers = "".join(f"<div>{label}</div>" for label in ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun", "Week Net"])
    week_rows: list[str] = []
    for week in dashboard.weeks:
        days = "".join(render_zero_dte_day(day) for day in week)
        week_rows.append(
            '<div class="week-row">'
            f"{days}<aside class=\"week-total\"><span>Week Net</span>"
            f'<strong class="{pnl_class(zero_dte_week_total(week))}">{html.escape(format_money(zero_dte_week_total(week)))}</strong>'
            f"<small>{sum(day.trade_count for day in week if day.in_month)} trades</small></aside></div>"
        )
    history_rows = "".join(render_other_trade_history_row(trade) for trade in reversed(rows))
    year_months = render_other_trades_month_cards(rows, month_start.year, date.today())
    return f"""<!doctype html>
<html lang="en" data-upload-token="{DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(OTHER_TRADES_DASHBOARD_TITLE)}</title>
  <style>
    :root {{ --bg:#f6f4ef; --surface:#fff; --ink:#1f2933; --muted:#667085; --line:#d6d3ca; --profit:#0b7a4b; --loss:#b42318; --flat:#475467; --accent:#2f5d8c; --warn:#b54708; }}
    * {{ box-sizing:border-box }} body {{ margin:0;background:var(--bg);color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif }}
    main {{ width:min(1480px,calc(100vw - 32px));margin:auto;padding:24px 0 40px }}
    h1,h2 {{ margin:0 }} .topbar {{ display:flex;justify-content:space-between;align-items:end;gap:16px;margin-bottom:18px }} .sync-control {{ display:flex;align-items:center;gap:8px }} .sync-control button {{ border:0;border-radius:6px;background:var(--accent);color:white;padding:8px 10px;font:inherit;font-weight:800;cursor:pointer }} .sync-control button:disabled {{ opacity:.6;cursor:wait }} [data-sync-status] {{ color:var(--muted);font-size:.78rem }} [data-sync-status][data-state="error"] {{ color:var(--loss) }} [data-sync-status][data-state="warning"] {{ color:var(--warn) }}
    .subtitle,small {{ display:block;color:var(--muted);font-size:.78rem;margin-top:4px }}
    .tabs {{ display:flex;gap:4px;border-bottom:1px solid var(--line);margin-bottom:18px }}
    .tabs button {{ border:0;border-bottom:3px solid transparent;background:transparent;padding:10px 14px;font:inherit;font-weight:750;color:var(--muted);cursor:pointer }}
    .tabs button[aria-selected="true"] {{ color:var(--accent);border-bottom-color:var(--accent) }}
    .summary {{ display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-bottom:18px }}
    .metric {{ border:1px solid var(--line);background:var(--surface);border-radius:8px;padding:12px 14px }}
    .metric span,.week-total span,.day footer {{ display:block;color:var(--muted);font-size:.78rem }} .metric strong {{ display:block;margin-top:4px;font-size:1.3rem }}
    .nav {{ display:grid;grid-template-columns:1fr auto 1fr;align-items:center;border:1px solid var(--line);border-radius:8px;background:var(--surface);padding:10px 12px;margin-bottom:14px }}
    .nav a {{ color:var(--accent);font-weight:800;text-decoration:none }} .nav a:last-child {{ text-align:right }}
    .calendar-wrap,.table-wrap {{ overflow:auto;border:1px solid var(--line);border-radius:8px;background:var(--surface) }}
    .calendar {{ min-width:1080px }} .weekday-row,.week-row {{ display:grid;grid-template-columns:repeat(7,minmax(132px,1fr)) minmax(132px,.82fr) }}
    .weekday-row {{ background:#ebe7dc }} .weekday-row div {{ padding:10px;font-size:.78rem;font-weight:700;text-transform:uppercase }}
    .week-row {{ border-top:1px solid var(--line) }} .day,.week-total {{ min-height:116px;border-right:1px solid var(--line);padding:10px }}
    .day header {{ display:flex;justify-content:space-between;margin-bottom:8px }} .day ul {{ list-style:none;margin:0;padding:0;display:grid;gap:5px }}
    .day li {{ background:#f9fafb;padding:5px 8px;border-radius:6px }} .day li em {{ font-style:normal;font-weight:800 }} .outside {{ background:#f2f1ec;color:#98a2b3 }}
    .week-total {{ border-right:0;background:#f5f8fb;display:flex;flex-direction:column;justify-content:center;gap:6px }}
    .profit {{ color:var(--profit) }} .loss {{ color:var(--loss) }} .flat {{ color:var(--flat) }} .unknown,.unknown-note {{ color:var(--warn) }}
    .year-grid {{ display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px }}
    .month-summary {{ min-height:132px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:10px;border:1px solid var(--line);border-radius:8px;background:var(--surface);text-decoration:none }}
    .month-summary span {{ color:var(--muted);font-size:.82rem;font-weight:800;text-transform:uppercase }} .month-summary strong {{ font-size:1.75rem }} .month-summary em {{ font-style:normal;color:var(--muted);font-size:.9rem;font-weight:700 }} .month-summary small {{ margin-top:0;font-weight:600 }}
    .month-summary.profit {{ border-color:#9bd7bc;background:#f2fbf6 }} .month-summary.loss {{ border-color:#f4aaa5;background:#fff5f4 }} .month-summary:hover {{ box-shadow:0 3px 12px rgba(31,41,51,.12) }}
    .filters {{ display:flex;gap:10px;align-items:end;margin-bottom:12px }} label {{ color:var(--muted);font-size:.78rem;font-weight:700 }} .table-wrap h2 {{ padding:12px 12px 0;font-size:1rem }} .projection {{ border:1px solid var(--line);border-radius:8px;background:var(--surface);padding:14px;margin-top:12px }} .projection p {{ color:var(--muted);line-height:1.45 }} .projection-values {{ display:flex;gap:24px }} .projection-values span {{ color:var(--muted) }} .projection-values strong {{ color:var(--ink);display:block;font-size:1.25rem }}
    select {{ display:block;margin-top:4px;padding:8px 10px;border:1px solid var(--line);border-radius:6px;background:var(--surface);font:inherit }}
    table {{ width:100%;min-width:1120px;border-collapse:collapse;font-size:.86rem }} th {{ padding:10px;background:#ebe7dc;text-align:left;font-size:.72rem;text-transform:uppercase }}
    td {{ padding:11px 10px;border-top:1px solid var(--line);vertical-align:top }} td>strong {{ display:block }} .status {{ font-size:.7rem;font-weight:800;background:#eef2f6;border-radius:999px;padding:4px 8px }}
    .history-count {{ margin-left:auto;color:var(--accent);font-weight:800 }} [hidden] {{ display:none!important }}
    @media(max-width:720px) {{ main {{ width:calc(100vw - 20px) }} .topbar {{ display:block }} .summary,.year-grid {{ grid-template-columns:repeat(2,1fr) }} .filters {{ flex-wrap:wrap }} }}
    {OTHER_PERFORMANCE_CSS}
  </style>
</head>
<body><main>
  <div class="topbar"><div><h1>{html.escape(OTHER_TRADES_DASHBOARD_TITLE)}</h1><div class="subtitle">All journaled option trades except SPX/RUT 0DTE spreads, which have their own dashboard · generated {generated_at}</div></div><div class="sync-control"><button type="button" data-sync-journal>Sync journal</button><span data-sync-status aria-live="polite">Checking sync service…</span></div></div>
  <nav class="tabs"><button data-tab="calendar" aria-selected="true">Calendar</button><button data-tab="year" aria-selected="false">Close-month view</button><button data-tab="performance" aria-selected="false">Performance</button><button data-tab="history" aria-selected="false">Trade history</button></nav>
  <section data-panel="calendar">
    <div class="summary">
      <div class="metric"><span>All-time Net</span><strong class="{pnl_class(stats.total_realised_pnl)}">{html.escape(format_money(stats.total_realised_pnl))}</strong></div>
      <div class="metric"><span>Closed Trades</span><strong>{stats.closed_trades}</strong></div>
      <div class="metric"><span>Win Rate</span><strong>{html.escape(format_percent(stats.win_rate))}</strong></div>
      <div class="metric"><span>Expectancy</span><strong class="{pnl_class(stats.expectancy)}">{html.escape(format_money(stats.expectancy))}</strong></div>
      <div class="metric"><span>Average P/L</span><strong class="{pnl_class(stats.average_pnl)}">{html.escape(format_money(stats.average_pnl))}</strong></div>
      <div class="metric"><span>Avg Premium Capture</span><strong>{html.escape(format_percent(stats.average_premium_capture))}</strong></div>
      <div class="metric"><span>Avg Debit Return</span><strong>{html.escape(format_percent(stats.average_return_on_debit))}</strong></div>
      <div class="metric"><span>Open / Adjusted</span><strong>{stats.open_trades} / {stats.adjusted_trades}</strong></div>
      <div class="metric"><span>Exact Duplicates Excluded</span><strong>{duplicate_count}</strong></div>
    </div>
    <nav class="nav"><a href="?month={previous_month:%Y-%m}&amp;view=calendar">← {previous_month:%b %Y}</a><h2>{month_label}</h2><a href="?month={next_month:%Y-%m}&amp;view=calendar">{next_month:%b %Y} →</a></nav>
    <div class="calendar-wrap"><div class="calendar"><div class="weekday-row">{week_headers}</div>{''.join(week_rows)}</div></div>
  </section>
  <section data-panel="year" hidden>
    <nav class="nav"><a href="?month={previous_year}-01&amp;view=year">← {previous_year}</a><h2>{month_start.year} realised close-month net P/L</h2><a href="?month={next_year}-01&amp;view=year">{next_year} →</a></nav>
    <div class="year-grid">{year_months}</div>
  </section>
  {render_other_trades_performance_html(rows, snapshot)}
  <section data-panel="history" hidden>
    <div class="filters"><label>Symbol<select id="symbol-filter"><option value="ALL">All symbols</option>{symbol_options}</select></label><label>Strategy<select id="strategy-filter"><option value="ALL">All strategies</option>{strategy_options}</select></label><strong class="history-count"><span id="visible-count">{len(rows)}</span> trades</strong></div>
    <div class="table-wrap"><table><thead><tr><th>Opened / closed</th><th>Symbol / strategy</th><th>Expiration</th><th>Strikes</th><th>Opening / risk</th><th>P/L / return</th><th>Capture / source</th><th>Status</th></tr></thead><tbody id="history-body">{history_rows}</tbody></table></div>
  </section>
  <script>(()=>{{
    const tabs=[...document.querySelectorAll('[data-tab]')];
    const allowedTabs=new Set(['calendar','year','performance','history']);
    const selectTab=(requested,remember=true)=>{{const selected=allowedTabs.has(requested)?requested:'calendar';tabs.forEach(item=>item.setAttribute('aria-selected',String(item.dataset.tab===selected)));document.querySelectorAll('[data-panel]').forEach(panel=>panel.hidden=panel.dataset.panel!==selected);if(remember){{const url=new URL(window.location.href);url.searchParams.set('view',selected);window.history.replaceState(null,'',url);}}}};
    tabs.forEach(button=>button.addEventListener('click',()=>selectTab(button.dataset.tab)));
    const symbol=document.querySelector('#symbol-filter'),strategy=document.querySelector('#strategy-filter'),rows=[...document.querySelectorAll('#history-body tr')];
    const apply=(remember=true)=>{{let visible=0;rows.forEach(row=>{{row.hidden=(symbol.value!=='ALL'&&row.dataset.symbol!==symbol.value)||(strategy.value!=='ALL'&&row.dataset.strategy!==strategy.value);if(!row.hidden)visible++;}});document.querySelector('#visible-count').textContent=visible;if(remember){{const url=new URL(window.location.href);symbol.value==='ALL'?url.searchParams.delete('symbol'):url.searchParams.set('symbol',symbol.value);strategy.value==='ALL'?url.searchParams.delete('strategy'):url.searchParams.set('strategy',strategy.value);window.history.replaceState(null,'',url);}}}};
    symbol.addEventListener('change',()=>apply());strategy.addEventListener('change',()=>apply());
    const params=new URLSearchParams(window.location.search);
    const requestedSymbol=params.get('symbol'),requestedStrategy=params.get('strategy');
    if(requestedSymbol&&[...symbol.options].some(option=>option.value===requestedSymbol))symbol.value=requestedSymbol;
    if(requestedStrategy&&[...strategy.options].some(option=>option.value===requestedStrategy))strategy.value=requestedStrategy;
    selectTab(params.get('view')||'calendar',false);
    apply(false);
    const token=document.documentElement.dataset.uploadToken||'',syncButton=document.querySelector('[data-sync-journal]'),syncStatus=document.querySelector('[data-sync-status]');let syncTimer=null;
    const renderSync=(result)=>{{const state=result.state||'error';syncStatus.dataset.state=state;syncStatus.textContent=result.message||'Sync status unavailable.';syncButton.disabled=!result.available||state==='running';if(state==='running'){{clearTimeout(syncTimer);syncTimer=setTimeout(refreshSync,1000);return;}}let reload=false;try{{reload=sessionStorage.getItem('other-dashboard-sync-pending')==='1';sessionStorage.removeItem('other-dashboard-sync-pending')}}catch(error){{}}if(reload&&(state==='success'||state==='warning'))window.location.reload();}};
    const refreshSync=async()=>{{if(!token||token.startsWith('__')){{renderSync({{available:false,state:'unavailable',message:'Open the served dashboard to sync.'}});return;}}try{{const response=await fetch('/api/sync-journal/status',{{headers:{{'X-Dashboard-Token':token}},cache:'no-store'}}),result=await response.json();if(!response.ok)throw new Error(result.error||'Sync status unavailable.');renderSync(result)}}catch(error){{renderSync({{available:false,state:'error',message:error.message||'Sync service unavailable.'}})}}}};
    syncButton.addEventListener('click',async()=>{{syncButton.disabled=true;syncStatus.dataset.state='running';syncStatus.textContent='Starting journal sync…';try{{const response=await fetch('/api/sync-journal',{{method:'POST',headers:{{'X-Dashboard-Token':token}}}}),result=await response.json();if(!response.ok&&response.status!==409)throw new Error(result.error||result.message||'Sync could not start.');try{{sessionStorage.setItem('other-dashboard-sync-pending','1')}}catch(error){{}}renderSync(result)}}catch(error){{renderSync({{available:true,state:'error',message:error.message||'Sync could not start.'}})}}}});
    const busy=()=>!!document.querySelector('[id^="perf-pop-"]:not([hidden])')||!!document.querySelector('[data-perf-report-modal]:not([hidden])')||!!(document.activeElement&&document.activeElement.matches('.perf input,.perf select'));
    const reloadWhenIdle=()=>busy()?window.setTimeout(reloadWhenIdle,5000):window.location.reload();
    refreshSync();window.setTimeout(reloadWhenIdle,{INDEX_0DTE_DASHBOARD_REFRESH_SECONDS * 1000});
  }})();</script>
</main></body></html>"""


def load_other_trades(account: str | None = None) -> list[JournalTrade]:
    trades = journal_db.list_trades({"limit": 100000}, DB_PATH)
    if account is not None:
        trades = [trade for trade in trades if trade.source_account == account]
    return trades


def other_trades_filtered_performance(account: str | None, filters: dict[str, list[str]]) -> dict[str, object]:
    """Fresh, read-only performance payload for the dashboard's filter endpoint."""
    return other_trades_performance_payload(other_trades_rows(load_other_trades(account), account), date.today(), filters)


def other_trades_filtered_report(
    account: str | None, filters: dict[str, list[str]], options: dict[str, str] | None = None,
) -> dict[str, str]:
    """Fresh, read-only HTML and Markdown performance report for the dashboard's report endpoint."""
    rows = other_trades_rows(load_other_trades(account), account)
    snapshot_account = dashboard_account_for_rows(rows, account)
    snapshot = journal_db.latest_account_balance_snapshot(snapshot_account, DB_PATH) if snapshot_account else None
    payload = other_trades_performance_payload(rows, date.today(), filters)
    opts = options or {}
    return build_other_trades_performance_report(
        payload,
        snapshot=snapshot,
        period_key=opts.get("period", "all"),
        from_year=opts.get("fromYear"),
        to_year=opts.get("toYear"),
    )


def write_other_trades_dashboard(output: Path, account: str | None = None, month: str | None = None) -> Path:
    month_start = parse_dashboard_month(month)
    trades = load_other_trades(account)
    rows = other_trades_rows(trades, account)
    snapshot_account = dashboard_account_for_rows(rows, account)
    snapshot = journal_db.latest_account_balance_snapshot(snapshot_account, DB_PATH) if snapshot_account else None
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_other_trades_dashboard_html(trades, month_start, snapshot), encoding="utf-8")
    return output


def show_other_trades_dashboard(args: argparse.Namespace) -> None:
    try:
        csv_value = getattr(args, "transactions_csv", None)
        if csv_value:
            stock_fill_count, imported_count, skipped_count = import_other_history_trades_csv(
                Path(csv_value),
                getattr(args, "account", None),
            )
            console.print(
                f"Stock-option CSV: {stock_fill_count} fills; "
                f"{imported_count} trades imported; {skipped_count} opening groups skipped."
            )
        output = write_other_trades_dashboard(
            Path(getattr(args, "output", DEFAULT_OTHER_TRADES_DASHBOARD_PATH)),
            getattr(args, "account", None),
            getattr(args, "month", None),
        ).resolve()
    except ValueError as exc:
        console.print(Panel(str(exc), title="Dashboard Error", border_style="red", box=box.ROUNDED))
        return
    if getattr(args, "serve", False):
        port = int(getattr(args, "port", 8766))
        host, host_status = resolve_dashboard_host(getattr(args, "host", "127.0.0.1"))
        url = f"http://{host}:{port}/"

        def render_requested_month(month_value: str) -> str:
            parse_dashboard_month(month_value)
            month_output = write_other_trades_dashboard(
                output,
                getattr(args, "account", None),
                month_value,
            )
            return month_output.read_text(encoding="utf-8")

        sync_dashboard = None
        if bool(getattr(args, "dashboard_sync_enabled", False)):
            sync_args = argparse.Namespace(**vars(args))
            sync_args.other_dashboard_output = str(output)
            sync_dashboard = lambda: run_dashboard_sync(sync_args)

        try:
            server_args = (output, Path(getattr(args, "screenshot_dir", DEFAULT_OTHER_TRADES_SCREENSHOT_DIR)), port, render_requested_month)
            account = getattr(args, "account", None)
            server_kwargs: dict[str, Any] = {
                "host": host,
                "performance_data": lambda filters: other_trades_filtered_performance(account, filters),
                "performance_report": lambda filters, options: other_trades_filtered_report(account, filters, options),
            }
            if sync_dashboard is not None:
                server_kwargs["sync_dashboard"] = sync_dashboard
            server = create_dashboard_server(*server_args, **server_kwargs)
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                message = (
                    f"Port {port} is already in use, usually by an earlier dashboard server.\n"
                    "Stop the earlier terminal with Ctrl+C, or restart with a different port such as --port 8767."
                )
            else:
                message = f"Dashboard server could not start: {exc}"
            console.print(Panel(message, title="Dashboard Server Error", border_style="red", box=box.ROUNDED))
            return
        if getattr(args, "open", False):
            webbrowser.open(url)
        console.print(
            Panel(
                f"Dashboard available at {url}\n{host_status}\nMonth navigation is enabled.\nPress Ctrl+C to stop.",
                title=OTHER_TRADES_DASHBOARD_TITLE,
                border_style="cyan",
                box=box.ROUNDED,
            )
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            console.print("Dashboard server stopped.")
        finally:
            server.server_close()
        return
    if getattr(args, "open", False):
        webbrowser.open(output.as_uri())
    console.print(Panel(f"Dashboard written to {output}", title=OTHER_TRADES_DASHBOARD_TITLE, border_style="cyan", box=box.ROUNDED))


def dashboard_trade_detail_source(
    args: argparse.Namespace,
    trades: list[JournalTrade],
    month_start: date,
) -> tuple[date | None, list[DashboardTradeDetail]]:
    cache_value = getattr(args, "transactions_cache", None)
    cache_path = Path(cache_value) if cache_value else None
    csv_value = getattr(args, "transactions_csv", None)
    requested_start = getattr(args, "transactions_start", None)
    if csv_value:
        csv_path = Path(csv_value)
        if not csv_path.exists():
            raise ValueError(f"transactions CSV not found: {csv_path}")
        start = requested_start or month_start
        details = dashboard_trade_details_from_csv(csv_path, trades, start)
        if cache_path:
            write_dashboard_trade_detail_cache(cache_path, details, start)
        return start, details
    if cache_path:
        cached_start, details = load_dashboard_trade_detail_cache(cache_path)
        details = refresh_dashboard_trade_detail_pnl(details, trades)
        if requested_start:
            details = [
                detail
                for detail in details
                if datetime.fromisoformat(detail.opened_at).date() >= requested_start
            ]
        return requested_start or cached_start, details
    return requested_start, []


def dashboard_screenshot_urls(
    output: Path,
    screenshot_dir: Path,
    trade_details: list[DashboardTradeDetail],
) -> dict[str, str]:
    urls: dict[str, str] = {}
    for detail in trade_details:
        card_id = dashboard_trade_card_id(detail)
        for extension in SCREENSHOT_EXTENSIONS:
            image_path = screenshot_dir / f"{card_id}{extension}"
            if image_path.is_file():
                relative = os.path.relpath(image_path.resolve(), output.resolve().parent)
                urls[card_id] = urllib.parse.quote(relative.replace(os.sep, "/"))
                break
    return urls


def write_zero_dte_dashboard(args: argparse.Namespace) -> Path:
    month_start = parse_dashboard_month(args.month)
    trades = journal_db.list_trades({"limit": 100000}, DB_PATH)
    if getattr(args, "account", None):
        trades = [trade for trade in trades if trade.source_account == args.account]
    dashboard = build_zero_dte_calendar(trades, month_start, args.symbol)
    performance_trades = zero_dte_dashboard_trades(trades, args.symbol)
    transaction_start, trade_details = dashboard_trade_detail_source(args, trades, month_start)
    target_symbols = {zero_dte_display_symbol(symbol) for symbol in zero_dte_symbol_aliases(args.symbol)}
    trade_details = [detail for detail in trade_details if detail.symbol in target_symbols]
    output = Path(args.output) if args.output else Path(f"{dashboard.symbol.lower()}-0dte-dashboard-{month_start:%Y-%m}.html")
    screenshot_dir = Path(getattr(args, "screenshot_dir", DEFAULT_INDEX_0DTE_SCREENSHOT_DIR))
    screenshot_urls = dashboard_screenshot_urls(output, screenshot_dir, trade_details)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        render_zero_dte_dashboard_html(
            dashboard,
            trade_details,
            transaction_start,
            screenshot_urls,
            performance_trades,
        ),
        encoding="utf-8",
    )
    return output


def write_index_zero_dte_dashboard(
    output: Path,
    transactions_cache: Path | None = DEFAULT_INDEX_0DTE_TRANSACTION_CACHE_PATH,
    screenshot_dir: Path = DEFAULT_INDEX_0DTE_SCREENSHOT_DIR,
) -> Path:
    month_start = date.today().replace(day=1)
    trades = journal_db.list_trades({"limit": 100000}, DB_PATH)
    dashboard = build_zero_dte_calendar(trades, month_start, "INDEX")
    performance_trades = zero_dte_dashboard_trades(trades, "INDEX")
    transaction_start, trade_details = (
        load_dashboard_trade_detail_cache(transactions_cache) if transactions_cache else (None, [])
    )
    trade_details = refresh_dashboard_trade_detail_pnl(trade_details, trades)
    screenshot_urls = dashboard_screenshot_urls(output, screenshot_dir, trade_details)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        render_zero_dte_dashboard_html(
            dashboard,
            trade_details,
            transaction_start,
            screenshot_urls,
            performance_trades,
        ),
        encoding="utf-8",
    )
    return output


def resolve_dashboard_host(requested_host: str) -> tuple[str, str]:
    if requested_host != "tailscale":
        scope = "localhost only" if requested_host in {"127.0.0.1", "localhost"} else f"bound to {requested_host}"
        return requested_host, f"Network scope: {scope}."
    tailscale = shutil.which("tailscale")
    if tailscale:
        try:
            result = subprocess.run(
                [tailscale, "ip", "-4"],
                capture_output=True,
                check=True,
                text=True,
                timeout=3,
            )
            address = next((line.strip() for line in result.stdout.splitlines() if line.strip()), "")
            if address:
                return address, "Network scope: Tailnet devices only."
        except (OSError, subprocess.SubprocessError):
            pass
    return "127.0.0.1", "Tailscale address unavailable; using localhost only."


@contextlib.contextmanager
def dashboard_sync_lock() -> Any:
    """Coordinate served-dashboard syncs without locking legacy repo-local data."""
    if PRIVATE_DATA_ROOT.resolve() == PROJECT_ROOT.resolve():
        yield True
        return
    PRIVATE_DATA_ROOT.mkdir(parents=True, exist_ok=True)
    lock_path = PRIVATE_DATA_ROOT / DASHBOARD_SYNC_LOCK_FILENAME
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def run_dashboard_sync(args: argparse.Namespace) -> DashboardSyncResult:
    """Run one dashboard sync, returning a browser-safe outcome."""
    with dashboard_sync_lock() as acquired:
        if not acquired:
            return DashboardSyncResult("error", "Another dashboard sync is already running.")
        outcome = asyncio.run(sync_journal(args))
        return DashboardSyncResult(outcome.status, outcome.message)


def show_zero_dte_dashboard(args: argparse.Namespace) -> None:
    try:
        output = write_zero_dte_dashboard(args)
    except ValueError as exc:
        console.print(Panel(str(exc), title="Dashboard Error", border_style="red", box=box.ROUNDED))
        return
    path = output.resolve()
    if getattr(args, "serve", False):
        screenshot_dir = Path(getattr(args, "screenshot_dir", DEFAULT_INDEX_0DTE_SCREENSHOT_DIR)).resolve()
        port = int(getattr(args, "port", 8765))
        host, host_status = resolve_dashboard_host(getattr(args, "host", "127.0.0.1"))
        url = f"http://{host}:{port}/"

        def render_requested_month(month_value: str) -> str:
            parse_dashboard_month(month_value)
            month_args = argparse.Namespace(**vars(args))
            month_args.month = month_value
            month_output = write_zero_dte_dashboard(month_args)
            return month_output.read_text(encoding="utf-8")

        sync_dashboard = None
        if bool(getattr(args, "dashboard_sync_enabled", False)):
            sync_args = argparse.Namespace(**vars(args))

            sync_dashboard = lambda: run_dashboard_sync(sync_args)

        try:
            server_kwargs: dict[str, Any] = {"host": host}
            if sync_dashboard is not None:
                server_kwargs["sync_dashboard"] = sync_dashboard
            server = create_dashboard_server(path, screenshot_dir, port, render_requested_month, **server_kwargs)
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                message = (
                    f"Port {port} is already in use, usually by an earlier dashboard server.\n"
                    "Stop the earlier terminal with Ctrl+C, or restart with a different port such as --port 8766."
                )
            else:
                message = f"Dashboard server could not start: {exc}"
            console.print(Panel(message, title="Dashboard Server Error", border_style="red", box=box.ROUNDED))
            return
        if args.open:
            webbrowser.open(url)
        console.print(
            Panel(
                f"Dashboard available at {url}\n{host_status}\nScreenshots saved to {screenshot_dir}\nPress Ctrl+C to stop.",
                title=INDEX_0DTE_DASHBOARD_TITLE,
                border_style="cyan",
                box=box.ROUNDED,
            )
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            console.print("Dashboard server stopped.")
        finally:
            server.server_close()
        return
    if args.open:
        webbrowser.open(path.as_uri())
    console.print(Panel(f"Dashboard written to {path}", title=INDEX_0DTE_DASHBOARD_TITLE, border_style="cyan", box=box.ROUNDED))


def journal_filters(args: argparse.Namespace) -> dict[str, Any]:
    status = None
    if args.open:
        status = "OPEN"
    if args.closed:
        status = "CLOSED"
    return {
        "status": status,
        "symbol": args.symbol,
        "strategy": args.strategy,
        "days": args.days,
        "limit": args.limit,
        "only_winners": args.only_winners,
        "only_losers": args.only_losers,
    }


async def show_journal(args: argparse.Namespace) -> None:
    trades = journal_db.list_trades(journal_filters(args), DB_PATH)
    all_trades = journal_db.list_trades({"limit": 100000}, DB_PATH)
    if machine_output(args):
        payload, text = journal_machine_response(trades, "journal", int(getattr(args, "max_candidates", 3) or 3))
        emit_response(args, payload, text)
        return
    summary = stat_block(all_trades)
    live_rows: dict[str, JournalLivePnl] = {}
    if any(trade.status == "OPEN" for trade in trades):
        try:
            live_rows = await live_journal_rows(args, trades)
        except Exception as exc:
            console.print(Panel(f"Live P/L unavailable: {type(exc).__name__}", border_style="yellow", box=box.ROUNDED))
    console.print(
        Panel(
            f"OPEN {summary.open_trades} | ADJUSTED {summary.adjusted_trades} | CLOSED {summary.closed_trades} | "
            f"WIN RATE {format_percent(summary.win_rate)} | REALISED {format_money(summary.total_realised_pnl)}",
            title="Journal",
            border_style="cyan",
            box=box.ROUNDED,
        )
    )
    table = Table(title="Recent Trades", box=box.SIMPLE_HEAVY, expand=True)
    table.add_column("Symbol", style="bold", no_wrap=True)
    if getattr(args, "show_ids", False):
        table.add_column("Trade ID", overflow="fold")
    table.add_column("Strategy", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Entry")
    table.add_column("Current")
    table.add_column("Exit")
    table.add_column("P/L", justify="right")
    table.add_column("Risk", justify="right", no_wrap=True)
    for trade in trades:
        row = [
            trade.symbol,
        ]
        if getattr(args, "show_ids", False):
            row.append(trade.trade_id)
        row.extend(
            [
                trade.strategy_type,
                Text(trade.status, style="green" if trade.status == "OPEN" else "dim"),
                journal_entry_text(trade),
                journal_current_text(trade),
                journal_exit_text(trade),
                journal_live_pnl_text(trade, live_rows),
                journal_risk_text(trade),
            ]
        )
        table.add_row(*row)
    console.print(table)
    if args.debug_live_pnl and live_rows:
        lines: list[str] = []
        for row in live_rows.values():
            lines.extend(row.debug_lines)
            lines.append("")
        console.print(Panel("\n".join(lines).strip(), title="Live P/L Debug", border_style="blue", box=box.ROUNDED))


def add_stats_rows(table: Table, grouped: dict[str, Any]) -> None:
    for label, block in grouped.items():
        table.add_row(
            label,
            str(block.trades),
            format_percent(block.win_rate),
            format_money(block.expectancy),
            f"{block.average_hold_days:.1f}d" if block.average_hold_days is not None else "UNKNOWN",
            format_percent(block.average_premium_capture) if block.average_premium_capture is not None else "n/a",
            format_percent(block.average_return_on_debit) if block.average_return_on_debit is not None else "n/a",
        )


def show_stats(args: argparse.Namespace) -> None:
    trades = journal_db.list_trades(
        {
            "symbol": args.symbol,
            "strategy": args.strategy,
            "days": args.days,
            "limit": 100000,
        },
        DB_PATH,
    )
    if machine_output(args):
        payload, text = stats_machine_response(trades)
        emit_response(args, payload, text)
        return
    overall = stat_block(trades)
    console.print(Panel("Statistics", border_style="cyan", box=box.ROUNDED))
    overall_table = Table(title="Overall", box=box.SIMPLE_HEAVY)
    overall_table.add_column("Metric")
    overall_table.add_column("Value", justify="right")
    overall_table.add_row("Trades", str(overall.trades))
    overall_table.add_row("Open Trades", str(overall.open_trades))
    overall_table.add_row("Closed Trades", str(overall.closed_trades))
    overall_table.add_row("Win Rate", format_percent(overall.win_rate))
    overall_table.add_row("Expectancy", f"{format_money(overall.expectancy)}/trade")
    overall_table.add_row("Realised P/L", format_money(overall.total_realised_pnl))
    overall_table.add_row("Avg P/L", format_money(overall.average_pnl))
    overall_table.add_row("Avg Winner", format_money(overall.average_winner))
    overall_table.add_row("Avg Loser", format_money(overall.average_loser))
    overall_table.add_row("Largest Winner", format_money(overall.largest_winner))
    overall_table.add_row("Largest Loser", format_money(overall.largest_loser))
    overall_table.add_row("Avg Hold", f"{overall.average_hold_days:.1f}d" if overall.average_hold_days is not None else "UNKNOWN")
    overall_table.add_row("Avg Premium Capture", format_percent(overall.average_premium_capture) if overall.average_premium_capture is not None else "n/a")
    overall_table.add_row("Avg Return on Debit", format_percent(overall.average_return_on_debit) if overall.average_return_on_debit is not None else "n/a")
    console.print(overall_table)

    for title, key in [("By Strategy", "strategy"), ("By Symbol", "symbol"), ("By DTE", "dte")]:
        table = Table(title=title, box=box.SIMPLE_HEAVY)
        table.add_column("Group")
        table.add_column("Trades", justify="right")
        table.add_column("Win Rate", justify="right")
        table.add_column("Expectancy", justify="right")
        table.add_column("Avg Hold", justify="right")
        table.add_column("Premium Capture", justify="right")
        table.add_column("Return on Debit", justify="right")
        add_stats_rows(table, group_stats(trades, key))
        console.print(table)

    best, worst = best_worst_setup(trades)
    console.print(Panel(f"Best performing setup:\n{best}\n\nWorst performing setup:\n{worst}", title="Review", border_style="blue", box=box.ROUNDED))


async def monitor(args: argparse.Namespace) -> None:
    settings = Settings.from_env()
    session = make_session(settings)
    source_account = args.account or settings.account_number
    try:
        state, strategies, quotes, greeks, underlying_prices = await live_open_strategy_context(
            session, settings, args.account, args.quote_timeout
        )
    except Exception as exc:
        message = f"Position lookup failed: {type(exc).__name__}: {exc}" if args.debug else f"Position lookup failed: {type(exc).__name__}"
        if args.no_rich:
            print(message)
        else:
            console.print(Panel(message, border_style="red", box=box.ROUNDED))
        return
    rows = [
        monitor_row(strategy, quotes, greeks, underlying_prices, date.today(), args.proximity_pct)
        for strategy in strategies
    ]
    lifecycle_trades = journal_db.open_trades(source_account, DB_PATH)
    adjusted_by_key = {
        (trade.symbol.upper(), trade.expiration): len(journal_db.list_trade_events(trade.trade_id, DB_PATH))
        for trade in lifecycle_trades
        if trade.status == "ADJUSTED"
    }
    rows = [
        row.model_copy(
            update={
                "strategy": f"{row.strategy} ADJUSTED",
                "details": row.details + [f"adjusted {adjusted_by_key[(row.symbol.upper(), row.expiration.isoformat())]} time(s)"],
            }
        )
        if (row.symbol.upper(), row.expiration.isoformat()) in adjusted_by_key
        else row
        for row in rows
    ]
    rows = sorted(rows, key=lambda row: (monitor_result_rank(row.status), row.expiration, row.symbol))
    if getattr(args, "alert_telegram", False):
        try:
            sent = send_trade_alerts([_alert_row_dict(strategy, row) for strategy, row in zip(strategies, rows)])
            if args.debug and sent:
                if args.no_rich:
                    print(f"Telegram alerts sent: {len(sent)}")
                else:
                    console.print(f"[green]Telegram alerts sent: {len(sent)}[/green]")
        except TelegramConfigError as exc:
            message = f"Telegram alerting not configured: {exc}"
            if args.no_rich:
                print(message)
            else:
                console.print(Panel(message, border_style="yellow", box=box.ROUNDED))
        except Exception as exc:
            message = f"Telegram alert failed: {type(exc).__name__}: {exc}" if args.debug else f"Telegram alert failed: {type(exc).__name__}"
            if args.no_rich:
                print(message)
            else:
                console.print(Panel(message, border_style="red", box=box.ROUNDED))
    if machine_output(args):
        payload, text = monitor_machine_response(rows, state, settings, int(getattr(args, "max_candidates", 3) or 3))
        emit_response(args, payload, text)
        return
    if args.no_rich:
        print_monitor_plain(rows, state, settings, args.include_legs, args.only_alerts)
    else:
        print_monitor_rich(rows, state, settings, args.include_legs, args.only_alerts)
    if args.debug_live_pnl:
        source_account = args.account or settings.account_number
        open_trades = {
            trade.trade_id: trade
            for trade in journal_db.list_trades({"status": "OPEN", "limit": 100000}, DB_PATH)
        }
        journal_estimates: dict[str, JournalLivePnl] = {}
        for strategy in strategies:
            trade_id = journal_trade_id(strategy, source_account)
            trade = open_trades.get(trade_id)
            if trade:
                journal_estimates[trade_id] = journal_live_pnl_for_strategy(trade, strategy, quotes, source_account)
        debug = monitor_live_pnl_debug(strategies, quotes, source_account, journal_estimates)
        if args.no_rich:
            print("\nLive P/L Debug")
            print(debug)
        else:
            console.print(Panel(debug or "No open option strategies.", title="Live P/L Debug", border_style="blue", box=box.ROUNDED))


async def alert_monitor(args: argparse.Namespace) -> None:
    settings = Settings.from_env()
    session = make_session(settings)
    source_account = args.account or settings.account_number
    try:
        state, strategies, quotes, greeks, underlying_prices = await live_open_strategy_context(
            session, settings, args.account, args.quote_timeout
        )
    except Exception as exc:
        message = f"Position lookup failed: {type(exc).__name__}: {exc}" if args.debug else f"Position lookup failed: {type(exc).__name__}"
        emit_response(args, {"error": message}, message)
        return
    rows = [
        monitor_row(strategy, quotes, greeks, underlying_prices, date.today(), args.proximity_pct)
        for strategy in strategies
    ]
    rows = sorted(rows, key=lambda row: (monitor_result_rank(row.status), row.expiration, row.symbol))
    alert_rows: list[dict[str, Any]] = []
    for strategy, row in zip(strategies, rows):
        data = _alert_row_dict(strategy, row)
        natural_pnl = strategy_live_pnl_natural(strategy, quotes)
        natural_pnl_pct = strategy_pnl_pct_natural(strategy, quotes)
        if natural_pnl is not None:
            data["pnl"] = natural_pnl
        if natural_pnl_pct is not None:
            data["pnl_pct"] = natural_pnl_pct
        alert_rows.append(data)
    try:
        sent = send_trade_alerts(alert_rows)
    except TelegramConfigError as exc:
        message = f"Telegram alerting not configured: {exc}"
        emit_response(args, {"error": message}, message)
        return
    except Exception as exc:
        message = f"Telegram alert failed: {type(exc).__name__}: {exc}" if args.debug else f"Telegram alert failed: {type(exc).__name__}"
        emit_response(args, {"error": message}, message)
        return

    payload = {
        "account": source_account,
        "positions_checked": len(rows),
        "alerts_sent": len(sent),
        "alerts": [
            {
                "symbol": row.get("symbol"),
                "strategy": row.get("strategy"),
                "expiration": row.get("expiration"),
                "pnl": row.get("pnl"),
                "pnl_pct": row.get("pnl_pct"),
                "type": alert_type,
            }
            for row, alert_type in sent
        ],
    }
    text_lines = [f"Alert check complete for {source_account or 'account'}", f"Positions checked: {len(rows)}", f"Alerts sent: {len(sent)}"]
    if sent:
        text_lines.append("Triggered alerts:")
        for row, alert_type in sent:
            pct = row.get("pnl_pct")
            pct_text = f"{pct * 100:.0f}%" if isinstance(pct, (int, float)) else "n/a"
            text_lines.append(f"  {alert_type}: {row.get('symbol')} {row.get('strategy')} ({pct_text})")
    emit_response(args, payload, "\n".join(text_lines))


async def auth_check() -> None:
    settings = Settings.from_env()
    session = make_session(settings)
    net_liq = await get_net_liq(session, settings, None)
    print(f"Authenticated. Net liq source value: ${net_liq:,.0f}")


def parse_cli_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected date in YYYY-MM-DD format") from exc


async def history_import(args: argparse.Namespace) -> None:
    settings = Settings.from_env()
    session = make_session(settings)
    account = await get_account(session, settings, args.account)
    source_account = str(getattr(account, "account_number", None) or settings.account_number or args.account or "")
    if not account or not source_account:
        console.print(Panel("History import failed: no account found.", border_style="red", box=box.ROUNDED))
        return
    if args.end_date < args.start_date:
        console.print(Panel("History import failed: --end-date must be on or after --start-date.", border_style="red", box=box.ROUNDED))
        return

    fetched = 0
    inserted = 0
    skipped = 0
    errors = 0
    records: list[dict[str, Any]] = []
    try:
        records = await fetch_account_history(session, account, args.start_date, args.end_date, args.limit)
        fetched = len(records)
    except Exception as exc:
        errors += 1
        if args.debug:
            console.print(f"[yellow]History fetch failed: {type(exc).__name__}: {exc}[/yellow]")

    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if not args.dry_run and not errors:
        for record in records:
            raw_payload = record.get("raw")
            if not isinstance(raw_payload, dict):
                errors += 1
                if args.debug:
                    console.print("[yellow]Skipped non-dict history payload.[/yellow]")
                continue
            try:
                result = journal_db.upsert_raw_account_transaction(
                    source_account=source_account,
                    source_type="account_history",
                    external_id=raw_history_external_id(raw_payload),
                    transaction_time=raw_history_transaction_time(raw_payload),
                    import_start_date=args.start_date.isoformat(),
                    import_end_date=args.end_date.isoformat(),
                    page_offset=str(record["page_offset"]) if record.get("page_offset") is not None else None,
                    fetched_at=fetched_at,
                    raw_payload=raw_payload,
                    path=DB_PATH,
                )
            except Exception as exc:
                errors += 1
                if args.debug:
                    console.print(f"[yellow]Raw transaction store failed: {type(exc).__name__}: {exc}[/yellow]")
                continue
            if result == "inserted":
                inserted += 1
            else:
                skipped += 1

    print("History import")
    print(f"Account: {source_account}")
    print(f"Range: {args.start_date.isoformat()} -> {args.end_date.isoformat()}")
    print(f"Fetched: {fetched}")
    print(f"Inserted: {inserted}")
    print(f"Skipped existing: {skipped}")
    print(f"Errors: {errors}")
    print("No journal rows were changed.")


def show_history_raw(args: argparse.Namespace) -> None:
    rows = journal_db.list_raw_account_transactions(
        {
            "account": args.account,
            "status": args.status,
            "limit": args.limit,
        },
        DB_PATH,
    )
    console.print(Panel(f"Rows: {len(rows)}\nNo journal rows were changed.", title="History Raw", border_style="cyan", box=box.ROUNDED))
    table = Table(title="Raw Account Transactions", box=box.SIMPLE_HEAVY)
    table.add_column("ID", justify="right")
    table.add_column("Account")
    table.add_column("Source")
    table.add_column("Time")
    table.add_column("Status")
    table.add_column("Hash")
    table.add_column("External ID")
    for row in rows:
        table.add_row(
            str(row.raw_id or ""),
            row.source_account,
            row.source_type,
            row.transaction_time or "",
            row.normalization_status,
            row.raw_hash[:12],
            row.external_id or "",
        )
    console.print(table)
    if args.debug and rows:
        console.print(Panel("\n".join(f"{row.raw_id}: {row.raw_json}" for row in rows), title="Raw JSON", border_style="blue", box=box.ROUNDED))


def history_normalize(args: argparse.Namespace) -> None:
    default_batch = not getattr(args, "all", False) and args.limit is None
    limit = None if getattr(args, "all", False) else args.limit if args.limit is not None else DEFAULT_HISTORY_NORMALIZE_LIMIT
    raw_rows = journal_db.list_raw_account_transactions(
        {
            "account": args.account,
            "status": "RAW",
            "limit": limit,
        },
        DB_PATH,
    )
    counts: Counter[str] = Counter()
    skipped = 0
    errors = 0
    debug_lines: list[str] = []
    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for raw in raw_rows:
        try:
            candidate = normalize_raw_account_transaction(raw, created_at=created_at)
            result = journal_db.upsert_normalized_history_fill(candidate, DB_PATH)
        except Exception as exc:
            errors += 1
            if args.debug:
                debug_lines.append(f"raw_id {raw.raw_id}: {type(exc).__name__}: {exc}")
            continue
        if result == "inserted":
            counts[candidate.normalization_status] += 1
            if args.debug and candidate.normalization_status != NORMALIZED:
                debug_lines.append(
                    f"raw_id {raw.raw_id}: {candidate.normalization_status} - {candidate.normalization_reason}"
                )
        else:
            skipped += 1

    print("History normalize")
    if getattr(args, "all", False):
        print("Batch: all RAW rows")
    elif default_batch:
        print(f"Batch limit: {limit} (default; use --all for every RAW row)")
    else:
        print(f"Batch limit: {limit}")
    print(f"Read raw rows: {len(raw_rows)}")
    print(f"Normalized: {counts[NORMALIZED]}")
    print(f"Unsupported instrument: {counts[UNSUPPORTED_INSTRUMENT]}")
    print(f"Non-trade: {counts[NON_TRADE]}")
    print(f"Unparseable: {counts[UNPARSEABLE_SYMBOL]}")
    print(f"Missing fields: {counts[MISSING_REQUIRED_FIELD]}")
    print(f"Skipped existing: {skipped}")
    print(f"Errors: {errors}")
    print("No journal rows were changed.")
    if args.debug and debug_lines:
        console.print(
            Panel(
                "\n".join(debug_lines[:200]),
                title="History Normalize Debug",
                border_style="blue",
                box=box.ROUNDED,
            )
        )


def format_history_fill_number(value: float | None) -> str:
    if value is None:
        return ""
    return f"{value:g}"


def show_history_fills(args: argparse.Namespace) -> None:
    rows = journal_db.list_normalized_history_fills(
        {
            "account": args.account,
            "status": args.status,
            "limit": args.limit,
        },
        DB_PATH,
    )
    console.print(Panel(f"Rows: {len(rows)}\nNo journal rows were changed.", title="History Fills", border_style="cyan", box=box.ROUNDED))
    table = Table(title="Normalized History Fills", box=box.SIMPLE_HEAVY)
    table.add_column("fill_id", justify="right")
    table.add_column("raw_id", justify="right")
    table.add_column("account")
    table.add_column("executed_at")
    table.add_column("status")
    table.add_column("underlying")
    table.add_column("expiry")
    table.add_column("strike", justify="right")
    table.add_column("type")
    table.add_column("side")
    table.add_column("open_close")
    table.add_column("order_id")
    for row in rows:
        table.add_row(
            str(row.fill_id or ""),
            str(row.raw_id),
            row.source_account,
            row.executed_at or row.transaction_date or "",
            row.normalization_status,
            row.underlying_symbol or "",
            row.expiration or "",
            format_history_fill_number(row.strike),
            row.option_type or "",
            row.side or "",
            row.open_close or "",
            row.order_id or "",
        )
    console.print(table)
    if args.debug and rows:
        lines = [
            f"{row.fill_id}: raw_id {row.raw_id} {row.normalization_status} {row.normalization_reason}".rstrip()
            for row in rows
            if row.normalization_reason
        ]
        if lines:
            console.print(Panel("\n".join(lines), title="Normalization Reasons", border_style="blue", box=box.ROUNDED))


def format_history_cashflow(value: float | None) -> str:
    return "" if value is None else format_money(value)


def normalize_history_preview_filter(value: str | None) -> str:
    return " ".join(str(value or "").strip().lower().replace("_", " ").replace("-", " ").split())


def filter_history_lifecycle_previews(previews: list[Any], args: argparse.Namespace) -> list[Any]:
    displayed = previews
    if getattr(args, "underlying", None):
        wanted = str(args.underlying).strip().upper()
        displayed = [preview for preview in displayed if str(preview.underlying_symbol or "").upper() == wanted]
    if getattr(args, "confidence", None):
        displayed = [preview for preview in displayed if preview.confidence == args.confidence]
    if getattr(args, "strategy", None):
        wanted_strategy = normalize_history_preview_filter(args.strategy)
        displayed = [
            preview
            for preview in displayed
            if normalize_history_preview_filter(preview.strategy_preview) == wanted_strategy
        ]
    if getattr(args, "order_id", None):
        wanted_order = str(args.order_id).strip()
        displayed = [preview for preview in displayed if str(preview.order_id or "") == wanted_order]
    if getattr(args, "limit", None) is not None:
        displayed = displayed[: args.limit]
    return displayed


def history_lifecycle_preview_detail(preview: Any) -> str:
    lines = [
        f"Preview ID: {preview.preview_id}",
        f"Order: {preview.order_id or 'UNKNOWN'}",
        f"Executed at: {preview.executed_at or 'UNKNOWN'}",
        f"Underlying: {preview.underlying_symbol or 'UNKNOWN'}",
        f"Expiration: {preview.expiration or 'UNKNOWN'}",
        f"Opened/closed: {preview.opened_or_closed}",
        f"Leg count: {preview.leg_count}",
        f"Confidence: {preview.confidence}",
        f"Reason: {preview.reason}",
        "",
        "Legs:",
        *[f"- {summary}" for summary in preview.leg_summaries],
        "",
        f"Gross cashflow: {format_history_cashflow(preview.gross_cashflow) or 'UNKNOWN'}",
        f"Net cashflow: {format_history_cashflow(preview.net_cashflow) or 'UNKNOWN'}",
        "No journal rows were changed.",
    ]
    return "\n".join(lines)


def history_lifecycles_preview(args: argparse.Namespace) -> None:
    fills = journal_db.list_normalized_history_fills(
        {
            "status": NORMALIZED,
            "limit": None,
        },
        DB_PATH,
    )
    previews = build_history_lifecycle_previews(fills)

    displayed = filter_history_lifecycle_previews(previews, args)

    console.print(
        Panel(
            "\n".join(
                [
                    f"Normalized fill rows read: {len(fills)}",
                    f"Order groups built: {len(previews)}",
                    f"Displayed: {len(displayed)}",
                    "No journal rows were changed.",
                ]
            ),
            title="History Lifecycles Preview",
            border_style="cyan",
            box=box.ROUNDED,
        )
    )
    table = Table(title="Historical Lifecycle Preview", box=box.SIMPLE_HEAVY)
    table.add_column("preview_id", justify="right")
    table.add_column("account")
    table.add_column("opened_or_closed")
    table.add_column("executed_at")
    table.add_column("underlying")
    table.add_column("expiration")
    table.add_column("strategy_preview")
    table.add_column("legs")
    table.add_column("leg_count", justify="right")
    table.add_column("order_id")
    table.add_column("gross_cashflow", justify="right")
    table.add_column("net_cashflow", justify="right")
    table.add_column("confidence")
    table.add_column("reason")
    for preview in displayed:
        table.add_row(
            str(preview.preview_id),
            preview.source_account,
            preview.opened_or_closed,
            preview.executed_at or "",
            preview.underlying_symbol or "",
            preview.expiration or "",
            preview.strategy_preview,
            preview.legs,
            str(preview.leg_count),
            preview.order_id or "",
            format_history_cashflow(preview.gross_cashflow),
            format_history_cashflow(preview.net_cashflow),
            preview.confidence,
            preview.reason,
        )
    console.print(table)
    detailed = [
        preview
        for preview in displayed
        if getattr(args, "order_id", None) or (getattr(args, "debug", False) and preview.confidence == "LOW")
    ]
    if detailed:
        console.print("\n\n".join(history_lifecycle_preview_detail(preview) for preview in detailed))
    if args.debug:
        strategy_counts = Counter(preview.strategy_preview for preview in displayed)
        confidence_counts = Counter(preview.confidence for preview in displayed)
        strategy_lines = [f"{name}: {count}" for name, count in sorted(strategy_counts.items())]
        confidence_lines = [f"{name}: {confidence_counts.get(name, 0)}" for name in ("HIGH", "MEDIUM", "LOW")]
        low_lines = [
            (
                f"{preview.preview_id}: {preview.strategy_preview} {preview.order_id or ''} "
                f"{preview.opened_or_closed} {preview.leg_count} legs - {preview.reason}"
            )
            for preview in displayed
            if preview.confidence == "LOW"
        ]
        sections = [
            "Groups by strategy_preview:",
            *(strategy_lines or ["none"]),
            "",
            "Groups by confidence:",
            *confidence_lines,
        ]
        if low_lines:
            sections.extend(["", "LOW confidence reasons:", *low_lines[:200]])
        console.print(
            Panel(
                "\n".join(sections),
                title="History Lifecycles Debug",
                border_style="blue",
                box=box.ROUNDED,
            )
        )


def filter_history_lifecycle_match_rows(rows: list[Any], args: argparse.Namespace) -> list[Any]:
    displayed = rows
    if getattr(args, "underlying", None):
        wanted = str(args.underlying).strip().upper()
        displayed = [row for row in displayed if str(row.underlying or "").upper() == wanted]
    if getattr(args, "strategy", None):
        wanted_strategy = normalize_history_preview_filter(args.strategy)
        displayed = [row for row in displayed if normalize_history_preview_filter(row.strategy) == wanted_strategy]
    if getattr(args, "status", None):
        wanted_status = normalize_match_status_filter(args.status)
        displayed = [row for row in displayed if row.status == wanted_status]
    if getattr(args, "confidence", None):
        displayed = [row for row in displayed if row.confidence == args.confidence]
    if getattr(args, "order_id", None):
        wanted_order = str(args.order_id).strip()
        displayed = [
            row
            for row in displayed
            if str(row.open_order_id or "") == wanted_order or str(row.close_order_id or "") == wanted_order
        ]
    if getattr(args, "limit", None) is not None:
        displayed = displayed[: args.limit]
    return displayed


def history_lifecycle_match_detail(row: Any) -> str:
    lines = [
        f"Match ID: {row.match_id}",
        f"Open order: {row.open_order_id or 'UNKNOWN'}",
        f"Close order: {row.close_order_id or 'UNKNOWN'}",
        f"Open time: {row.open_time or 'UNKNOWN'}",
        f"Close time: {row.close_time or 'UNKNOWN'}",
        f"Underlying: {row.underlying or 'UNKNOWN'}",
        f"Expiration: {row.expiration or 'UNKNOWN'}",
        f"Strategy: {row.strategy}",
        f"Status: {row.status}",
        f"Confidence: {row.confidence}",
        f"Reason: {row.reason}",
        "",
        "Legs:",
        *([f"- {summary}" for summary in row.leg_summaries] if row.leg_summaries else ["- UNKNOWN"]),
        "",
        f"Open cashflow: {format_history_cashflow(row.open_cashflow) or 'UNKNOWN'}",
        f"Close cashflow: {format_history_cashflow(row.close_cashflow) or 'UNKNOWN'}",
        f"Audit net cashflow: {format_history_cashflow(row.audit_net_cashflow) or 'UNKNOWN'}",
        "No journal rows were changed.",
    ]
    return "\n".join(lines)


def history_lifecycle_matches_debug_lines(summary: Any, displayed_count: int) -> list[str]:
    lines = [
        f"Preview groups read: {summary.preview_groups_read}",
        f"Clean OPEN groups: {summary.clean_open_groups}",
        f"Clean CLOSE groups: {summary.clean_close_groups}",
        f"MATCHED lifecycles: {summary.matched_lifecycles}",
        f"Unmatched opens: {summary.unmatched_opens}",
        f"Unmatched closes: {summary.unmatched_closes}",
        f"Possible adjustments: {summary.possible_adjustments}",
        f"Ambiguous groups: {summary.ambiguous_groups}",
        f"Ignored low confidence: {summary.ignored_low_confidence}",
        "",
        "Rows by status:",
        f"{MATCHED}: {summary.matched_lifecycles}",
        f"{OPEN_UNMATCHED}: {summary.unmatched_opens}",
        f"{CLOSE_UNMATCHED}: {summary.unmatched_closes}",
        f"{POSSIBLE_ADJUSTMENT}: {summary.possible_adjustments}",
        f"{AMBIGUOUS}: {summary.ambiguous_groups}",
        f"{IGNORED_LOW_CONFIDENCE}: {summary.ignored_low_confidence}",
        "",
        f"Displayed audit rows: {displayed_count}",
    ]
    if summary.low_confidence_reasons:
        lines.extend(["", "Low confidence reasons:", *summary.low_confidence_reasons[:200]])
    return lines


def history_lifecycle_matches_preview(args: argparse.Namespace) -> None:
    fills = journal_db.list_normalized_history_fills(
        {
            "status": NORMALIZED,
            "limit": None,
        },
        DB_PATH,
    )
    previews = build_history_lifecycle_previews(fills)
    audit = build_history_lifecycle_match_audit(previews)
    displayed = filter_history_lifecycle_match_rows(audit.rows, args)

    console.print(
        Panel(
            "\n".join(
                [
                    f"Normalized fill rows read: {len(fills)}",
                    f"Preview groups read: {audit.summary.preview_groups_read}",
                    f"Audit rows built: {len(audit.rows)}",
                    f"Displayed: {len(displayed)}",
                    "No journal rows were changed.",
                ]
            ),
            title="History Lifecycle Matches Preview",
            border_style="cyan",
            box=box.ROUNDED,
        )
    )
    table = Table(title="Historical Lifecycle Match Audit", box=box.SIMPLE_HEAVY)
    table.add_column("match_id", justify="right")
    table.add_column("account")
    table.add_column("underlying")
    table.add_column("expiration")
    table.add_column("strategy")
    table.add_column("status")
    table.add_column("open_time")
    table.add_column("close_time")
    table.add_column("open_order_id")
    table.add_column("close_order_id")
    table.add_column("open_cashflow", justify="right")
    table.add_column("close_cashflow", justify="right")
    table.add_column("audit_net_cashflow", justify="right")
    table.add_column("confidence")
    table.add_column("reason")
    for row in displayed:
        table.add_row(
            str(row.match_id),
            row.account,
            row.underlying or "",
            row.expiration or "",
            row.strategy,
            row.status,
            row.open_time or "",
            row.close_time or "",
            row.open_order_id or "",
            row.close_order_id or "",
            format_history_cashflow(row.open_cashflow),
            format_history_cashflow(row.close_cashflow),
            format_history_cashflow(row.audit_net_cashflow),
            row.confidence,
            row.reason,
        )
    console.print(table)
    detailed_rows = [
        history_lifecycle_match_detail(row)
        for row in displayed
        if getattr(args, "order_id", None) or (row.status == POSSIBLE_ADJUSTMENT and row.leg_summaries)
    ]
    if detailed_rows:
        console.print("\n\n".join(detailed_rows))
    if args.debug:
        console.print(
            Panel(
                "\n".join(history_lifecycle_matches_debug_lines(audit.summary, len(displayed))),
                title="History Lifecycle Matches Debug",
                border_style="blue",
                box=box.ROUNDED,
            )
        )


def filter_history_journal_audit_rows(rows: list[Any], args: argparse.Namespace) -> list[Any]:
    displayed = rows
    if getattr(args, "underlying", None):
        wanted = str(args.underlying).strip().upper()
        displayed = [row for row in displayed if str(row.underlying or "").upper() == wanted]
    if getattr(args, "strategy", None):
        wanted_strategy = normalize_history_preview_filter(args.strategy)
        displayed = [
            row
            for row in displayed
            if normalize_history_preview_filter(row.history_strategy) == wanted_strategy
            or normalize_history_preview_filter(row.journal_strategy) == wanted_strategy
        ]
    if getattr(args, "status", None):
        wanted_status = normalize_history_journal_audit_status(args.status)
        displayed = [row for row in displayed if row.audit_status == wanted_status]
    if getattr(args, "limit", None) is not None:
        displayed = displayed[: args.limit]
    return displayed


def history_journal_audit_debug_lines(summary: Any, displayed_count: int) -> list[str]:
    return [
        f"Historical match rows read: {summary.historical_match_rows_read}",
        f"Journal trades read: {summary.journal_trades_read}",
        f"Matched to journal: {summary.matched_to_journal}",
        f"Missing from journal: {summary.missing_from_journal}",
        f"Journal-only: {summary.journal_only}",
        f"Cashflow mismatch: {summary.cashflow_mismatch}",
        f"Strategy mismatch: {summary.strategy_mismatch}",
        f"Status mismatch: {summary.status_mismatch}",
        f"Possible adjustment review: {summary.possible_adjustment_review}",
        f"Low confidence ignored: {summary.low_confidence_ignored}",
        "",
        "Rows by audit status:",
        *[
            f"{status}: {getattr(summary, status.lower(), 0)}"
            for status in AUDIT_STATUS_ORDER
            if hasattr(summary, status.lower())
        ],
        f"Displayed audit rows: {displayed_count}",
        "No journal rows were changed.",
        "No trade events were changed.",
    ]


def history_journal_audit(args: argparse.Namespace) -> None:
    fills = journal_db.list_normalized_history_fills(
        {
            "status": NORMALIZED,
            "limit": None,
        },
        DB_PATH,
    )
    previews = build_history_lifecycle_previews(fills)
    match_audit = build_history_lifecycle_match_audit(previews)
    journal_trades = journal_db.list_trades({"limit": 1_000_000}, DB_PATH)
    audit = build_history_journal_audit(match_audit.rows, journal_trades)
    displayed = filter_history_journal_audit_rows(audit.rows, args)

    console.print(
        Panel(
            "\n".join(
                [
                    f"Historical match rows read: {audit.summary.historical_match_rows_read}",
                    f"Journal trades read: {audit.summary.journal_trades_read}",
                    f"Audit rows built: {len(audit.rows)}",
                    f"Displayed: {len(displayed)}",
                    "No journal rows were changed.",
                    "No trade events were changed.",
                ]
            ),
            title="History Journal Audit",
            border_style="cyan",
            box=box.ROUNDED,
        )
    )
    table = Table(title="Historical Journal Audit", box=box.SIMPLE_HEAVY)
    table.add_column("audit_id", justify="right")
    table.add_column("account")
    table.add_column("underlying")
    table.add_column("expiration")
    table.add_column("history_strategy")
    table.add_column("journal_strategy")
    table.add_column("audit_status")
    table.add_column("history_open_time")
    table.add_column("journal_open_time")
    table.add_column("history_close_time")
    table.add_column("journal_close_time")
    table.add_column("history_open_order")
    table.add_column("history_close_order")
    table.add_column("history_audit_cashflow", justify="right")
    table.add_column("journal_realised_pnl", justify="right")
    table.add_column("confidence")
    table.add_column("reason")
    for row in displayed:
        table.add_row(
            str(row.audit_id),
            row.account or "",
            row.underlying or "",
            row.expiration or "",
            row.history_strategy or "",
            row.journal_strategy or "",
            row.audit_status,
            row.history_open_time or "",
            row.journal_open_time or "",
            row.history_close_time or "",
            row.journal_close_time or "",
            row.history_open_order or "",
            row.history_close_order or "",
            format_history_cashflow(row.history_audit_cashflow),
            format_history_cashflow(row.journal_realised_pnl),
            row.confidence,
            row.reason,
        )
    console.print(table)
    if args.debug:
        console.print(
            Panel(
                "\n".join(history_journal_audit_debug_lines(audit.summary, len(displayed))),
                title="History Journal Audit Debug",
                border_style="blue",
                box=box.ROUNDED,
            )
        )


def filter_history_journal_suggestions(rows: list[Any], args: argparse.Namespace) -> list[Any]:
    displayed = rows
    if getattr(args, "suggestion_id", None):
        wanted_suggestion = normalize_suggestion_id(args.suggestion_id)
        displayed = [
            row
            for row in displayed
            if normalize_suggestion_id(row.suggestion_id) == wanted_suggestion
        ]
    if getattr(args, "action", None):
        wanted_action = normalize_suggestion_action(args.action)
        displayed = [row for row in displayed if row.action == wanted_action]
    if getattr(args, "underlying", None):
        wanted_underlying = str(args.underlying).strip().upper()
        displayed = [row for row in displayed if str(row.underlying or "").upper() == wanted_underlying]
    if getattr(args, "confidence", None):
        displayed = [row for row in displayed if row.confidence == args.confidence]
    if getattr(args, "limit", None) is not None:
        displayed = displayed[: args.limit]
    return displayed


def history_journal_suggestion_short_next_step(row: Any) -> str:
    return {
        "CREATE_CANDIDATE": "Dry-run apply by suggestion ID",
        "REVIEW_EXISTING": "Review existing journal row",
        "REVIEW_ADJUSTMENT": "Review adjustment manually",
        "IGNORE_LOW_CONFIDENCE": "No action recommended",
        "NO_ACTION": "No action",
    }.get(row.action, "Review manually")


def history_journal_suggestion_leg_lines(row: Any) -> list[str]:
    try:
        raw_legs = json.loads(row.history_legs_json or "[]")
    except json.JSONDecodeError:
        raw_legs = []
    lines: list[str] = []
    for raw in raw_legs if isinstance(raw_legs, list) else []:
        try:
            quantity = float(raw.get("quantity"))
            side = "BUY" if quantity > 0 else "SELL"
            strike = float(raw.get("strike"))
            option_type = str(raw.get("option_type") or "").lower()
            lines.append(f"- {side} {strike:g} {option_type} x{abs(quantity):g}")
        except (AttributeError, TypeError, ValueError):
            continue
    return lines or ["- UNKNOWN"]


def history_journal_suggestion_apply_eligibility(
    row: Any,
    journal_trades: list[JournalTrade],
) -> str:
    if duplicate_history_import(row, journal_trades) is not None:
        return "NO — matching historical import already exists in journal"
    plan = build_history_journal_apply_plan(row)
    if plan.trade is not None and plan.refusal_reason is None:
        return "YES — passes current Stage 8 apply guards"
    return f"NO — {plan.refusal_reason or 'candidate could not be converted safely'}"


def history_journal_suggestion_detail_lines(
    row: Any,
    journal_trades: list[JournalTrade],
) -> list[str]:
    return [
        f"Suggestion ID: {row.suggestion_id}",
        f"Action: {row.action}",
        f"Confidence: {row.confidence}",
        f"Account: {row.account or 'UNKNOWN'}",
        f"Underlying: {row.underlying or 'UNKNOWN'}",
        f"Expiration: {row.expiration or 'UNKNOWN'}",
        f"Strategy: {row.strategy or 'UNKNOWN'}",
        f"History open time: {row.history_open_time or 'UNKNOWN'}",
        f"History close time: {row.history_close_time or 'UNKNOWN'}",
        f"History open order: {row.history_open_order or 'UNKNOWN'}",
        f"History close order: {row.history_close_order or 'UNKNOWN'}",
        f"History opening cashflow: {format_history_cashflow(row.history_opening_cashflow) or 'UNKNOWN'}",
        f"History closing cashflow: {format_history_cashflow(row.history_closing_cashflow) or 'UNKNOWN'}",
        f"History audit cashflow: {format_history_cashflow(row.history_audit_cashflow) or 'UNKNOWN'}",
        f"Journal trade ID: {row.journal_trade_id or 'NONE'}",
        f"Journal status: {row.journal_status or 'UNKNOWN'}",
        f"Reason: {row.reason}",
        f"Suggested next step: {row.suggested_next_step}",
        "",
        "Legs:",
        *history_journal_suggestion_leg_lines(row),
        "",
        f"Apply eligible: {history_journal_suggestion_apply_eligibility(row, journal_trades)}",
    ]


def history_journal_repair_preview_debug_lines(summary: Any, displayed_count: int) -> list[str]:
    return [
        f"Repair suggestions read: {summary.suggestions_read}",
        f"CREATE_CANDIDATE: {summary.create_candidate}",
        f"REVIEW_EXISTING: {summary.review_existing}",
        f"REVIEW_ADJUSTMENT: {summary.review_adjustment}",
        f"IGNORE_LOW_CONFIDENCE: {summary.ignore_low_confidence}",
        f"NO_ACTION: {summary.no_action}",
        f"High confidence: {summary.high_confidence}",
        f"Medium confidence: {summary.medium_confidence}",
        f"Low confidence: {summary.low_confidence}",
        f"Displayed suggestions: {displayed_count}",
        "No journal rows were changed.",
        "No trade events were changed.",
        "No repair actions were applied.",
    ]


def current_history_journal_suggestion_preview() -> tuple[Any, list[JournalTrade]]:
    fills = journal_db.list_normalized_history_fills(
        {
            "status": NORMALIZED,
            "limit": None,
        },
        DB_PATH,
    )
    previews = build_history_lifecycle_previews(fills)
    match_audit = build_history_lifecycle_match_audit(previews)
    journal_trades = journal_db.list_trades({"limit": 1_000_000}, DB_PATH)
    journal_audit = build_history_journal_audit(match_audit.rows, journal_trades)
    suggestion_preview = build_history_journal_suggestion_preview(journal_audit.rows)
    return suggestion_preview, journal_trades


def history_journal_repair_preview(args: argparse.Namespace) -> None:
    suggestion_preview, journal_trades = current_history_journal_suggestion_preview()
    displayed = filter_history_journal_suggestions(suggestion_preview.rows, args)
    displayed_actions = Counter(row.action for row in displayed)
    displayed_action_lines = [
        f"{action}: {displayed_actions[action]}"
        for action in SUGGESTION_ACTION_ORDER
        if displayed_actions[action]
    ]

    console.print(
        Panel(
            "\n".join(
                [
                    f"Stage 6 audit findings read: {suggestion_preview.summary.suggestions_read}",
                    f"Suggestions built: {suggestion_preview.summary.suggestions_read}",
                    f"Displayed: {len(displayed)}",
                    *(displayed_action_lines or ["Displayed actions: none"]),
                    "No journal rows were changed.",
                    "No trade events were changed.",
                    "No repair actions were applied.",
                ]
            ),
            title="History Journal Suggestion Preview",
            border_style="cyan",
            box=box.ROUNDED,
        )
    )
    if getattr(args, "suggestion_id", None) and len(displayed) == 1:
        console.print(
            Panel(
                "\n".join(history_journal_suggestion_detail_lines(displayed[0], journal_trades)),
                title="History Journal Suggestion Detail",
                border_style="cyan",
                box=box.ROUNDED,
            )
        )
    else:
        table = Table(title="Historical Journal Suggestions", box=box.SIMPLE_HEAVY)
        table.add_column("suggestion_id")
        table.add_column("action")
        table.add_column("confidence")
        table.add_column("underlying")
        table.add_column("expiration")
        table.add_column("strategy")
        table.add_column("history_audit_cashflow", justify="right")
        table.add_column("journal_status")
        table.add_column("short_next_step")
        for row in displayed:
            table.add_row(
                row.suggestion_id,
                row.action,
                row.confidence,
                row.underlying or "",
                row.expiration or "",
                row.strategy or "",
                format_history_cashflow(row.history_audit_cashflow),
                row.journal_status or "",
                history_journal_suggestion_short_next_step(row),
            )
        console.print(table)
    if args.debug:
        console.print(
            Panel(
                "\n".join(
                    history_journal_repair_preview_debug_lines(
                        suggestion_preview.summary,
                        len(displayed),
                    )
                ),
                title="History Journal Suggestion Debug",
                border_style="blue",
                box=box.ROUNDED,
            )
        )


def history_journal_apply_lines(suggestion: Any, trade: JournalTrade | None = None) -> list[str]:
    lines = [
        f"Suggestion: {suggestion.suggestion_id}",
        f"Action: {suggestion.action}",
        f"Confidence: {suggestion.confidence}",
        f"Underlying: {suggestion.underlying or 'UNKNOWN'}",
        f"Expiration: {suggestion.expiration or 'UNKNOWN'}",
        f"Strategy: {suggestion.strategy or 'UNKNOWN'}",
        f"Open time: {suggestion.history_open_time or 'UNKNOWN'}",
        f"Close time: {suggestion.history_close_time or 'UNKNOWN'}",
        f"Open order: {suggestion.history_open_order or 'UNKNOWN'}",
        f"Close order: {suggestion.history_close_order or 'UNKNOWN'}",
        f"History opening cashflow: {format_history_cashflow(suggestion.history_opening_cashflow) or 'UNKNOWN'}",
        f"History closing cashflow: {format_history_cashflow(suggestion.history_closing_cashflow) or 'UNKNOWN'}",
        f"History audit cashflow: {format_history_cashflow(suggestion.history_audit_cashflow) or 'UNKNOWN'}",
    ]
    if trade:
        lines.extend(
            [
                f"Journal trade ID: {trade.trade_id}",
                f"Journal status: {trade.status}",
                f"Journal strikes: {trade.strikes}",
                "Official realised P/L: UNKNOWN — history audit cashflow is not treated as official realised P/L in Stage 8.",
            ]
        )
    return lines


def history_journal_apply_refused(
    reason: str,
    suggestion: Any | None = None,
    duplicate_check: str | None = None,
) -> None:
    lines = [f"Refused: {reason}"]
    if duplicate_check:
        lines.append(f"Duplicate check: {duplicate_check}")
    if suggestion is not None:
        lines.extend(["", *history_journal_apply_lines(suggestion)])
    lines.extend(
        [
            "",
            "No journal rows were changed.",
            "No trade events were changed.",
        ]
    )
    console.print(
        Panel(
            "\n".join(lines),
            title="History Journal Apply — REFUSED",
            border_style="red",
            box=box.ROUNDED,
        )
    )


def history_journal_apply(args: argparse.Namespace) -> None:
    suggestion_preview, journal_trades = current_history_journal_suggestion_preview()
    suggestion_id = normalize_suggestion_id(args.suggestion_id)
    suggestion = find_suggestion(suggestion_preview.rows, suggestion_id)
    if suggestion is None:
        history_journal_apply_refused(f"suggestion {suggestion_id or args.suggestion_id} does not exist")
        return

    duplicate = duplicate_history_import(suggestion, journal_trades)
    if duplicate is not None:
        history_journal_apply_refused(
            "matching historical import candidate already exists in journal.",
            suggestion,
            "BLOCKED — matching historical import already exists",
        )
        return

    plan = build_history_journal_apply_plan(suggestion)
    if plan.refusal_reason or plan.trade is None:
        history_journal_apply_refused(plan.refusal_reason or "suggestion could not be converted safely", suggestion)
        return

    if not args.confirm:
        lines = [
            "DRY RUN ONLY",
            "",
            *history_journal_apply_lines(suggestion, plan.trade),
            "Duplicate check: PASS — no existing matching historical import found",
            "Would create journal trade: YES",
            "",
            "No journal rows were changed.",
            "No trade events were changed.",
        ]
        if args.debug:
            lines.extend(
                [
                    "",
                    f"History source key: {history_import_source_key(suggestion)}",
                    f"Legs JSON: {plan.trade.legs_json}",
                ]
            )
        console.print(
            Panel(
                "\n".join(lines),
                title="History Journal Apply — DRY RUN",
                border_style="yellow",
                box=box.ROUNDED,
            )
        )
        return

    if not journal_db.insert_trade_if_absent(plan.trade, DB_PATH):
        history_journal_apply_refused(
            "matching historical import candidate already exists in journal.",
            suggestion,
            "BLOCKED — matching historical import already exists",
        )
        return

    lines = [
        *history_journal_apply_lines(suggestion, plan.trade),
        "",
        f"Created journal trade: {plan.trade.trade_id}",
        "Journal rows changed: 1",
        "Trade events changed: 0",
    ]
    if args.debug:
        lines.extend(
            [
                f"History source key: {history_import_source_key(suggestion)}",
                f"Legs JSON: {plan.trade.legs_json}",
            ]
        )
    console.print(
        Panel(
            "\n".join(lines),
            title="History Journal Apply — CONFIRMED",
            border_style="green",
            box=box.ROUNDED,
        )
    )


def env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return int(value)


def env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return float(value)


SAFE_SYMBOL_RE = re.compile(r"^[A-Z]{1,6}$")
UNSAFE_OPENCLAW_CHARS = set(";|&`$<>\\\n\r")


def validate_openclaw_token(token: str) -> bool:
    return bool(token) and not any(char in token for char in UNSAFE_OPENCLAW_CHARS)


def validate_openclaw_symbol(symbol: str) -> bool:
    return bool(SAFE_SYMBOL_RE.fullmatch(symbol))


def openclaw_error(error: str, safe_message: str) -> int:
    print(json.dumps(error_json(error, safe_message), separators=(",", ":")))
    return 2


def openclaw_max_candidates() -> int:
    try:
        return max(1, min(int(os.getenv("OPENCLAW_MAX_CANDIDATES", "3")), 10))
    except ValueError:
        return 3


def openclaw_watchlist(default: str) -> str:
    value = os.getenv("OPENCLAW_DEFAULT_WATCHLIST", default).strip()
    return value or default


def build_openclaw_args(args: argparse.Namespace) -> argparse.Namespace | int:
    raw = list(getattr(args, "openclaw_args", []) or [])
    if not raw:
        return openclaw_error("Missing command", "Use openclaw help for available commands.")
    if any(not validate_openclaw_token(token) for token in raw):
        return openclaw_error("Unsafe input", "That input is not allowed.")
    command = raw[0]
    max_candidates = openclaw_max_candidates()
    common = {
        "telegram": True,
        "json": False,
        "account": None,
        "quote_timeout": 4,
        "debug": False,
        "max_candidates": max_candidates,
    }
    if command == "help":
        return argparse.Namespace(command="openclaw-help", **common)
    if command in {"monitor", "portfolio"}:
        if len(raw) != 1:
            return openclaw_error("Unsupported arguments", "That command does not accept extra arguments.")
        return argparse.Namespace(
            command="monitor",
            proximity_pct=0.02,
            no_rich=True,
            include_legs=False,
            only_alerts=False,
            debug_live_pnl=False,
            **common,
        )
    if command in {"scan", "ticket"}:
        if len(raw) != 2 or not validate_openclaw_symbol(raw[1]):
            return openclaw_error("Invalid symbol", "Use an uppercase symbol, 1-6 letters.")
        return argparse.Namespace(
            command="scan",
            symbol=raw[1],
            dte_min=DEFAULT_DTE_MIN,
            dte_max=DEFAULT_DTE_MAX,
            target_dte=DEFAULT_TARGET_DTE,
            expiration_cycle="monthly",
            width="auto",
            target_delta=0.20,
            min_ivr=DEFAULT_MIN_IVR,
            preferred_ivr=DEFAULT_PREFERRED_IVR,
            show_ivr=False,
            include_no_ivr=False,
            greeks_timeout=6,
            require_live_data=False,
            allow_fallback_actionable=False,
            dxlink_chunk_size=DXLINK_CHUNK_SIZE,
            dxlink_greek_timeout_seconds=DXLINK_GREEK_TIMEOUT_SECONDS,
            dxlink_quote_timeout_seconds=DXLINK_QUOTE_TIMEOUT_SECONDS,
            max_quote_age_seconds=MAX_QUOTE_AGE_SECONDS,
            max_greek_age_seconds=MAX_GREEK_AGE_SECONDS,
            debug_dxlink=False,
            explain=False,
            explain_all=False,
            net_liq=None,
            strict_liquidity=False,
            ticket_mode=command == "ticket",
            **common,
        )
    if command in {"scan-high-volume", "scan-chris"}:
        if len(raw) != 1:
            return openclaw_error("Unsupported arguments", "That command does not accept extra arguments.")
        watchlist = "High Options Volume" if command == "scan-high-volume" else openclaw_watchlist("Chris")
        return argparse.Namespace(
            command="scan-watchlist",
            symbols=[],
            watchlist=watchlist,
            max_symbols=max_candidates,
            include_blocked=False,
            hide_blocked=False,
            dte_min=DEFAULT_DTE_MIN,
            dte_max=DEFAULT_DTE_MAX,
            target_dte=DEFAULT_TARGET_DTE,
            expiration_cycle="monthly",
            width="auto",
            target_delta=0.20,
            min_ivr=DEFAULT_MIN_IVR,
            preferred_ivr=DEFAULT_PREFERRED_IVR,
            show_ivr=False,
            include_no_ivr=False,
            greeks_timeout=4,
            require_live_data=False,
            allow_fallback_actionable=False,
            dxlink_chunk_size=DXLINK_CHUNK_SIZE,
            dxlink_greek_timeout_seconds=DXLINK_GREEK_TIMEOUT_SECONDS,
            dxlink_quote_timeout_seconds=DXLINK_QUOTE_TIMEOUT_SECONDS,
            max_quote_age_seconds=MAX_QUOTE_AGE_SECONDS,
            max_greek_age_seconds=MAX_GREEK_AGE_SECONDS,
            debug_dxlink=False,
            explain=False,
            explain_all=False,
            expand_all=False,
            strict_liquidity=False,
            **common,
        )
    if command == "journal":
        if len(raw) != 1:
            return openclaw_error("Unsupported arguments", "That command does not accept extra arguments.")
        return argparse.Namespace(command="journal", open=True, closed=False, symbol=None, strategy=None, days=None, limit=max_candidates, only_winners=False, only_losers=False, debug_live_pnl=False, **common)
    if command == "stats":
        if len(raw) != 1:
            return openclaw_error("Unsupported arguments", "That command does not accept extra arguments.")
        return argparse.Namespace(command="stats", symbol=None, strategy=None, days=None, **common)
    return openclaw_error("Unsupported command", "That command is not available.")


async def run_openclaw(args: argparse.Namespace) -> int:
    read_only = os.getenv("OPENCLAW_READ_ONLY", "true").lower() != "false"
    if not read_only:
        return openclaw_error("Unsafe configuration", "OpenClaw mode must remain read-only.")
    allowed_users = {item.strip() for item in os.getenv("OPENCLAW_ALLOWED_TELEGRAM_USER_IDS", "").split(",") if item.strip()}
    telegram_user_id = getattr(args, "telegram_user_id", None)
    if allowed_users and telegram_user_id not in allowed_users:
        return openclaw_error("Unauthorized user", "You are not allowed to use this command.")
    built = build_openclaw_args(args)
    if isinstance(built, int):
        return built
    if built.command == "openclaw-help":
        print("Available: portfolio, monitor, scan SYMBOL, scan-high-volume, scan-chris, ticket SYMBOL, journal, stats, help")
        return 0
    try:
        await asyncio.wait_for(dispatch_command(built), timeout=45)
    except Exception:
        print(json.dumps(error_json("Command failed", "The command could not complete safely."), separators=(",", ":")))
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    load_dotenv()
    default_target_dte = env_int("TARGET_DTE", DEFAULT_TARGET_DTE)
    default_dte_min = env_int("DTE_MIN", DEFAULT_DTE_MIN)
    default_dte_max = env_int("DTE_MAX", DEFAULT_DTE_MAX)
    default_min_ivr = env_float("MIN_IVR", DEFAULT_MIN_IVR)
    default_preferred_ivr = env_float("PREFERRED_IVR", DEFAULT_PREFERRED_IVR)
    parser = argparse.ArgumentParser(
        prog="toc",
        usage="toc <command> [options]",
        description=(
            "Tasty Options Checklist / StratDeck is a terminal-first checklist for defined-risk "
            "options scanning, position monitoring, journaling, and read-only assistant workflows."
        ),
        epilog="""Daily workflow:
  toc dashboard     Sync latest trades, then open the dashboard
  toc other         Sync, backfill, and open all trades except SPX/RUT 0DTE spreads
  toc sync          Sync latest account activity into the journal
  toc m             Review open positions and alerts
  toc journal       Review open and closed trades
  toc spx-0dte-add  Manually add an SPX 0DTE journal row
  toc spx-0dte-dashboard  Build SPX 0DTE calendar dashboard HTML
  toc chris         Scan Chris Historical Trades watchlist
  toc high          Scan High Options Volume watchlist
  toc scan SPY      Scan one symbol manually

Common examples:
  toc scan SPY --width auto
  toc scan-watchlist --watchlist "Chris Historical Trades"
  toc journal --show-ids
  toc journal-set-exit 12 --exit-price 0.71
  toc openclaw monitor

More detail:
  toc <command> --help""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(
        dest="command",
        metavar="<command>",
        title="Available commands",
        description="Run 'toc <command> --help' for command-specific options.",
        required=True,
    )

    sub.add_parser("auth-check", help="Verify tastytrade credentials and account access.")
    sub.add_parser("watchlists", help="List tastytrade watchlists visible to the account.")

    openclaw_p = sub.add_parser("openclaw", help="Run the read-only OpenClaw command gateway.")
    openclaw_p.add_argument("--telegram-user-id")
    openclaw_p.add_argument("openclaw_args", nargs=argparse.REMAINDER)

    scan_p = sub.add_parser("scan", help="Scan one symbol for defined-risk premium setups.")
    scan_p.add_argument("symbol")
    scan_p.add_argument("--dte-min", type=int, default=default_dte_min)
    scan_p.add_argument("--dte-max", type=int, default=default_dte_max)
    scan_p.add_argument("--target-dte", type=int, default=default_target_dte)
    scan_p.add_argument("--expiration-cycle", choices=["monthly", "weekly", "any"], default="monthly")
    scan_p.add_argument("--width", default="auto", help="Spread width as a number, or 'auto' to test 1, 2, 3, 5")
    scan_p.add_argument("--target-delta", type=float, default=0.20)
    scan_p.add_argument("--strategy", choices=[item.value for item in StrategyType])
    scan_p.add_argument("--ignore-thesis-filter", action="store_true")
    scan_p.add_argument("--min-ivr", type=float, default=default_min_ivr)
    scan_p.add_argument("--preferred-ivr", type=float, default=default_preferred_ivr)
    scan_p.add_argument("--show-ivr", action="store_true")
    scan_p.add_argument("--include-no-ivr", action="store_true")
    scan_p.add_argument("--greeks-timeout", type=float, default=8)
    scan_p.add_argument("--quote-timeout", type=float, default=5)
    scan_p.add_argument("--require-live-data", action="store_true")
    scan_p.add_argument("--allow-fallback-actionable", action="store_true")
    scan_p.add_argument("--dxlink-chunk-size", type=int, default=DXLINK_CHUNK_SIZE)
    scan_p.add_argument("--dxlink-greek-timeout-seconds", type=float, default=DXLINK_GREEK_TIMEOUT_SECONDS)
    scan_p.add_argument("--dxlink-quote-timeout-seconds", type=float, default=DXLINK_QUOTE_TIMEOUT_SECONDS)
    scan_p.add_argument("--max-quote-age-seconds", type=float, default=MAX_QUOTE_AGE_SECONDS)
    scan_p.add_argument("--max-greek-age-seconds", type=float, default=MAX_GREEK_AGE_SECONDS)
    scan_p.add_argument("--debug-dxlink", action="store_true")
    scan_p.add_argument("--explain", action="store_true")
    scan_p.add_argument("--explain-all", action="store_true", help="Show verbose explanation for every candidate")
    scan_p.add_argument("--net-liq", type=float)
    scan_p.add_argument("--account")
    scan_p.add_argument("--strict-liquidity", action="store_true")
    scan_p.add_argument("--json", action="store_true")
    scan_p.add_argument("--telegram", action="store_true")

    ticket_p = sub.add_parser("ticket", help="Produce a compact trade ticket for a symbol.")
    ticket_p.add_argument("symbol")
    ticket_p.add_argument("--json", action="store_true")
    ticket_p.add_argument("--telegram", action="store_true")
    ticket_p.add_argument("--dte-min", type=int, default=default_dte_min)
    ticket_p.add_argument("--dte-max", type=int, default=default_dte_max)
    ticket_p.add_argument("--target-dte", type=int, default=default_target_dte)
    ticket_p.add_argument("--expiration-cycle", choices=["monthly", "weekly", "any"], default="monthly")
    ticket_p.add_argument("--width", default="auto")
    ticket_p.add_argument("--target-delta", type=float, default=0.20)
    ticket_p.add_argument("--strategy", choices=[item.value for item in StrategyType])
    ticket_p.add_argument("--ignore-thesis-filter", action="store_true")
    ticket_p.add_argument("--greeks-timeout", type=float, default=8)
    ticket_p.add_argument("--quote-timeout", type=float, default=5)
    ticket_p.add_argument("--account")
    ticket_p.add_argument("--net-liq", type=float)
    ticket_p.add_argument("--strict-liquidity", action="store_true")
    ticket_p.add_argument("--ticket-mode", action="store_true", default=True)
    ticket_p.set_defaults(
        min_ivr=default_min_ivr,
        preferred_ivr=default_preferred_ivr,
        show_ivr=False,
        include_no_ivr=False,
        require_live_data=False,
        allow_fallback_actionable=False,
        dxlink_chunk_size=DXLINK_CHUNK_SIZE,
        dxlink_greek_timeout_seconds=DXLINK_GREEK_TIMEOUT_SECONDS,
        dxlink_quote_timeout_seconds=DXLINK_QUOTE_TIMEOUT_SECONDS,
        max_quote_age_seconds=MAX_QUOTE_AGE_SECONDS,
        max_greek_age_seconds=MAX_GREEK_AGE_SECONDS,
        debug_dxlink=False,
        explain=False,
        explain_all=False,
    )

    watch_scan = sub.add_parser("scan-watchlist", help="Scan multiple symbols or a saved tastytrade watchlist.")
    watch_scan.add_argument("symbols", nargs="*")
    watch_scan.add_argument("--watchlist")
    watch_scan.add_argument("--max-symbols", type=int, default=25)
    watch_scan.add_argument("--include-blocked", action="store_true")
    watch_scan.add_argument("--hide-blocked", action="store_true")
    watch_scan.add_argument("--dte-min", type=int, default=default_dte_min)
    watch_scan.add_argument("--dte-max", type=int, default=default_dte_max)
    watch_scan.add_argument("--target-dte", type=int, default=default_target_dte)
    watch_scan.add_argument("--expiration-cycle", choices=["monthly", "weekly", "any"], default="monthly")
    watch_scan.add_argument("--width", default="auto", help="Spread width as a number, or 'auto' to test 1, 2, 3, 5")
    watch_scan.add_argument("--target-delta", type=float, default=0.20)
    watch_scan.add_argument("--strategy", choices=[item.value for item in StrategyType])
    watch_scan.add_argument("--ignore-thesis-filter", action="store_true")
    watch_scan.add_argument("--min-ivr", type=float, default=default_min_ivr)
    watch_scan.add_argument("--preferred-ivr", type=float, default=default_preferred_ivr)
    watch_scan.add_argument("--show-ivr", action="store_true")
    watch_scan.add_argument("--include-no-ivr", action="store_true")
    watch_scan.add_argument("--greeks-timeout", type=float, default=6)
    watch_scan.add_argument("--quote-timeout", type=float, default=4)
    watch_scan.add_argument("--account")
    watch_scan.add_argument("--debug", action="store_true")
    watch_scan.add_argument("--require-live-data", action="store_true")
    watch_scan.add_argument("--allow-fallback-actionable", action="store_true")
    watch_scan.add_argument("--dxlink-chunk-size", type=int, default=DXLINK_CHUNK_SIZE)
    watch_scan.add_argument("--dxlink-greek-timeout-seconds", type=float, default=DXLINK_GREEK_TIMEOUT_SECONDS)
    watch_scan.add_argument("--dxlink-quote-timeout-seconds", type=float, default=DXLINK_QUOTE_TIMEOUT_SECONDS)
    watch_scan.add_argument("--max-quote-age-seconds", type=float, default=MAX_QUOTE_AGE_SECONDS)
    watch_scan.add_argument("--max-greek-age-seconds", type=float, default=MAX_GREEK_AGE_SECONDS)
    watch_scan.add_argument("--debug-dxlink", action="store_true")
    watch_scan.add_argument("--explain", action="store_true")
    watch_scan.add_argument("--explain-all", action="store_true", help="Expand every setup with verbose explanation")
    watch_scan.add_argument("--expand-all", action="store_true")
    watch_scan.add_argument("--strict-liquidity", action="store_true")
    watch_scan.add_argument("--json", action="store_true")
    watch_scan.add_argument("--telegram", action="store_true")

    monitor_p = sub.add_parser("monitor", help="Review open positions and alert conditions.")
    monitor_p.add_argument("--quote-timeout", type=float, default=6)
    monitor_p.add_argument("--proximity-pct", type=float, default=0.02)
    monitor_p.add_argument("--account")
    monitor_p.add_argument("--no-rich", action="store_true")
    monitor_p.add_argument("--include-legs", action="store_true")
    monitor_p.add_argument("--only-alerts", action="store_true")
    monitor_p.add_argument("--debug", action="store_true")
    monitor_p.add_argument("--debug-live-pnl", action="store_true")
    monitor_p.add_argument("--json", action="store_true")
    monitor_p.add_argument("--telegram", action="store_true")
    monitor_p.add_argument(
        "--alert-telegram",
        action="store_true",
        help="Send Telegram alerts for open trades: new positions, -100%% max loss, and profit tiers 10%%, 25%%, 40%%, 50%%.",
    )

    alert_monitor_p = sub.add_parser(
        "alert-monitor",
        help="One-shot Telegram alert check for open-trade P/L thresholds and new positions.",
    )
    alert_monitor_p.add_argument("--quote-timeout", type=float, default=6)
    alert_monitor_p.add_argument("--proximity-pct", type=float, default=0.02)
    alert_monitor_p.add_argument("--account")
    alert_monitor_p.add_argument("--debug", action="store_true")
    alert_monitor_p.add_argument("--json", action="store_true")
    alert_monitor_p.add_argument("--telegram", action="store_true")

    alert_stream_p = sub.add_parser(
        "alert-stream",
        help="Real-time streaming Telegram alert monitor (WebSocket): new positions, -100%%, 10%%, 25%%, 40%%, 50%% profit tiers.",
    )
    alert_stream_p.add_argument("--account")
    alert_stream_p.add_argument(
        "--eval-interval",
        type=float,
        default=2.0,
        help="Seconds between P/L threshold evaluations (default: 2.0).",
    )
    alert_stream_p.add_argument("--debug", action="store_true")
    alert_stream_p.add_argument(
        "--no-market-hours",
        dest="market_hours_only",
        action="store_false",
        help="Disable market-hours gating; stream 24/7.",
    )
    alert_stream_p.add_argument(
        "--market-open-time",
        default="09:30",
        help="Market open HH:MM in --timezone (default: 09:30).",
    )
    alert_stream_p.add_argument(
        "--market-close-time",
        default="16:15",
        help="Market close HH:MM in --timezone (default: 16:15).",
    )
    alert_stream_p.add_argument(
        "--timezone",
        default="America/New_York",
        help="IANA timezone for market hours (default: America/New_York).",
    )
    alert_stream_p.add_argument(
        "--strategy-refresh-interval",
        type=float,
        default=60.0,
        help="Seconds between open-position re-fetches (default: 60). When positions change (opened/closed) the streamer reconnects cleanly.",
    )

    sync_p = sub.add_parser("sync-journal", help="Sync account activity into the local journal.")
    sync_p.add_argument("--account")
    sync_p.add_argument("--quote-timeout", type=float, default=6)
    sync_p.add_argument("--debug", action="store_true")
    sync_p.add_argument("--debug-fills", action="store_true")
    sync_p.add_argument("--debug-adjustments", action="store_true")
    sync_p.add_argument(
        "--index-0dte-backfill-days",
        "--spx-0dte-backfill-days",
        dest="index_0dte_backfill_days",
        type=int,
        default=7,
        help="Backfill closed SPX/SPXW and RUT/RUTW 0DTE spreads from recent account history; set 0 to disable.",
    )
    sync_p.add_argument(
        "--dashboard-output",
        default=str(DEFAULT_INDEX_0DTE_DASHBOARD_PATH),
        help="Persistent INDEX 0DTE dashboard HTML path updated after each sync.",
    )
    sync_p.add_argument(
        "--no-dashboard",
        action="store_true",
        help="Do not update the persistent INDEX 0DTE dashboard after syncing.",
    )
    sync_p.add_argument(
        "--dashboard-transactions-cache",
        default=str(DEFAULT_INDEX_0DTE_TRANSACTION_CACHE_PATH),
        help="Local transaction-detail cache refreshed from the tastytrade API and included in the dashboard.",
    )
    sync_p.add_argument(
        "--dashboard-transactions-start",
        type=parse_cli_date,
        help="Earliest API transaction date for dashboard details. Defaults to the cached start date, then current year start.",
    )
    sync_p.add_argument(
        "--no-dashboard-transactions-api",
        action="store_true",
        help="Regenerate the dashboard from the existing transaction cache without refreshing it from the API.",
    )
    sync_p.add_argument(
        "--dashboard-screenshot-dir",
        default=str(DEFAULT_INDEX_0DTE_SCREENSHOT_DIR),
        help="Ignored local directory containing dashboard trade screenshots.",
    )
    sync_p.add_argument(
        "--other-history-backfill-days",
        type=int,
        default=0,
        help="Backfill closed non-SPX/RUT option trades (XSP included) from account history; set 0 to disable.",
    )
    sync_p.add_argument(
        "--other-dashboard-output",
        default=str(DEFAULT_OTHER_TRADES_DASHBOARD_PATH),
        help="Persistent all-other-trades dashboard HTML path updated after each sync.",
    )

    history_import_p = sub.add_parser("history-import", help="Fetch and store raw tastytrade account history.")
    history_import_p.add_argument("--start-date", type=parse_cli_date, required=True)
    history_import_p.add_argument("--end-date", type=parse_cli_date, required=True)
    history_import_p.add_argument("--account")
    history_import_p.add_argument("--dry-run", action="store_true")
    history_import_p.add_argument("--limit", type=int)
    history_import_p.add_argument("--debug", action="store_true")

    history_raw_p = sub.add_parser("history-raw", help="Show stored raw account history rows.")
    history_raw_p.add_argument("--limit", type=int, default=20)
    history_raw_p.add_argument("--account")
    history_raw_p.add_argument("--status")
    history_raw_p.add_argument("--debug", action="store_true")

    history_normalize_p = sub.add_parser("history-normalize", help="Normalize raw account history into candidate fill rows.")
    history_normalize_scope = history_normalize_p.add_mutually_exclusive_group()
    history_normalize_scope.add_argument(
        "--limit",
        type=int,
        help=f"Process at most N RAW rows. Defaults to {DEFAULT_HISTORY_NORMALIZE_LIMIT} when neither --limit nor --all is used.",
    )
    history_normalize_scope.add_argument("--all", action="store_true", help="Process every RAW row.")
    history_normalize_p.add_argument("--account")
    history_normalize_p.add_argument("--debug", action="store_true")

    history_fills_p = sub.add_parser("history-fills", help="Show normalized account-history candidate fills.")
    history_fills_p.add_argument("--limit", type=int, default=50)
    history_fills_p.add_argument("--account")
    history_fills_p.add_argument("--status")
    history_fills_p.add_argument("--debug", action="store_true")

    history_lifecycles_p = sub.add_parser(
        "history-lifecycles-preview",
        help="Preview historical lifecycle order groups without writing journal rows.",
    )
    history_lifecycles_p.add_argument("--underlying", help="Show only preview groups for this normalized underlying symbol.")
    history_lifecycles_p.add_argument("--limit", type=int, help="Limit the number of preview groups displayed after filters.")
    history_lifecycles_p.add_argument("--confidence", choices=["HIGH", "MEDIUM", "LOW"], help="Show only preview groups with this confidence level.")
    history_lifecycles_p.add_argument("--strategy", help='Show only preview groups with this strategy label, e.g. "unknown complex".')
    history_lifecycles_p.add_argument("--order-id", help="Show only one broker order id and include detailed leg-level output.")
    history_lifecycles_p.add_argument("--debug", action="store_true", help="Show summary counts and detailed LOW-confidence preview rows.")

    history_matches_p = sub.add_parser(
        "history-lifecycle-matches-preview",
        help="Preview historical OPEN/CLOSE lifecycle matches without writing journal rows.",
    )
    history_matches_p.add_argument("--underlying", help="Show only audit rows for this normalized underlying symbol.")
    history_matches_p.add_argument("--strategy", help='Show only audit rows with this strategy label, e.g. "put credit spread".')
    history_matches_p.add_argument("--status", help="Show only one audit status. OPEN_MATCHED is accepted as an alias for MATCHED.")
    history_matches_p.add_argument("--confidence", choices=["HIGH", "MEDIUM", "LOW"], help="Show only audit rows with this confidence level.")
    history_matches_p.add_argument("--order-id", help="Show audit rows involving one broker order id and include detailed leg-level output.")
    history_matches_p.add_argument("--limit", type=int, help="Limit the number of audit rows displayed after filters.")
    history_matches_p.add_argument("--debug", action="store_true", help="Show lifecycle matching counts and low-confidence reasons.")

    history_journal_audit_p = sub.add_parser(
        "history-journal-audit",
        help="Compare historical lifecycle match previews against existing journal rows without writing changes.",
    )
    history_journal_audit_p.add_argument("--underlying", help="Show only audit findings for this underlying symbol.")
    history_journal_audit_p.add_argument("--strategy", help='Show only audit findings with this history or journal strategy, e.g. "put credit spread".')
    history_journal_audit_p.add_argument("--status", help="Show only one audit status, e.g. MATCHED_TO_JOURNAL.")
    history_journal_audit_p.add_argument("--limit", type=int, help="Limit the number of audit findings displayed after filters.")
    history_journal_audit_p.add_argument("--debug", action="store_true", help="Show journal audit counts and no-write confirmation.")

    history_journal_repair_p = sub.add_parser(
        "history-journal-repair-preview",
        help="Preview read-only journal suggestions from Stage 6 audit findings.",
    )
    history_journal_repair_p.add_argument(
        "--action",
        choices=list(SUGGESTION_ACTION_ORDER),
        help="Show only one suggestion action.",
    )
    history_journal_repair_p.add_argument(
        "--suggestion-id",
        help="Show one suggestion in full detail, e.g. SUG-A1B2C3D4E5F6.",
    )
    history_journal_repair_p.add_argument("--underlying", help="Show only suggestions for this underlying symbol.")
    history_journal_repair_p.add_argument(
        "--confidence",
        choices=["HIGH", "MEDIUM", "LOW"],
        help="Show only suggestions with this confidence level.",
    )
    history_journal_repair_p.add_argument("--limit", type=int, help="Limit the number of suggestions displayed after filters.")
    history_journal_repair_p.add_argument("--debug", action="store_true", help="Show suggestion counts and no-mutation confirmation.")

    history_journal_apply_p = sub.add_parser(
        "history-journal-apply",
        help="Dry-run or explicitly apply one guarded high-confidence historical journal candidate.",
    )
    history_journal_apply_p.add_argument(
        "--suggestion-id",
        required=True,
        help="One stable Stage 7 suggestion ID, such as SUG-A1B2C3D4E5F6.",
    )
    history_journal_apply_p.add_argument(
        "--confirm",
        action="store_true",
        help="Create the selected journal row after all safety checks. Without this flag the command is dry-run only.",
    )
    history_journal_apply_p.add_argument("--debug", action="store_true", help="Show the stable source key and preserved leg payload.")

    exit_p = sub.add_parser("journal-set-exit", help="Mark a trade exit manually.")
    exit_p.add_argument("trade_id")
    exit_p.add_argument("--exit-price", type=float)
    exit_p.add_argument("--exit-cashflow", type=float)
    exit_p.add_argument("--closed-at")

    adjustment_p = sub.add_parser("journal-add-adjustment", help="Add a manual journal adjustment.")
    adjustment_p.add_argument("trade_id")
    adjustment_p.add_argument("--realised-pnl", type=float)
    adjustment_p.add_argument("--notes", default="")

    adjustment_pnl_p = sub.add_parser(
        "journal-set-adjustment-pnl",
        help="Set realised P/L for an adjustment event.",
    )
    adjustment_pnl_p.add_argument("event_id", type=int)
    adjustment_pnl_p.add_argument("--realised-pnl", type=float, required=True)

    spx_0dte_add_p = sub.add_parser("spx-0dte-add", help="Manually add an SPX 0DTE trade to the local journal.")
    spx_0dte_add_p.add_argument("--date", type=parse_cli_date, required=True, help="Trade-open date as YYYY-MM-DD. Expiration is set to the same date.")
    spx_0dte_add_p.add_argument("--strategy", required=True, help="Strategy label, e.g. call-credit-spread, put-credit-spread, iron-condor.")
    spx_0dte_add_p.add_argument("--strikes", required=True, help="Strike summary to show in journal/dashboard, e.g. 6000/6010C.")
    spx_0dte_add_p.add_argument("--pnl", type=float, help="Realised profit/loss in dollars. Omit to show the trade as unresolved.")
    spx_0dte_add_p.add_argument("--quantity", type=int, default=1)
    spx_0dte_add_p.add_argument("--entry-credit", type=float)
    spx_0dte_add_p.add_argument("--entry-debit", type=float)
    spx_0dte_add_p.add_argument("--exit-credit", type=float)
    spx_0dte_add_p.add_argument("--exit-debit", type=float)
    spx_0dte_add_p.add_argument("--max-risk", type=float)
    spx_0dte_add_p.add_argument("--status", choices=["OPEN", "CLOSED", "ADJUSTED", "REVIEW"])
    spx_0dte_add_p.add_argument("--closed-at", type=parse_cli_date)
    spx_0dte_add_p.add_argument("--account")
    spx_0dte_add_p.add_argument("--trade-id")
    spx_0dte_add_p.add_argument("--notes", default="")
    spx_0dte_add_p.add_argument("--tags", default="")

    journal = sub.add_parser("journal", help="Show journaled trades and live P/L context.")
    journal.add_argument("--open", action="store_true")
    journal.add_argument("--closed", action="store_true")
    journal.add_argument("--symbol")
    journal.add_argument("--strategy")
    journal.add_argument("--days", type=int)
    journal.add_argument("--limit", type=int, default=20)
    journal.add_argument("--only-winners", action="store_true")
    journal.add_argument("--only-losers", action="store_true")
    journal.add_argument("--account")
    journal.add_argument("--quote-timeout", type=float, default=6)
    journal.add_argument("--debug-live-pnl", action="store_true")
    journal.add_argument("--show-ids", action="store_true")
    journal.add_argument("--json", action="store_true")
    journal.add_argument("--telegram", action="store_true")

    stats_p = sub.add_parser("stats", help="Summarize journal performance.")
    stats_p.add_argument("--symbol")
    stats_p.add_argument("--strategy")
    stats_p.add_argument("--days", type=int)
    stats_p.add_argument("--json", action="store_true")
    stats_p.add_argument("--telegram", action="store_true")

    quick_dashboard_p = sub.add_parser(
        "dashboard",
        help="Sync latest journal trades, then open the screenshot-enabled index 0DTE dashboard.",
    )
    quick_dashboard_p.add_argument("--month", help="Month to open as YYYY-MM. Defaults to the current month.")
    quick_dashboard_p.add_argument("--account", help="Tastytrade account number when an explicit account is required.")
    quick_dashboard_p.add_argument("--port", type=int, default=8765, help="Dashboard server port. Defaults to 8765.")
    quick_dashboard_p.add_argument(
        "--host",
        default="tailscale",
        help="Address to serve on. Defaults to the active Tailscale IPv4 address; use 127.0.0.1 for localhost only.",
    )
    quick_dashboard_p.add_argument(
        "--no-open",
        dest="open",
        action="store_false",
        help="Do not open the dashboard in a browser when the server starts.",
    )
    quick_dashboard_p.add_argument(
        "--no-initial-sync",
        dest="initial_sync",
        action="store_false",
        help="Start from the local journal without contacting tastytrade; use the dashboard Sync journal button.",
    )
    quick_dashboard_p.set_defaults(
        quote_timeout=6,
        debug=False,
        debug_fills=False,
        debug_adjustments=False,
        index_0dte_backfill_days=7,
        dashboard_output=str(DEFAULT_INDEX_0DTE_DASHBOARD_PATH),
        no_dashboard=False,
        dashboard_transactions_cache=str(DEFAULT_INDEX_0DTE_TRANSACTION_CACHE_PATH),
        dashboard_transactions_start=None,
        no_dashboard_transactions_api=False,
        dashboard_screenshot_dir=str(DEFAULT_INDEX_0DTE_SCREENSHOT_DIR),
        symbol="INDEX",
        output=str(DEFAULT_INDEX_0DTE_DASHBOARD_PATH),
        transactions_csv=None,
        transactions_start=None,
        transactions_cache=str(DEFAULT_INDEX_0DTE_TRANSACTION_CACHE_PATH),
        screenshot_dir=str(DEFAULT_INDEX_0DTE_SCREENSHOT_DIR),
        serve=True,
        open=True,
        initial_sync=True,
        dashboard_sync_enabled=True,
    )

    other_quick_dashboard_p = sub.add_parser(
        "other-dashboard",
        aliases=["other"],
        help="Sync, backfill, and open the dashboard for every trade except SPX/RUT 0DTE spreads.",
    )
    other_quick_dashboard_p.add_argument("--month", help="Month to open as YYYY-MM. Defaults to the current month.")
    other_quick_dashboard_p.add_argument("--account", help="Tastytrade account number when an explicit account is required.")
    other_quick_dashboard_p.add_argument(
        "--history-days",
        dest="other_history_backfill_days",
        type=int,
        default=365,
        help="Account-history lookback in days. Defaults to 365; set 0 to skip history backfill.",
    )
    other_quick_dashboard_p.add_argument(
        "--output",
        default=str(DEFAULT_OTHER_TRADES_DASHBOARD_PATH),
        help="All-other-trades dashboard HTML path.",
    )
    other_quick_dashboard_p.add_argument(
        "--transactions-csv",
        help="Tastytrade transaction-history CSV used to import closed non-index stock-option trades.",
    )
    other_quick_dashboard_p.add_argument("--port", type=int, default=8766, help="Dashboard server port. Defaults to 8766.")
    other_quick_dashboard_p.add_argument(
        "--host",
        default="tailscale",
        help="Address to serve on. Defaults to the active Tailscale IPv4 address; use 127.0.0.1 for localhost only.",
    )
    other_quick_dashboard_p.add_argument("--no-serve", dest="serve", action="store_false", help="Write the dashboard without starting the dashboard server.")
    other_quick_dashboard_p.add_argument("--no-open", dest="open", action="store_false", help="Do not open the browser automatically.")
    other_quick_dashboard_p.add_argument(
        "--no-initial-sync",
        dest="initial_sync",
        action="store_false",
        help="Start from the local journal without contacting tastytrade; use the dashboard Sync journal button.",
    )
    other_quick_dashboard_p.set_defaults(
        quote_timeout=6,
        debug=False,
        debug_fills=False,
        debug_adjustments=False,
        index_0dte_backfill_days=7,
        dashboard_output=str(DEFAULT_INDEX_0DTE_DASHBOARD_PATH),
        no_dashboard=False,
        dashboard_transactions_cache=str(DEFAULT_INDEX_0DTE_TRANSACTION_CACHE_PATH),
        dashboard_transactions_start=None,
        no_dashboard_transactions_api=False,
        dashboard_screenshot_dir=str(DEFAULT_INDEX_0DTE_SCREENSHOT_DIR),
        other_dashboard_output=str(DEFAULT_OTHER_TRADES_DASHBOARD_PATH),
        screenshot_dir=str(DEFAULT_OTHER_TRADES_SCREENSHOT_DIR),
        serve=True,
        open=True,
        initial_sync=True,
        dashboard_sync_enabled=True,
    )

    other_dashboard_p = sub.add_parser(
        "other-trades-dashboard",
        help="Build the all-other-trades dashboard from the local journal without syncing.",
    )
    other_dashboard_p.add_argument("--month", help="Month to render as YYYY-MM. Defaults to the current month.")
    other_dashboard_p.add_argument("--account", help="Only include journal rows for this source account.")
    other_dashboard_p.add_argument(
        "--transactions-csv",
        help="Tastytrade transaction-history CSV used to import closed non-index stock-option trades.",
    )
    other_dashboard_p.add_argument("--output", default=str(DEFAULT_OTHER_TRADES_DASHBOARD_PATH))
    other_dashboard_p.add_argument("--serve", action="store_true", help="Serve on localhost so month navigation can regenerate the calendar.")
    other_dashboard_p.add_argument("--port", type=int, default=8766, help="Local dashboard server port. Defaults to 8766.")
    other_dashboard_p.add_argument("--host", default="127.0.0.1", help="Address to serve on. Defaults to localhost.")
    other_dashboard_p.add_argument("--screenshot-dir", default=str(DEFAULT_OTHER_TRADES_SCREENSHOT_DIR), help=argparse.SUPPRESS)
    other_dashboard_p.add_argument("--open", action="store_true", help="Open the generated dashboard.")

    dashboard_p = sub.add_parser("spx-0dte-dashboard", help="Build a browser calendar dashboard for index 0DTE journal trades.")
    dashboard_p.add_argument("--month", help="Month to render as YYYY-MM. Defaults to the current month.")
    dashboard_p.add_argument("--symbol", default="INDEX", help="Symbol set to include. Defaults to INDEX (SPX/SPXW/RUT/RUTW); use SPX or RUT for one index.")
    dashboard_p.add_argument("--account", help="Only include journal rows for this source account.")
    dashboard_p.add_argument("--output", help="HTML output path. Defaults to SYMBOL-0dte-dashboard-YYYY-MM.html.")
    dashboard_p.add_argument("--transactions-csv", help="Tastytrade transaction-history CSV used to build the Trade details tab.")
    dashboard_p.add_argument(
        "--transactions-start",
        type=parse_cli_date,
        help="Earliest transaction date to include. Defaults to the rendered month start when importing a CSV.",
    )
    dashboard_p.add_argument(
        "--transactions-cache",
        default=str(DEFAULT_INDEX_0DTE_TRANSACTION_CACHE_PATH),
        help="Ignored local JSON cache used to preserve Trade details across sync-journal dashboard refreshes.",
    )
    dashboard_p.add_argument(
        "--screenshot-dir",
        default=str(DEFAULT_INDEX_0DTE_SCREENSHOT_DIR),
        help="Ignored local directory used to store attached trade screenshots.",
    )
    dashboard_p.add_argument(
        "--serve",
        action="store_true",
        help="Serve the dashboard securely on localhost so screenshots can be attached.",
    )
    dashboard_p.add_argument("--port", type=int, default=8765, help="Local dashboard server port. Defaults to 8765.")
    dashboard_p.add_argument("--host", default="127.0.0.1", help="Address to serve on. Defaults to localhost.")
    dashboard_p.add_argument("--open", action="store_true", help="Open the generated dashboard in the default browser.")
    return parser


async def dispatch_command(args: argparse.Namespace) -> None:
    if args.command == "auth-check":
        await auth_check()
    elif args.command == "watchlists":
        await list_watchlists_command()
    elif args.command in {"scan", "ticket"}:
        if args.command == "ticket":
            args.ticket_mode = True
            args.telegram = True if not getattr(args, "json", False) else getattr(args, "telegram", False)
        await scan(args)
    elif args.command == "scan-watchlist":
        await scan_watchlist(args)
    elif args.command == "monitor":
        await monitor(args)
    elif args.command == "alert-monitor":
        await alert_monitor(args)
    elif args.command == "alert-stream":
        from tasty.stream_alerts import run_stream_alert_monitor

        await run_stream_alert_monitor(
            account=args.account,
            eval_interval=args.eval_interval,
            debug=args.debug,
            market_hours_only=args.market_hours_only,
            market_open_time=args.market_open_time,
            market_close_time=args.market_close_time,
            timezone=args.timezone,
            strategy_refresh_interval=getattr(args, "strategy_refresh_interval", 60.0),
        )
    elif args.command == "sync-journal":
        await sync_journal(args)
    elif args.command == "dashboard":
        if bool(getattr(args, "initial_sync", True)):
            await sync_journal(args)
        show_zero_dte_dashboard(args)
    elif args.command in {"other-dashboard", "other"}:
        args.other_dashboard_output = args.output
        if bool(getattr(args, "initial_sync", True)):
            await sync_journal(args)
        show_other_trades_dashboard(args)
    elif args.command == "history-import":
        await history_import(args)
    elif args.command == "history-raw":
        show_history_raw(args)
    elif args.command == "history-normalize":
        history_normalize(args)
    elif args.command == "history-fills":
        show_history_fills(args)
    elif args.command == "history-lifecycles-preview":
        history_lifecycles_preview(args)
    elif args.command == "history-lifecycle-matches-preview":
        history_lifecycle_matches_preview(args)
    elif args.command == "history-journal-audit":
        history_journal_audit(args)
    elif args.command == "history-journal-repair-preview":
        history_journal_repair_preview(args)
    elif args.command == "history-journal-apply":
        history_journal_apply(args)
    elif args.command == "journal-set-exit":
        set_journal_exit(args)
    elif args.command == "journal-add-adjustment":
        add_journal_adjustment(args)
    elif args.command == "journal-set-adjustment-pnl":
        set_journal_adjustment_pnl(args)
    elif args.command == "spx-0dte-add":
        add_manual_spx_0dte_trade(args)
    elif args.command == "journal":
        await show_journal(args)
    elif args.command == "stats":
        show_stats(args)
    elif args.command == "spx-0dte-dashboard":
        show_zero_dte_dashboard(args)
    elif args.command == "other-trades-dashboard":
        show_other_trades_dashboard(args)


def main() -> None:
    # Module-level paths are needed by imported tests, so load the local
    # environment immediately before parsing direct CLI invocations as well.
    load_dotenv(PROJECT_ROOT / ".env")
    _configure_data_paths()
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "openclaw":
        raise SystemExit(asyncio.run(run_openclaw(args)))
    asyncio.run(dispatch_command(args))


if __name__ == "__main__":
    main()
