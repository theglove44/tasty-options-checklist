from __future__ import annotations

import inspect
import os
from typing import Any

from dotenv import load_dotenv
from tastytrade import Session
from tastytrade.watchlists import PrivateWatchlist, PublicWatchlist


async def _unwrap_sdk(value: Any) -> Any:
    while inspect.isawaitable(value):
        value = await value
    return value


def _make_session() -> Session:
    load_dotenv()
    client_secret = os.getenv("TASTYTRADE_CLIENT_SECRET", "")
    refresh_token = os.getenv("TASTYTRADE_REFRESH_TOKEN", "")
    is_test = os.getenv("TASTYTRADE_IS_TEST", "false").lower() in {"1", "true", "yes"}
    if not client_secret or not refresh_token:
        raise RuntimeError("Missing TASTYTRADE_CLIENT_SECRET or TASTYTRADE_REFRESH_TOKEN.")
    return Session(client_secret, refresh_token, is_test=is_test)


def _extract_symbols(watchlist: Any) -> list[str]:
    symbols: list[str] = []
    for entry in getattr(watchlist, "watchlist_entries", None) or []:
        symbol = entry.get("symbol") if isinstance(entry, dict) else getattr(entry, "symbol", None)
        if not symbol:
            continue
        symbol = str(symbol).strip().upper()
        if " " in symbol:
            continue
        if symbol not in symbols:
            symbols.append(symbol)
    return symbols


def _normalize_manual_symbols(manual_symbols: list[str] | tuple[str, ...] | None) -> list[str]:
    symbols: list[str] = []
    for symbol in manual_symbols or []:
        symbol = str(symbol).strip().upper()
        if not symbol or " " in symbol:
            continue
        if symbol not in symbols:
            symbols.append(symbol)
    return symbols


async def list_watchlists(session: Any | None = None) -> list[tuple[str, str, int | None]]:
    session = session or _make_session()
    items: list[tuple[str, str, int | None]] = []

    private = await _unwrap_sdk(PrivateWatchlist.get(session))
    for watchlist in private:
        entries = getattr(watchlist, "watchlist_entries", None) or []
        items.append(("private", watchlist.name, len(entries)))

    public = await _unwrap_sdk(PublicWatchlist.get(session, counts_only=True))
    for watchlist in public:
        entries = getattr(watchlist, "watchlist_entries", None)
        items.append(("public", watchlist.name, len(entries) if entries is not None else None))

    return sorted(items, key=lambda item: (item[0], item[1].lower()))


async def get_watchlist_symbols(name: str, session: Any | None = None) -> list[str]:
    session = session or _make_session()
    target = name.strip().lower()

    for watchlist_cls in (PrivateWatchlist, PublicWatchlist):
        watchlists = await _unwrap_sdk(watchlist_cls.get(session))
        for watchlist in watchlists:
            if watchlist.name.lower() == target:
                if not getattr(watchlist, "watchlist_entries", None):
                    watchlist = await _unwrap_sdk(watchlist_cls.get(session, watchlist.name))
                return _extract_symbols(watchlist)

    raise ValueError(f"Watchlist not found: {name}")


async def resolve_symbols(
    manual_symbols: list[str] | tuple[str, ...] | None = None,
    watchlist_name: str | None = None,
    session: Any | None = None,
) -> list[str]:
    if watchlist_name:
        return await get_watchlist_symbols(watchlist_name, session=session)
    return _normalize_manual_symbols(manual_symbols)
