from datetime import UTC, datetime, timedelta


class AdjustableClock:
    """UTC clock with an adjustable offset.

    The offset is non-zero only while the synthetic seeder builds backdated timelines (and in tests);
    it is always reset afterwards.
    """

    def __init__(self) -> None:
        self._offset = timedelta()

    def set_offset(self, offset: timedelta) -> None:
        self._offset = offset

    def reset(self) -> None:
        self._offset = timedelta()

    def now(self) -> datetime:
        return datetime.now(UTC) + self._offset
