"""Canonical fingerprints for stored detour offer evidence."""

import json
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from hashlib import sha256


def _encode(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal) and value.is_finite():
        sign, digits, exponent = value.as_tuple()
        if not any(digits):
            return 0, (0,), 0
        end = len(digits)
        while digits[end - 1] == 0:
            end -= 1
        return sign, digits[:end], exponent + len(digits) - end
    raise TypeError("Invalid detour offer fingerprint input")


def detour_fingerprint(scope: str, values: Mapping[str, object]) -> str:
    content = json.dumps((scope, dict(values)), sort_keys=True, separators=(",", ":"), default=_encode, allow_nan=False)
    return sha256(content.encode("ascii")).hexdigest()
