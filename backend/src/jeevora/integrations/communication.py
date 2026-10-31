import threading
from typing import Protocol

from jeevora.domain.enums import DeliveryStatus
from jeevora.infrastructure.models import Communication


class CommunicationAdapter(Protocol):
    """Outbound channel boundary. Only the simulated implementation exists in the prototype.

    `idempotency_key` is stable across retries of one outbox event. A real adapter passes it to the provider so a retry
    after a crash between "sent" and "recorded" cannot deliver twice. Raising means a transient failure (retried);
    returning FAILED means the provider reported a final delivery failure.
    """

    def send(
        self, communication: Communication, simulated_delivery: str | None, idempotency_key: str | None = None
    ) -> DeliveryStatus: ...


class SimulatedCommunicationAdapter:
    """Delivers nothing. Reports DELIVERED unless the reviewer asked to simulate a failure.

    Remembers the outcome per idempotency key, as a provider that honours the key would.
    """

    def __init__(self) -> None:
        self._outcomes: dict[str, DeliveryStatus] = {}
        self._lock = threading.Lock()

    def send(
        self, communication: Communication, simulated_delivery: str | None, idempotency_key: str | None = None
    ) -> DeliveryStatus:
        with self._lock:
            if idempotency_key is not None and idempotency_key in self._outcomes:
                return self._outcomes[idempotency_key]
            failed = simulated_delivery is not None and simulated_delivery.upper() == "FAILED"
            outcome = DeliveryStatus.FAILED if failed else DeliveryStatus.DELIVERED
            if idempotency_key is not None:
                self._outcomes[idempotency_key] = outcome
            return outcome
