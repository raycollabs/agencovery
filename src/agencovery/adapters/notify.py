from typing import Any

from agencovery.model import AgencoveryError, ErrorCode

DEFAULT_CHANNEL = "agencovery_runs"
CHANNEL_MAX_CHARS = 63


class PgNotifyHint:
    def __init__(self, connection: Any, channel: str = DEFAULT_CHANNEL) -> None:
        # Sample: Make a hint for channel "agencovery_runs". Make one for "a b". Raise BAD_ARGUMENT.
        if not channel.isidentifier() or len(channel) > CHANNEL_MAX_CHARS:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "channel")
        self._connection = connection
        self._channel = channel

    def __call__(self, tenant: str, run_id: str) -> None:
        # Sample: Send the hint for R-TRADE-0042. The payload has the run id only.
        with self._connection.cursor() as cur:
            cur.execute("SELECT pg_notify(%s, %s)", (self._channel, run_id))
        self._connection.commit()
