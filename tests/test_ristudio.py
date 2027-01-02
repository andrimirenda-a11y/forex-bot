"""23/12/2026: ristudio ogni 2 minuti di stop e take profit sugli indici (base: solo DAX)."""
import numpy as np
import pandas as pd

from bot import broker, main, ristudio
from research import ristudio_build

T = pd.Timestamp("2026-12-23T10:00:00Z")


class Fake:
    ans = (0.0, 0.0, 0.0)

    def choose(self, x):
        assert len(x) == 8 and np.isfinite(x).all()
        self.x = x
        return self.ans


def setup(monkeypatch, side="BUY"):
    monkeypatch.setattr(main.profile, "FUSION", True)
    b = main.Bot()
    b.log = lambda *a, **k: None
    b.said = []
    b.tell = lambda m, **k: b.said.append(m)
    d = 1 if side == "BUY" else -1
    p = {"id": "a", "pair": "GER40", "side": side, "entry": 26000.0, "sl": 26000.0 - d * 200, "sl_initial": 26000.0 - d * 200,
         "tp": 26000.0 + d * 4000, "trail": [1.5, 1.0], "strategy": "prova", "opened_at": "2026-12-23T08:00:00Z", "be_moved": False,
         "exit_at": "2026-12-23T20:00:00Z", "best_price": 26000.0 + d * 150, "risk_eur": 6.0, "breakeven_r": 0,
         "last_check": "2026-12-23T09:59:00Z", "last_tick": 0, "lots": 0.03, "pip_value_eur": 0.03, "realized_eur": 0}
    b.state["open_positions"] = [p]
    b.archive = Fake()
    at(b, T, 26000.0 + d * 100)
    k = int(T.timestamp() // 60)
    b.state["min_px"] = {"GER40": [[k - 120 + i, 26000.0 + d * i / 1.2] for i in range(121)]}
    p["rs_ctx"] = [26000.0, 400.0]
    return b, p, d


def at(b, t, price):
    b.now = t.to_pydatetime()
    b.state["last_prices"]["GER40"] = {"price": price, "time": t.isoformat(), "live": True}


def test_convinto_sposta_e_poi_torna_normale(monkeypatch):
    for side in ("BUY", "SELL"):
        b, p, d = setup(monkeypatch, side)
        b.archive.ans = (0.30, 0.5, 1.0)
        b.restudy()
        assert p["sl"] == 26000.0 and p["tp"] == 26000.0 + d * 300 and len(b.said) == 1      # 0,5R dietro, 1R avanti
        assert abs(b.archive.x[0] - 0.5) < 1e-9 and abs(b.archive.x[1] - 0.25) < 1e-9 and b.archive.x[2] == 10
        assert b.archive.x[3] > 0 and b.archive.x[4] > 0
        b.archive.ans = (0.9, 0.1, 0.0)
        b.restudy()                                                    # non sono passati 2 minuti
        assert p["rs_n"] == 1
        at(b, T + pd.Timedelta(minutes=3), 26000.0 + d * 90)
        b.state["min_px"]["GER40"] += [[int(T.timestamp() // 60) + i, 26000.0 + d * 90] for i in (1, 2, 3)]
        b.archive.ans = (0.15, 0.1, 0.0)                               # poco convinto: regola normale, stop mai indietro
        b.restudy()
        assert p["rs_n"] == 2 and p["tp"] == 26000.0 + d * 4000 and p["sl"] == 26000.0 and not p["chase"]


def test_insegue_solo_in_avanti():
    p = {"pair": "GER40", "side": "BUY", "entry": 26000.0, "sl": 25950.0, "be_moved": False, "chase": 0.25, "chase_px": 26000.0}
    t = T + pd.Timedelta(seconds=7)
    for px, sl in ((26100, 26050), (26060, 26050), (26200, 26150)):
        broker._chase(p, pd.Series({"high": px, "low": px, "live": t.timestamp()}), True, 200.0, t, t.to_pydatetime())
        assert p["sl"] == sl
    assert p["be_moved"]
    broker._chase(p, pd.Series({"high": 27000, "low": 26000, "live": float("nan")}), True, 200.0, T, t.to_pydatetime())
    assert p["sl"] == 26150                                            # una candela vecchia non conta


def test_take_profit_spostato_non_scatta_su_candele_di_prima():
    p = {"id": "a", "pair": "GER40", "side": "BUY", "entry": 26000.0, "sl": 25900.0, "sl_initial": 25800.0, "tp": 26100.0, "be_moved": False,
         "tp_moved": "2026-12-23T10:05:00Z", "opened_at": "2026-12-23T08:00:00Z", "last_check": "2026-12-23T10:05:00Z", "lots": 0.03,
         "score": 0, "risk_eur": 6, "pip_value_eur": 0.03, "breakeven_r": 0}
    st = {"open_positions": [p], "balance": 300.0}
    df = pd.DataFrame({"open": [26050.0], "high": [26150.0], "low": [26000.0], "close": [26020.0]}, index=[T])
    assert broker.manage(st, {"GER40": df}, {"USD": 1.07}, (T + pd.Timedelta(minutes=16)).to_pydatetime()) == []
    df2 = pd.concat([df, pd.DataFrame({"open": [26105.0], "high": [26105.0], "low": [26105.0], "close": [26105.0]}, index=[T + pd.Timedelta(minutes=15)])])
    assert broker.manage(st, {"GER40": df2}, {"USD": 1.07}, (T + pd.Timedelta(minutes=31)).to_pydatetime())[0]["result"] == "TP"


def test_niente_ristudio_sui_livelli(monkeypatch):
    b, p, d = setup(monkeypatch)
    b.archive.ans = (0.9, 0.1, 0.0)
    p["strategy"] = "livelli"
    b.restudy(); assert "rs" not in p


def test_esiti_e_storia():
    c = np.array([100.0, 101, 103, 102, 99])                           # rischio 2, compro a 100
    y = ristudio_build.outcomes(c[1:] + .5, c[1:] - .5, c[:-1], c, 1.0, 100.0, 2.0, 0.0, -1.0)
    assert y[0] == 0.75                                                # normale: massimo 1,75R, stop a 0,75R
    assert y[1] == 0.5 and y[2] == 1.0                                 # take profit a +0,5R e +1R
    assert ristudio.minute_moves([[i, 1.0] for i in range(50)], 50) is None
    a, h, v = ristudio.minute_moves([[i, float(i)] for i in range(121)], 120)
    assert (a, h, v) == (105.0, 60.0, 1.0)


def test_bot_base_solo_sul_dax(monkeypatch):
    """31/12/2026, chiesto da Dre: nel bot base il ristudio vale sul DAX, non su S&P 500 e Dow Jones."""
    b, p, d = setup(monkeypatch)
    monkeypatch.setattr(main.profile, "FUSION", False)
    b.archive.ans = (0.30, 0.5, 0.0)
    b.restudy()
    assert p["rs_n"] == 1 and p["sl"] == 26000.0 and p["rs_moved"]
    b, p, d = setup(monkeypatch)
    monkeypatch.setattr(main.profile, "FUSION", False)
    p["pair"] = "US30"
    b.state["last_prices"]["US30"], b.state["min_px"]["US30"] = b.state["last_prices"]["GER40"], b.state["min_px"]["GER40"]
    b.restudy()
    assert not p.get("rs_n") and p["sl"] == p["sl_initial"]
    assert set(ristudio.pairs(True)) == set(main.london.LIVE_PAIRS)
