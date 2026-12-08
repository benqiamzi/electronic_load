from dataclasses import dataclass
from datetime import datetime, timezone
from time import monotonic_ns
from typing import Any


@dataclass(frozen=True, slots=True)
class PrototypeTestEvent:
    session_id: str
    sequence: int
    source: str
    event_type: str
    timestamp_utc: str
    timestamp_monotonic_ns: int
    device_timestamp_us: int | None
    payload: dict[str, Any]


def host_timestamp() -> tuple[int, str]:
    return monotonic_ns(), datetime.now(timezone.utc).isoformat()
