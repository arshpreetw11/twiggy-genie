"""Order state machine: PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY, DELIVERED or CANCELLED."""

from datetime import datetime, timedelta

FLOW = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")
CANCELLED = "CANCELLED"
CANCELLABLE = ("PLACED", "ACCEPTED")  # free until the kitchen starts cooking
ACTIVE = FLOW[:-1]


def build_schedule(
    placed_at: datetime,
    prep_minutes: int,
    travel_minutes: int,
    *,
    accept_seconds: float,
    prepare_seconds: float,
    seconds_per_minute: float,
) -> dict[str, str]:
    """When the simulator reaches each status. Fixed at placement, so restarts lose nothing."""
    preparing = placed_at + timedelta(seconds=prepare_seconds)
    out = preparing + timedelta(seconds=prep_minutes * seconds_per_minute)
    times = {
        "ACCEPTED": placed_at + timedelta(seconds=accept_seconds),
        "PREPARING": preparing,
        "OUT_FOR_DELIVERY": out,
        "DELIVERED": out + timedelta(seconds=travel_minutes * seconds_per_minute),
    }
    return {status: at.isoformat() for status, at in times.items()}


def due_transitions(
    status: str, schedule: dict[str, str], now: datetime
) -> list[tuple[str, datetime]]:
    """Statuses the order should have passed by `now`, oldest first."""
    if status not in ACTIVE:
        return []
    later = FLOW[FLOW.index(status) + 1 :]
    timed = [(s, datetime.fromisoformat(schedule[s])) for s in later]
    return [(s, at) for s, at in timed if at <= now]
