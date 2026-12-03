"""Bounded parsing shared by the business modules."""
from datetime import datetime, timezone
import re


TOKEN = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
MIN_DATE = 946684800
MAX_DATE = 4102444799


def token(value, field):
    if not isinstance(value, str) or not TOKEN.fullmatch(value):
        raise ValueError(f"{field} must contain one lowercase identifier")
    return value


def integer(value, field, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{field} must be an integer between {minimum} and {maximum}")
    return value


def instant(value, field):
    if type(value) is int and MIN_DATE <= value <= MAX_DATE:
        return value
    if isinstance(value, str) and TIMESTAMP.fullmatch(value):
        parsed = datetime.fromisoformat(value[:-1]).replace(tzinfo=timezone.utc)
        return integer(int(parsed.timestamp()), field, MIN_DATE, MAX_DATE)
    raise ValueError(f"{field} must be a UTC timestamp or an integer epoch second")


def labels(value, field, max_count=32):
    if not isinstance(value, list) or len(value) > max_count:
        raise ValueError(f"{field} must be a list of at most {max_count} identifiers")
    result = [token(part, field) for part in value]
    if len(set(result)) != len(result):
        raise ValueError(f"{field} contains duplicate identifiers")
    return sorted(result)


def one_of(value, field, choices):
    if value not in choices:
        raise ValueError(f"{field} must be one of {', '.join(choices)}")
    return value


def number_map(value, field, minimum=1, maximum=100):
    if not isinstance(value, dict) or not value or len(value) > 16:
        raise ValueError(f"{field} must contain 1–16 named quantities")
    return {token(key, field): integer(amount, field, minimum, maximum)
            for key, amount in sorted(value.items())}


def span(value, field):
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(f"{field} must contain an ordered timestamp pair")
    start, end = (instant(part, field) for part in value)
    if start >= end:
        raise ValueError(f"{field} start must precede its end")
    return [start, end]
