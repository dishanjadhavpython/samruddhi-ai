"""
NSE trading days and cash-market session state, for price polling and the pricer.
"""

from datetime import date, datetime, time, timedelta
from typing import Dict, Iterable, List
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
OPEN = time(9, 15)
CLOSE = time(15, 30)

# NSE equity-segment trading holidays (weekdays only). 2026 is from NSE's
# holiday circular; 15 Jan 2026 is missing from it but the exchange was closed
# (no index close that day). Add each new year when NSE publishes its list.
NSE_HOLIDAYS = {
    date(2026, 1, 15): "Market closed (special holiday)",
    date(2026, 1, 26): "Republic Day",
    date(2026, 3, 3): "Holi",
    date(2026, 3, 26): "Shri Ram Navami",
    date(2026, 3, 31): "Shri Mahavir Jayanti",
    date(2026, 4, 3): "Good Friday",
    date(2026, 4, 14): "Dr. Baba Saheb Ambedkar Jayanti",
    date(2026, 5, 1): "Maharashtra Day",
    date(2026, 5, 28): "Bakri Id",
    date(2026, 6, 26): "Muharram",
    date(2026, 9, 14): "Ganesh Chaturthi",
    date(2026, 10, 2): "Mahatma Gandhi Jayanti",
    date(2026, 10, 20): "Dussehra",
    date(2026, 11, 10): "Diwali Balipratipada",
    date(2026, 11, 24): "Prakash Gurpurb Sri Guru Nanak Dev",
    date(2026, 12, 25): "Christmas",
}


def holidays_between(start: date, end: date) -> List[date]:
    return sorted(d for d in NSE_HOLIDAYS if start <= d <= end)


def session_state(now: datetime, holidays: Iterable[date]) -> Dict:
    """Whether NSE is open now, why not if it isn't, and when it next opens."""
    closed_days = set(holidays)
    local = now.astimezone(IST)
    today = local.date()

    def trading_day(day: date) -> bool:
        return day.weekday() < 5 and day not in closed_days

    if not trading_day(today):
        reason = "weekend" if today.weekday() >= 5 else "holiday"
    elif local.time() < OPEN:
        reason = "before_open"
    elif local.time() >= CLOSE:
        reason = "after_close"
    else:
        reason = None

    next_day = today if reason == "before_open" else today + timedelta(days=1)
    while not trading_day(next_day):
        next_day += timedelta(days=1)

    return {
        "state": "open" if reason is None else "closed",
        "reason": reason,
        "closes_at": datetime.combine(today, CLOSE, IST).isoformat() if reason is None else None,
        "next_open": datetime.combine(next_day, OPEN, IST).isoformat() if reason is not None else None,
        "timezone": "Asia/Kolkata",
    }
