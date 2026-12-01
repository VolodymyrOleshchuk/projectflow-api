"""Helpers for safe SQL substring filters."""


def literal_contains_pattern(value: str) -> str:
    """Build a substring LIKE pattern while treating wildcards as literals."""
    escaped = value.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{escaped}%"
