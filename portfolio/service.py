"""Application use case, independent of broker and presentation frameworks."""

from threading import Lock
from typing import Protocol

from .domain import Snapshot


class PositionSource(Protocol):
    def fetch(
        self, known_stock_contract_ids: frozenset[int] = frozenset()
    ) -> Snapshot: ...


class SnapshotRepository(Protocol):
    def replace(self, snapshot: Snapshot) -> None: ...
    def load(self) -> Snapshot | None: ...
    def list_stock_contract_ids(self) -> frozenset[int]: ...


class RefreshService:
    def __init__(self, source: PositionSource, repository: SnapshotRepository):
        self.source = source
        self.repository = repository
        self._lock = Lock()

    def refresh(self) -> None:
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("A refresh is already running.")
        try:
            known_stock_contract_ids = self.repository.list_stock_contract_ids()
            self.repository.replace(
                self.source.fetch(known_stock_contract_ids)
            )
        finally:
            self._lock.release()
