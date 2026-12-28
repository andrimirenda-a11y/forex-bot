"""22/12/2026: allo scoccare dell'ora la fonte storica è lenta e il bot restava fermo 5-8 minuti a scaricare:
niente controllo degli stop (uno chiuso a -1,32R invece di -1R) e ingressi in ritardo."""
import pandas as pd
import pytest

from bot import data, duka, main

T0 = pd.Timestamp("2026-12-22T13:00:05Z")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(duka, "_MISSING", {})
    monkeypatch.setattr(duka, "_fresh_fail_until", 0.0, raising=False)


def test_file_appena_uscito_non_blocca(monkeypatch, tmp_path):
    """Server occupato sul file dell'ora appena finita: un solo tentativo, nessuna attesa, niente errore."""
    calls, slept = [], []

    class R:
        status_code = 503
    monkeypatch.setattr(duka, "CACHE", tmp_path)
    monkeypatch.setattr(duka._session, "get", lambda u, timeout: calls.append(timeout) or R())
    monkeypatch.setattr(duka.time, "sleep", slept.append)
    now = T0.to_pydatetime()
    h = pd.Timestamp("2026-12-22T12:00Z").to_pydatetime()
    for sym in ("EURUSD", "GBPUSD", "USA30IDXUSD", "DEUIDXEUR"):
        assert duka.hour_ticks(sym, h, now) is None
    assert slept == []
    assert len(calls) <= 2 and max(calls) <= 5      # dopo due rifiuti di fila non insiste sugli altri strumenti


def test_file_vecchio_ritenta(monkeypatch, tmp_path):
    calls = []

    class R:
        status_code = 503
    monkeypatch.setattr(duka, "CACHE", tmp_path)
    monkeypatch.setattr(duka._session, "get", lambda u, timeout: calls.append(1) or R())
    monkeypatch.setattr(duka.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError):
        duka.hour_ticks("EURUSD", pd.Timestamp("2026-12-22T08:00Z").to_pydatetime(), T0.to_pydatetime())
    assert len(calls) >= 3


def make_bot(monkeypatch):
    b = main.Bot()
    b.log = lambda *a, **k: None
    b.tell = lambda *a, **k: None
    return b


def test_stop_controllati_durante_lo_scarico(monkeypatch):
    b = make_bot(monkeypatch)
    n = []
    clock = [1000.0]
    monkeypatch.setenv("FAST_SECONDS", "5")
    monkeypatch.setattr(main.time, "time", lambda: clock[0])
    monkeypatch.setattr(b, "quick_check", lambda: n.append(clock[0]) or True)
    b._last_fast = 1000.0
    b.rates = {"USD": 1.07}

    def slow(*a, **k):
        clock[0] += 20
        raise RuntimeError("fonte occupata")
    monkeypatch.setattr(data, "candles", slow)
    monkeypatch.setattr(data, "live_quote", lambda p: None)
    b.state["open_positions"] = [{"pair": "US30"}]
    b.load_prices()
    assert len(n) >= 15                             # un controllo tra uno strumento e l'altro


def test_indici_per_primi():
    order = main.scan_order()
    assert set(order[:3]) == main.london.LIVE_PAIRS and set(order) == set(main.PAIRS) and len(order) == len(main.PAIRS)


def test_candela_live_con_massimi_e_minimi_visti(monkeypatch):
    b = make_bot(monkeypatch)
    idx = pd.date_range("2026-12-22T06:00Z", periods=6, freq="1h")
    h1 = pd.DataFrame({"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0}, index=idx)
    for t, p in (("12:01", 100.5), ("12:20", 104.0), ("12:40", 97.0), ("12:59:30", 100.2)):
        b.note_quote("US30", p, pd.Timestamp(f"2026-12-22T{t}Z"))
    b.now = T0.to_pydatetime()
    b.state["last_prices"]["US30"] = {"price": 100.3, "time": "2026-12-22T13:00:04Z", "live": True}
    b._live_bars = []
    b.state["live_diff"] = {"US30": [40, 41, 39]}
    bar = b.with_live_bar("US30", h1).iloc[-1]
    assert (bar["high"], bar["low"], bar["close"]) == (104.0, 97.0, 100.3)


def test_scarto_tra_prezzo_live_e_candela_vera(monkeypatch):
    b = make_bot(monkeypatch)
    b.state["open_positions"], b.study["open_positions"] = [], []
    feed = {}
    monkeypatch.setattr(data, "live_quote", lambda p: feed.get(p))
    h0 = pd.Timestamp("2026-12-22T07:00Z")
    idx = pd.date_range(h0, periods=8, freq="1h")
    h1 = pd.DataFrame({"open": 50000.0, "high": 50000.0, "low": 50000.0, "close": 50000.0}, index=idx)
    half = main.PAIRS["US30"]["spread"] * main.PAIRS["US30"]["pip"] / 2
    for k, d in enumerate((50, 48, 53)):
        end = h0 + pd.Timedelta(hours=k + 1)
        feed["US30"] = (50000.0 + d + half, end - pd.Timedelta(seconds=20)); b.quote("US30")
        feed["GER40"] = (25000.0 + d, end - pd.Timedelta(minutes=30)); b.quote("GER40")   # troppo prima: non vale
        b.measure_diff("US30", h1); b.measure_diff("US30", h1); b.measure_diff("GER40", h1)
    assert b.state["live_diff"]["US30"] == [50, 48, 53] and not b.state["live_diff"].get("GER40")
    t = h0 + pd.Timedelta(hours=4)
    feed["US30"] = (50150.0, t)
    assert b.quote("US30")[0] == 50100.0
    # con un'operazione aperta lo scarto non cambia
    b.state["open_positions"] = [{"pair": "US30"}]
    b.state["live_diff"]["US30"] = [80, 80, 80]
    assert b.quote("US30")[0] == 50100.0
    b.state["open_positions"] = []
    assert b.quote("US30")[0] == 50070.0
    # scarto che salta di qua e di là: resta l'ultimo buono
    b.state["live_diff"]["US30"] = [50, -20, 40]
    assert b.quote("US30")[0] == 50070.0
    # prezzo fermo da più di 10 minuti: non è vivo
    feed["US30"] = (50150.0, t + pd.Timedelta(minutes=11))
    assert b.quote("US30") is None
    # le valute non si correggono mai
    b.state["live_diff"]["EURUSD"] = [0.001] * 5
    feed["EURUSD"] = (1.07, t)
    assert b.quote("EURUSD")[0] == 1.07
