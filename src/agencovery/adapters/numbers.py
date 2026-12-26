import math
from typing import Any

from agencovery.model import AgencoveryError, ErrorCode

FLOAT_KEY = "$float"


def encode_floats(value: Any) -> Any:
    # Sample: Encode {"price": 23.45}. Get {"price": {"$float": "23.45"}}. The integer 100 stays.
    # Sample: Encode NaN. Raise BAD_ARGUMENT. Encode a dict with the key "$float". Raise it too.
    if isinstance(value, float):
        if not math.isfinite(value):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "number is not finite")
        return {FLOAT_KEY: float.__repr__(value)}
    if isinstance(value, dict):
        if FLOAT_KEY in value:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, f"{FLOAT_KEY} is reserved")
        return {key: encode_floats(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [encode_floats(item) for item in value]
    return value


def decode_floats(value: Any) -> Any:
    # Sample: Decode {"price": {"$float": "23.45"}}. Get {"price": 23.45}.
    if isinstance(value, dict):
        if set(value) == {FLOAT_KEY} and isinstance(value[FLOAT_KEY], str):
            # Sample: The redactor changed the text to "[REDACTED].5". Get that text.
            try:
                return float(value[FLOAT_KEY])
            except ValueError:
                return value[FLOAT_KEY]
        return {key: decode_floats(item) for key, item in value.items()}
    if isinstance(value, list):
        return [decode_floats(item) for item in value]
    return value
