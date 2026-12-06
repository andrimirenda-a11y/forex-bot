"""Prima di aprire controlla le notizie: il 4/12/2026 (dati sul lavoro USA alle 14:30 italiane) niente Dow Jones alle 13:45."""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bot import data  # noqa: E402
from bot import main as M  # noqa: E402

ORIG_CALENDAR = data.news_calendar   # altri test la sostituiscono: tengo quella vera


def test_fixed_events_and_block(monkeypatch):
    now = pd.Timestamp("2026-12-04 12:45", tz="UTC")
    ev = data.fixed_us_events(now)
    assert any(e["time"] == pd.Timestamp("2026-12-04 13:30", tz="UTC") for e in ev)
    b = M.Bot.__new__(M.Bot)
    b.now = now.to_pydatetime()
    assert b.news_block("US30", ev)          # entro 60 minuti dalla notizia: bloccato
    assert b.news_block("EURUSD", ev)
    assert not b.news_block("EURGBP", ev)    # niente dollaro: libero


def test_ecb_fallback_blocks_dax():
    now = pd.Timestamp("2026-12-17 12:45", tz="UTC")
    ev = data.fixed_us_events(now)
    assert any(e["currency"] == "EUR" and e["time"] == pd.Timestamp("2026-12-17 13:15", tz="UTC") for e in ev)
    b = M.Bot.__new__(M.Bot)
    b.now = now.to_pydatetime()
    assert b.news_block("GER40", ev) and not b.news_block("US30", [e for e in ev if e["currency"] == "EUR"])


def test_calendar_falls_back(monkeypatch):
    monkeypatch.setattr(data, "_news_online", lambda: [])
    ev = ORIG_CALENDAR()
    assert any("Payrolls" in e["title"] for e in ev)
