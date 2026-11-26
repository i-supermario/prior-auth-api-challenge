from datetime import UTC, datetime


def get_now() -> datetime:
    """The only place the current time is read. Tests override this dependency."""
    return datetime.now(UTC)
