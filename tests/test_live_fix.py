"""23/12/2026: prezzo live perso per 5 minuti dopo un solo errore; scarto fermo a zero con operazioni già aperte."""
import pandas as pd
import pytest

from bot import data, main


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(data, "_live_fail_until", {})
    monkeypatch.setattr(data, "_live_fails", {})


def test_un_errore_non_spegne_il_prezzo(monkeypatch):
    clock, bad = [1000.0], [True]
    monkeypatch.setattr(data.time, "time", lambda: clock[0])

    def alt(p):
        if bad[0]:
            raise RuntimeError("rete")
        return 7300.0, pd.Timestamp("2026-12-23T13:00Z")
    monkeypatch.setattr(data, "_alt_quote", alt)
    assert data.live_quote("US500") is None
    bad[0] = False
    clock[0] += 1
    assert data.live_quote("US500")[0] == 7300.0
    bad[0] = True
    waits = []
    for _ in range(8):
        data.live_quote("US500")
        waits.append(round(data._live_fail_until["US500"] - clock[0], 3))
        clock[0] = data._live_fail_until["US500"] + 0.1
    assert waits[0] == 0 and waits[1] == 5 and max(waits) == 60 and waits == sorted(waits)


def test_valute_stessa_regola(monkeypatch):
    calls = []

    def get(*a, **k):
        calls.append(1)
        raise RuntimeError("rete")
    monkeypatch.setattr(data.requests, "get", get)
    data.live_quote("EURUSD"); data.live_quote("EURUSD")
    assert len(calls) == 2


def test_scarto_scoperto_con_operazione_aperta():
    b = main.Bot()
    p = {"pair": "US30", "entry": 50040.0, "sl": 49840.0, "sl_initial": 49840.0, "tp": 54040.0, "best_price": 50100.0, "side": "BUY"}
    b.state["open_positions"], b.study["open_positions"] = [], [p]
    b.state["live_offset"], b.state["live_diff"] = {"US30": 0.0}, {"US30": [40, 41, 39, 40]}
    assert b.live_offset("US30") == 40
    assert (p["entry"], p["sl"], p["sl_initial"], p["tp"], p["best_price"]) == (50000, 49800, 49800, 54000, 50060)
    b.state["live_diff"]["US30"] = [60, 60, 60, 60, 60]
    assert b.live_offset("US30") == 40 and p["entry"] == 50000       # poi resta fermo finché l'operazione è aperta
    b.study["open_positions"] = []
    assert b.live_offset("US30") == 60


def test_due_ore_strane_non_azzerano_lo_scarto():
    # numeri veri del DAX nella Fusione, 28/12/2026 alle 9: prima dava 0 e il bot comprava una rottura falsa
    d = [26.684, 31.184, 31.073, 8.295, -50.038, -29.705, 40.551, 37.973, 35.551]
    assert 30 <= main.robust_offset(d) <= 41
    assert 26432.1 - main.robust_offset(d) < 26420.6
    assert main.robust_offset([]) == main.robust_offset([40, 41]) == main.robust_offset([50, -20, 40]) == 0
    assert main.robust_offset([50, -50, 40, -40, 5, -5, 60]) == 0
    b = main.Bot()
    b.state["open_positions"], b.study["open_positions"] = [], []
    b.state["live_offset"], b.state["live_diff"] = {"GER40": 38.0}, {"GER40": [50, -50, 40, -40, 5, -5, 60]}
    assert b.live_offset("GER40") == 38.0
