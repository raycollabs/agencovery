import json
from dataclasses import dataclass


@dataclass(frozen=True)
class RetryDecision:
    retry: bool
    delay_seconds: int
    reason: str


DEFAULT_TAXONOMY = {
    "rate_limited": {"retry": True, "max_attempts": 5, "base_delay_seconds": 2},
    "timeout": {"retry": True, "max_attempts": 3, "base_delay_seconds": 1},
    "invalid_request": {"retry": False, "max_attempts": 1, "base_delay_seconds": 0},
    "policy_refusal": {"retry": False, "max_attempts": 1, "base_delay_seconds": 0},
}


def load_taxonomy(text: str) -> dict[str, dict[str, int | bool]]:
    # Sample: Load {"timeout": {"retry": true, "max_attempts": 2, "base_delay_seconds": 1}}. Get it.
    data = json.loads(text)
    for name, row in data.items():
        if set(row) != {"retry", "max_attempts", "base_delay_seconds"} or not isinstance(name, str):
            raise ValueError(f"bad row {name}")
    return dict(data)


def decide_retry(
    taxonomy: dict[str, dict[str, int | bool]], error_class: str, attempt: int
) -> RetryDecision:
    # Sample: Error rate_limited on attempt 2 gives retry with delay 4 s. On attempt 5 gives stop.
    # Sample: An error class that the taxonomy does not know gives stop with reason unknown_class.
    row = taxonomy.get(error_class)
    if row is None:
        return RetryDecision(False, 0, "unknown_class")
    if not row["retry"]:
        return RetryDecision(False, 0, "not_retryable")
    if attempt >= int(row["max_attempts"]):
        return RetryDecision(False, 0, "attempts_used")
    return RetryDecision(True, int(row["base_delay_seconds"]) * 2 ** (attempt - 1), "retry")
