"""Finance tools — stock prices and currency conversion."""

from __future__ import annotations

import urllib.parse

from sensei.tools.base import _fetch_json


def register(mcp):
    @mcp.tool()
    def get_stock_price(symbol: str) -> str:
        """Get the current stock price and daily change for a ticker symbol.

        Examples: 'AAPL' (Apple), 'GOOGL' (Google), 'TSLA' (Tesla), 'BTC-USD'.
        Uses Yahoo Finance (free, no key needed).
        """
        try:
            data = _fetch_json(
                f"https://query1.finance.yahoo.com/v8/finance/chart/"
                f"{urllib.parse.quote(symbol.upper())}?interval=1d&range=1d"
            )
        except Exception as exc:
            return f"Could not fetch stock data for '{symbol}': {exc}"

        result = data.get("chart", {}).get("result")
        if not result:
            err = data.get("chart", {}).get("error", "unknown")
            return f"Could not find stock symbol '{symbol}': {err}"

        try:
            meta = result[0].get("meta", {})
            price = meta.get("regularMarketPrice")
            currency = meta.get("currency", "USD")
            name = meta.get("shortName", symbol.upper())
            prev_close = meta.get("previousClose", 0)
            change = price - prev_close if (price and prev_close) else 0
            change_pct = (change / prev_close * 100) if prev_close else 0

            market_state = meta.get("marketState", "REGULAR")
            status = "Market is open" if market_state == "REGULAR" else "Market is closed"

            sign = "+" if change >= 0 else ""
            return (
                f"{name} ({symbol.upper()}): {price} {currency} "
                f"({sign}{change:.2f}, {sign}{change_pct:.2f}%). {status}."
            )
        except (KeyError, IndexError, TypeError) as exc:
            return f"Could not parse stock data for '{symbol}': {exc}"

    @mcp.tool()
    def convert_currency(
        amount: float,
        from_currency: str,
        to_currency: str,
    ) -> str:
        """Convert an amount from one currency to another using live rates."""
        try:
            data = _fetch_json(
                f"https://open.er-api.com/v6/latest/{from_currency.upper()}"
            )
        except Exception as exc:
            return f"Could not fetch exchange rates: {exc}"

        if data.get("result") != "success":
            return f"Currency conversion failed: {data.get('error-type', 'unknown error')}"

        rates = data.get("rates", {})
        rate = rates.get(to_currency.upper())
        if rate is None:
            return (
                f"Could not find rate from {from_currency.upper()} "
                f"to {to_currency.upper()}."
            )

        converted = amount * rate
        return (
            f"{amount} {from_currency.upper()} = {converted:.2f} {to_currency.upper()}"
            f" (rate: 1 {from_currency.upper()} = {rate:.4f} {to_currency.upper()})"
        )
