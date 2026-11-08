"""Precision-safe market-data helpers shared by the Flask API and tests."""

from decimal import Decimal, InvalidOperation, ROUND_DOWN, localcontext
from datetime import datetime, timezone
import json
import math


def decimal_value(value, *, positive=False):
    """Parse a finite decimal from text/numbers; reject booleans and NaN/Infinity."""
    if isinstance(value, bool) or value is None:
        raise ValueError("A finite decimal value is required")
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("A finite decimal value is required")
    if not result.is_finite() or (positive and result <= 0):
        raise ValueError("A finite positive value is required" if positive else "A finite decimal value is required")
    return result


def raw_amount(value, decimals):
    """Convert a human-unit amount to raw integer units without float arithmetic."""
    if not isinstance(decimals, int) or decimals < 0 or decimals > 18:
        raise ValueError("Token decimals are out of range")
    amount = decimal_value(value)
    if amount <= 0:
        raise ValueError("Amount must be positive")
    scaled = amount * (Decimal(10) ** decimals)
    return int(scaled.to_integral_value(rounding=ROUND_DOWN))


def human_amount(raw, decimals):
    """Convert an integer raw amount to a Decimal human-unit amount."""
    if not isinstance(decimals, int) or decimals < 0 or decimals > 18:
        raise ValueError("Token decimals are out of range")
    if isinstance(raw, bool) or not str(raw).isdigit():
        raise ValueError("Raw amount must be a non-negative integer")
    return Decimal(raw) / (Decimal(10) ** decimals)


def simulated_fill_price(input_raw, output_raw, input_decimals, output_decimals):
    """Return output-token price in input-token units using raw Jupiter amounts."""
    input_amount = human_amount(input_raw, input_decimals)
    output_amount = human_amount(output_raw, output_decimals)
    if input_amount <= 0 or output_amount <= 0:
        raise ValueError("Quote amounts must be positive")
    with localcontext() as ctx:
        ctx.prec = 50
        return input_amount / output_amount


def validate_jupiter_quote(payload, input_mint, output_mint, input_raw, requested_at, now):
    """Validate a quote-only Swap API response and reject malformed/stale results."""
    if not isinstance(payload, dict):
        raise ValueError("Jupiter quote response is malformed")
    if payload.get("inputMint") != input_mint or payload.get("outputMint") != output_mint:
        raise ValueError("Jupiter quote returned different token mints")
    if str(payload.get("inAmount")) != str(input_raw):
        raise ValueError("Jupiter quote amount does not match the request")
    for name in ("inAmount", "outAmount"):
        value = payload.get(name)
        if isinstance(value, bool) or not str(value or "").isdigit() or int(value) <= 0:
            raise ValueError("Jupiter quote has an invalid %s" % name)
    if now - requested_at > 15 or now < requested_at:
        raise ValueError("Jupiter quote expired")
    if payload.get("transaction") not in (None, ""):
        raise ValueError("Jupiter returned a transaction where a quote-only response was expected")
    expires = payload.get("expireAt")
    if expires:
        try:
            if str(expires).isdigit():
                expiration = float(expires)
                if expiration > 10**12:
                    expiration /= 1000
            else:
                parsed_expiration = datetime.fromisoformat(str(expires).replace("Z", "+00:00"))
                if parsed_expiration.tzinfo is None:
                    parsed_expiration = parsed_expiration.replace(tzinfo=timezone.utc)
                expiration = parsed_expiration.timestamp()
        except (TypeError, ValueError, OverflowError):
            raise ValueError("Jupiter quote expiration timestamp is malformed")
        if expiration <= now:
            raise ValueError("Jupiter quote expired")
    impact = payload.get("priceImpactPct")
    if impact is not None:
        parsed = decimal_value(impact)
        if parsed < 0 or parsed > 1:
            raise ValueError("Jupiter quote price impact is invalid")
    elif payload.get("priceImpact") is not None:
        parsed = decimal_value(payload.get("priceImpact"))
        if abs(parsed) > 100:
            raise ValueError("Jupiter quote price impact is invalid")
    if payload.get("error") or payload.get("errorMessage"):
        raise ValueError("Jupiter quote is unavailable")
    return payload


def parse_sse_block(block):
    """Parse one SSE frame independent of event/data line ordering."""
    event_type = "message"
    data_lines = []
    for line in (block or "").replace("\r", "").split("\n"):
        if line.startswith("event:"):
            event_type = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].lstrip())
    if not data_lines:
        return event_type, None
    try:
        return event_type, json.loads("\n".join(data_lines))
    except (ValueError, TypeError):
        return event_type, None


def normalize_candles(rows):
    """Validate, sort, and de-duplicate OHLC data by its UTC timestamp."""
    candles = {}
    for row in rows or []:
        try:
            stamp = int(row["t"] if isinstance(row, dict) else row[0])
            if isinstance(row, dict):
                values = [row[k] for k in ("o", "h", "l", "c")]
            else:
                values = [row[i] for i in (1, 2, 3, 4)]
            o, h, low, close = [float(decimal_value(v, positive=True)) for v in values]
            if not all(math.isfinite(v) and v > 0 for v in (o, h, low, close)):
                continue
            if h < max(o, low, close) or low > min(o, h, close):
                continue
            candles[stamp] = {"t": stamp, "o": o, "h": h, "l": low, "c": close}
        except (KeyError, IndexError, TypeError, ValueError, OverflowError):
            continue
    return [candles[t] for t in sorted(candles)]
