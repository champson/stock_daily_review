"""Only operator-authored diagnostics or a fixed status may enter a report."""
import re


class MarketDataError(ValueError):
    """Local validation message. Never construct from a provider exception or response."""


def public_error(exc):
    if isinstance(exc, MarketDataError):
        return str(exc)
    code = getattr(exc, "code", None) or getattr(getattr(exc, "response", None), "status_code", None)
    if type(code) is int and 100 <= code <= 599:
        return f"HTTP {code}"
    # Some adapters wrap HTTP failures in RuntimeError. Extract only the status.
    if isinstance(exc, (ValueError, RuntimeError)):
        message = str(exc)
        match = re.search(r"\bHTTP ([1-5][0-9]{2})\b", message)
        if match:
            return "HTTP " + match[1]
        # Fixed upstream status labels only. No arbitrary payload or path suffix.
        if re.fullmatch(r"stale|(?:provider|source|calendar|sector|period source) (?:failed|unavailable)", message):
            return message
    return type(exc).__name__
