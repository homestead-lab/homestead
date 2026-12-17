"""Validate Kubernetes memory requests and optional per-container limits."""
from decimal import ROUND_CEILING, Decimal, InvalidOperation
import re


_SUFFIXES = {"": Decimal(1), "n": Decimal("0.000000001"),
             "u": Decimal("0.000001"), "m": Decimal("0.001")}
for _power, _letter in enumerate("kMGTPE", 1):
    _SUFFIXES[_letter] = Decimal(1000) ** _power
    _SUFFIXES[_letter.upper() + "i"] = Decimal(1024) ** _power
_SUFFIXES["Ki"] = Decimal(1024)
_SUFFIXES["K"] = Decimal(1000)  # Accept the familiar spelling as well as Kubernetes' k.
_QUANTITY = re.compile(r"^(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(Ki|Mi|Gi|Ti|Pi|Ei|[kKMGTPE]|[num])?$")


def quantity_bytes(value):
    """Any Kubernetes quantity as whole bytes, rounded up as Kubernetes rounds
    a quantity's value; 0 when it is not one. Every suffix, including the k and
    m forms the API server stores some sizes in (1.1Gi as 1181116006400m, 1.5M
    as 1500k) (#20-8). K is read as 1000, as bytes_for does."""
    match = _QUANTITY.fullmatch(str(value or "").strip())
    if not match:
        return 0
    try:
        number = Decimal(match.group(1))
        # Past 2**63 - 1 bytes, as bytes_for: a huge exponent is refused before
        # the arithmetic, which would otherwise take seconds or overflow.
        if number.adjusted() > 30:
            return 0
        amount = number * _SUFFIXES[match.group(2) or ""]
        if amount > 2**63 - 1:
            return 0
        return int(amount.to_integral_value(rounding=ROUND_CEILING))
    except (ArithmeticError, KeyError):
        return 0


def bytes_for(value, label="memory"):
    """Return a positive byte quantity, or None for an unset optional field."""
    value = str(value or "").strip()
    if not value:
        return None
    match = _QUANTITY.fullmatch(value)
    if not match:
        raise ValueError(f"{label} must be a positive size such as 128Mi or 2Gi")
    try:
        amount = Decimal(match.group(1)) * _SUFFIXES[match.group(2) or ""]
    except (InvalidOperation, KeyError) as error:
        raise ValueError(f"{label} must be a positive size such as 128Mi or 2Gi") from error
    if amount <= 0 or amount > 2**63 - 1:
        raise ValueError(f"{label} is outside the supported positive memory range")
    # Less than a mebibyte is a slip, not a size: "390m" is 0.39 bytes in
    # Kubernetes and a bare "390" is 390 bytes - both mean 390Mi (#311).
    if amount < 1024 ** 2:
        raise ValueError(f"{label} {value} is less than 1 MiB. Did you mean {match.group(1)}Mi?")
    return amount


def validate(request, limit, name="container"):
    """Preserve optional limits, but never submit a ceiling below the request."""
    requested = bytes_for(request, f"{name} memory reserved")
    maximum = bytes_for(limit, f"{name} memory max")
    if requested is not None and maximum is not None and maximum < requested:
        raise ValueError(f"{name}: memory max must be at least the memory reserved ({request})")
    return requested, maximum
