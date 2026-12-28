"""Candela oraria in ritardo dalla fonte storica: il bot la ricostruisce col prezzo live (22/12/2026)."""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot import main as M  # noqa: E402


class Fake:
    log = staticmethod(lambda *a, **k: None)
    hour_px = {}


def h1_until(last_open):
    idx = pd.date_range(end=last_open, periods=50, freq="h", tz="UTC")
    return pd.DataFrame({"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0}, index=idx)


def run(now, lp, h1, diffs=(40, 41, 39, 40, 42)):
    f = Fake()
    f.now = pd.Timestamp(now).to_pydatetime()
    f.state = {"last_prices": {"GER40": lp}, "live_diff": {"GER40": diffs}}
    f._live_built, f._wait_real = {}, {}
    return M.Bot.with_live_bar(f, "GER40", h1)


def test_adds_bar_when_late_and_live_fresh():
    h1 = h1_until("2026-12-22 07:00Z")                       # manca la 08:00 (chiusa alle 09:00)
    out = run("2026-12-22 09:00:05Z", {"price": 102.5, "time": "2026-12-22T09:00:03Z", "live": True}, h1)
    assert out.index[-1] == pd.Timestamp("2026-12-22 08:00Z") and out["close"].iloc[-1] == 102.5
    assert out["high"].iloc[-1] == 102.5 and out["low"].iloc[-1] == 100.0 and len(out) == len(h1) + 1


def test_no_bar_when_already_there_or_stale_or_late():
    h1 = h1_until("2026-12-22 08:00Z")                       # candela già arrivata
    assert len(run("2026-12-22 09:00:05Z", {"price": 1, "time": "2026-12-22T09:00:03Z", "live": True}, h1)) == len(h1)
    h1 = h1_until("2026-12-22 07:00Z")
    assert len(run("2026-12-22 09:00:05Z", {"price": 1, "time": "2026-12-22T08:50:00Z", "live": True}, h1)) == len(h1)  # prezzo vecchio
    assert len(run("2026-12-22 09:10:00Z", {"price": 1, "time": "2026-12-22T09:09:59Z", "live": True}, h1)) == len(h1)  # troppo tardi
    assert len(run("2026-12-22 09:00:05Z", {"price": 1, "time": "2026-12-22T09:00:03Z"}, h1)) == len(h1)  # non live
    h1 = h1_until("2026-12-22 05:00Z")                       # buco più lungo di un'ora: non invento
    assert len(run("2026-12-22 09:00:05Z", {"price": 1, "time": "2026-12-22T09:00:03Z", "live": True}, h1)) == len(h1)


def test_scarto_non_sicuro_aspetta_la_candela_vera():
    h1 = h1_until("2026-12-22 07:00Z")
    lp = {"price": 25000.0, "time": "2026-12-22T09:00:03Z", "live": True}
    assert len(run("2026-12-22 09:00:05Z", lp, h1, [])) == len(h1)
    assert len(run("2026-12-22 09:00:05Z", lp, h1, [50, -50, 40, -40, 5, -5, 60])) == len(h1)
    assert len(run("2026-12-22 09:00:05Z", lp, h1, [2, -3, 1, 4, -2])) == len(h1) + 1       # quasi zero: niente da correggere
