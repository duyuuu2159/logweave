"""Stream, filter and chronologically merge incident logs."""

from .core import Event, LogError, events, merge, parse_time, select, shift

__version__ = "0.1.0"
__all__ = ["Event", "LogError", "events", "merge", "parse_time", "select", "shift"]
