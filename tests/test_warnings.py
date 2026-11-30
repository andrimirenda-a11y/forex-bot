"""Gli intoppi passeggeri delle fonti prezzi non devono riempire il registro eventi."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bot.main import Bot  # noqa: E402


def make_bot(now):
    b = Bot.__new__(Bot)
    b.state, b.log_items, b.now = {}, [], now
    return b


def test_short_outage_is_silent():
    t0 = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)
    b = make_bot(t0)
    b.warn_once("m15-EURUSD", "occupata")
    b.now = t0 + timedelta(minutes=5)
    b.warn_once("m15-EURUSD", "occupata")
    assert b.log_items == []
    b.source_ok("m15-EURUSD")          # la fonte risponde di nuovo: si riparte da zero
    b.now = t0 + timedelta(minutes=40)
    b.warn_once("m15-EURUSD", "occupata")
    assert b.log_items == []


def test_long_outage_is_reported_once():
    t0 = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)
    b = make_bot(t0)
    b.warn_once("h1-XAUUSD", "occupata")
    b.now = t0 + timedelta(minutes=31)
    b.warn_once("h1-XAUUSD", "occupata")
    assert len(b.log_items) == 1 and b.log_items[0]["level"] == "warn"
    b.now = t0 + timedelta(minutes=60)
    b.warn_once("h1-XAUUSD", "occupata")
    assert len(b.log_items) == 1       # non ripetuto prima di 3 ore
