"""Application use case, independent of broker and presentation frameworks."""

from threading import Lock
from typing import Protocol

from .domain import Snapshot


class PositionSource(Protocol):
    def fetch(self) -> Snapshot: ...


class SnapshotRepository(Protocol):
    def replace(self, snapshot: Snapshot) -> None: ...
    def load(self) -> Snapshot | None: ...


class RefreshService:
    def __init__(self, source: PositionSource, repository: SnapshotRepository):
        self.source = source
        self.repository = repository
        self._lock = Lock()

    def refresh(self) -> None:
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("A refresh is already running.")
        try:
            self.repository.replace(self.source.fetch())
        finally:
            self._lock.release()
