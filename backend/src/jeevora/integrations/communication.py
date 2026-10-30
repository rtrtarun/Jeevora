from typing import Protocol

from jeevora.domain.enums import DeliveryStatus
from jeevora.infrastructure.models import Communication


class CommunicationAdapter(Protocol):
    """Outbound channel boundary. Only the simulated implementation exists in the prototype."""

    def send(self, communication: Communication, simulated_delivery: str | None) -> DeliveryStatus: ...


class SimulatedCommunicationAdapter:
    """Delivers nothing. Reports DELIVERED unless the reviewer asked to simulate a failure."""

    def send(self, communication: Communication, simulated_delivery: str | None) -> DeliveryStatus:
        if simulated_delivery is not None and simulated_delivery.upper() == "FAILED":
            return DeliveryStatus.FAILED
        return DeliveryStatus.DELIVERED
