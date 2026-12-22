from typing import Any, Protocol

from agencovery.model import AnchorReceipt


class AnchorSink(Protocol):
    def append(self, record: dict[str, Any]) -> AnchorReceipt: ...

    def get_receipt(self, tenant_ref: str, run_id: str, seq: int) -> AnchorReceipt | None: ...

    def list_receipts(self, tenant_ref: str, run_id: str) -> list[AnchorReceipt]: ...
