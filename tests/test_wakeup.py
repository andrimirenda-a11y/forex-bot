"""23/12/2026: ripartendo il bot scaricava per 10 minuti senza controllare gli stop delle operazioni aperte."""
import pandas as pd

from bot import data, main


def test_stop_controllato_mentre_scarica(monkeypatch):
    clock = {"t": pd.Timestamp("2026-12-23T10:31:00Z")}
    monkeypatch.setenv("FAST_SECONDS", "5")
    monkeypatch.setattr(main, "now_utc", lambda: clock["t"].to_pydatetime())
    monkeypatch.setattr(main.time, "time", lambda: clock["t"].timestamp())
    b = main.Bot()
    b.log = lambda *a, **k: None
    b.tell = lambda *a, **k: None
    closed = []
    b.study = {"open_positions": [], "closed": []}
    b.state["rates"] = {"USD": 1.07}
    b.state["open_positions"] = [{
        "id": "a", "pair": "US30", "side": "BUY", "entry": 50000.0, "sl": 49800.0, "sl_initial": 49800.0, "tp": 54000.0, "lots": 0.01,
        "lots_initial": 0.01, "be_moved": False, "opened_at": "2026-12-23T08:00:00Z", "last_check": "2026-12-23T10:30:00Z", "score": 0,
        "risk_eur": 2, "pip_value_eur": 0.01, "breakeven_r": 0, "trail": [1.5, 1.0], "strategy": "prova", "margin_eur": 1}]
    monkeypatch.setattr(b, "manage_study", lambda: None)
    real = main.broker.manage

    def manage(*a):
        out = real(*a)
        closed.extend((c["result"], clock["t"]) for c in out)
        return []
    monkeypatch.setattr(main.broker, "manage", manage)
    n = [0]
    monkeypatch.setattr(data, "live_quote", lambda p: (49900.0 - 60 * n[0], clock["t"]) if p == "US30" else None)

    def slow(*a, **k):
        n[0] += 1
        clock["t"] += pd.Timedelta(seconds=30)
        raise RuntimeError("fonte occupata")
    monkeypatch.setattr(data, "candles", slow)
    b.load_prices()
    assert closed and closed[0][0] == "SL" and closed[0][1] <= pd.Timestamp("2026-12-23T10:33:00Z")
