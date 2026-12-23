"""Shared explicit-input validation for independent calculation modules."""
import math


class Missing(ValueError):
    def __init__(self, names):
        self.names = names


def fields(p, required):
    if not isinstance(p, dict):
        raise ValueError('parameters must be an object')
    unknown = set(p) - set(required)
    if unknown:
        raise ValueError('unknown parameters: ' + ', '.join(sorted(unknown)))
    return [key for key in required if p.get(key) is None]


def number(p, key, *, positive=False, maximum=None):
    value = p[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'{key}: expected a JSON number')
    if not math.isfinite(value) or value < 0 or (positive and value == 0):
        raise ValueError(f'{key}: expected finite {"positive" if positive else "nonnegative"} number')
    if maximum is not None and value > maximum:
        raise ValueError(f'{key}: exceeds {maximum}')
    return value


def text(p, key):
    value = p[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{key}: expected nonempty text')
    return value
