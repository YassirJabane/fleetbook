from datetime import datetime, timezone
from zoneinfo import ZoneInfo

ROME_TZ = ZoneInfo("Europe/Rome")


def now_rome() -> datetime:
    """Restituisce la data/ora corrente nel fuso orario Europe/Rome."""
    return datetime.now(ROME_TZ)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def to_rome(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=ROME_TZ)
    return dt.astimezone(ROME_TZ)


def format_it_dt(dt: datetime | None) -> str:
    if dt is None:
        return "-"
    local = to_rome(dt)
    assert local is not None
    return local.strftime("%d/%m/%Y %H:%M")


def format_it_date(dt: datetime | None) -> str:
    if dt is None:
        return "-"
    local = to_rome(dt)
    assert local is not None
    return local.strftime("%d/%m/%Y")
