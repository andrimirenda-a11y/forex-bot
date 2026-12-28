"""22/12/2026: storico preparato prima, allo scoccare dell'ora si scaricano solo i prezzi live."""
import pandas as pd

from bot import data, main

HOUR = pd.Timestamp("2026-12-22T14:00:00Z")


def setup(monkeypatch, now):
    clock = {"t": pd.Timestamp(now)}
    monkeypatch.setattr(main, "now_utc", lambda: clock["t"].to_pydatetime())
    monkeypatch.setattr(main.time, "time", lambda: clock["t"].timestamp())
    monkeypatch.setattr(main.telegram, "send", lambda *a, **k: True)
    monkeypatch.setattr(data, "news_calendar", lambda: [])
    calls = []

    def candles(sym, interval="1h", rng="60d"):
        calls.append((sym, interval))
        f = "1h" if interval == "1h" else "15min"
        end = clock["t"].floor("h") - pd.Timedelta(f)
        idx = pd.date_range(end=end, periods=1500, freq=f)
        return pd.DataFrame({"open": 1.0, "high": 1.01, "low": 0.99, "close": 1.0}, index=idx)
    monkeypatch.setattr(data, "candles", candles)
    monkeypatch.setattr(data, "live_quote", lambda p: (1.0 + clock["t"].minute * 1e-6, clock["t"]))
    b = main.Bot()
    b.log_items, b.settings["coppie_attive"] = [], list(main.PAIRS)
    b.state["last_bar"] = {}
    b.state["live_diff"] = {p: [0.0] * 5 for p in data.ALT_LIVE}
    return b, clock, calls


def test_all_ora_nessuno_scarico(monkeypatch):
    b, clock, calls = setup(monkeypatch, "2026-12-22T13:30:00Z")
    b.now = main.now_utc()
    assert b.load_prices()
    for _ in range(len(main.PAIRS) + 2):
        b.prepare()
    clock["t"] = HOUR + pd.Timedelta(seconds=3)
    assert b.all_ready()
    calls.clear()
    b.cycle(full=True)
    assert calls == []
    assert set(b.state["last_bar"].values()) == {"2026-12-22T13:00:00Z"} and len(b.state["last_bar"]) == len(main.PAIRS)
    assert not [x for x in b.log_items if "Errore" in x["msg"]]


def test_se_manca_qualcosa_scarica(monkeypatch):
    b, clock, calls = setup(monkeypatch, "2026-12-22T13:30:00Z")
    b.now = main.now_utc()
    b.load_prices()
    for _ in range(len(main.PAIRS) + 2):
        b.prepare()
    del b.h1_ready["US30"]
    clock["t"] = HOUR + pd.Timedelta(seconds=3)
    assert not b.all_ready()
    calls.clear()
    b.cycle(full=True)
    assert [c for c in calls if c[1] == "1h"] == [(main.PAIRS["US30"]["yahoo"], "1h")]
    assert len(b.state["last_bar"]) == len(main.PAIRS)


def test_orari(monkeypatch):
    def at(s):
        monkeypatch.setattr(main.time, "time", lambda: 7200 + s)
    at(1000); assert main.next_cycle_at(60) == 7200 + 1060 and not main.around_hour() and not main.near_hour()
    at(3550); assert main.next_cycle_at(60) == 7200 + 3603 and main.around_hour() and not main.near_hour()
    at(3580); assert main.near_hour()
    at(3600 + 5); assert main.near_hour() and main.around_hour()
    at(3600 + 200); assert not main.around_hour()
