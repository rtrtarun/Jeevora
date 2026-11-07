"""Ports to the systems around the care loop (plan item P3.6). Each has a simulated implementation; a real adapter is
another class behind the same Protocol. Nothing here is called unless `JEEVORA_INTEGRATIONS_ENABLED` is set."""

import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    accepts_referrals: bool = True


@dataclass(frozen=True)
class Slot:
    provider_id: str
    start: datetime


class ResultFeedPort(Protocol):
    def fetch_new(self) -> list[dict[str, Any]]:
        """FHIR DiagnosticReport resources not seen before; each is mapped and ingested idempotently."""
        ...


class ReferralSystemPort(Protocol):
    def submit(self, referral_id: str, receiving_provider_id: str, idempotency_key: str) -> str:
        """Returns the receiving system's reference. The same key must never create a second referral."""
        ...


class SchedulingPort(Protocol):
    def find_slots(self, provider_id: str, not_before: datetime, limit: int = 3) -> list[Slot]: ...


class ProviderDirectoryPort(Protocol):
    def find(self, provider_id: str) -> Provider | None: ...


class SimulatedResultFeed:
    def __init__(self, reports: list[dict[str, Any]] | None = None) -> None:
        self._pending = list(reports or [])

    def fetch_new(self) -> list[dict[str, Any]]:
        out, self._pending = self._pending, []
        return out


class SimulatedReferralSystem:
    def __init__(self) -> None:
        self._references: dict[str, str] = {}
        self._lock = threading.Lock()

    def submit(self, referral_id: str, receiving_provider_id: str, idempotency_key: str) -> str:
        with self._lock:
            return self._references.setdefault(idempotency_key, f"SIM-REF-{len(self._references) + 1:05d}")


class SimulatedScheduling:
    def find_slots(self, provider_id: str, not_before: datetime, limit: int = 3) -> list[Slot]:
        first = (not_before + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        return [Slot(provider_id, first + timedelta(hours=i)) for i in range(limit)]


class SimulatedProviderDirectory:
    def __init__(self, providers: list[Provider] | None = None) -> None:
        self._providers = {p.id: p for p in providers or [Provider("PROV-001", "Simulated Clinic")]}

    def find(self, provider_id: str) -> Provider | None:
        return self._providers.get(provider_id)
