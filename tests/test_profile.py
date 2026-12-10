"""Il secondo bot «Fusione» (BOT_PROFILE=fusion) non deve toccare il bot base."""
import importlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot import profile  # noqa: E402
import bot.main as M  # noqa: E402


def test_default_is_base():
    assert profile.NAME == "base" and not profile.FUSION and profile.TAG == ""


def test_fusion_profile(monkeypatch):
    monkeypatch.setenv("BOT_PROFILE", "fusion")
    try:
        importlib.reload(profile)
        assert profile.FUSION and "FUSIONE" in profile.TAG
        bot = M.Bot.__new__(M.Bot)
        bot.state, bot.settings = {"tg_chat_id": 1, "tg_offset": 5}, {}
        sent, polled = [], []
        monkeypatch.setattr(M.telegram, "send", lambda chat, text, **k: sent.append((chat, text)))
        monkeypatch.setattr(M.telegram, "enabled", lambda: True)
        monkeypatch.setattr(M.telegram, "updates", lambda off: polled.append(off) or [])
        bot.tell("ciao", public=True)
        assert sent == [(1, profile.TAG + "ciao")]          # solo a Drew, mai nel canale
        bot.handle_commands()
        assert polled == []                                  # i comandi li legge solo il bot base
    finally:
        monkeypatch.delenv("BOT_PROFILE")
        importlib.reload(profile)
    assert not profile.FUSION


def test_fusion_welcome_once(monkeypatch):
    monkeypatch.setenv("BOT_PROFILE", "fusion")
    try:
        importlib.reload(profile)
        bot = M.Bot.__new__(M.Bot)
        bot.state = {**M.default_state({"capitale_iniziale": 300}), "tg_chat_id": 1}
        bot.settings = {**M.DEFAULT_SETTINGS, "capitale_iniziale": 300, "strumenti_cfd_v1": True, "dax_v1": True,
                        "menu_v3": True, "canale_menu_v1": True, "canale_v1": True}
        bot.history, bot.signals, bot.equity_curve, bot.log_items = [], [], [], []
        sent = []
        monkeypatch.setattr(M.telegram, "send", lambda chat, text, **k: sent.append(text))
        monkeypatch.setattr(M.telegram, "enabled", lambda: True)
        bot.apply_settings()
        bot.apply_settings()
        assert len(sent) == 1 and sent[0].startswith(profile.TAG) and "300,00 €" in sent[0]
    finally:
        monkeypatch.delenv("BOT_PROFILE")
        importlib.reload(profile)


def test_nunzio_steps_and_signal():
    import pandas as pd
    from bot import broker, nunzio
    # stop a scatti: +15 pip -> stop a +5, +30 -> +15, mai indietro
    st = {"open_positions": [], "balance": 300.0}
    sizing = {"lots": 0.01, "risk_eur": 3, "pip_value_eur": 0.09, "margin_eur": 10}
    t0 = pd.Timestamp("2026-12-10 09:00", tz="UTC")
    pos = broker.open_position(st, "EURUSD", "BUY", 1.1000, 1.0975, 1.1050, sizing, 50, "x", t0,
                               {**nunzio.PARAMS, "pair": "EURUSD"})
    e = pos["entry"]
    idx = pd.date_range(t0, periods=4, freq="15min")
    c = pd.DataFrame({"open": [e, e, e, e], "high": [e + .0016, e + .0031, e + .0010, e + .0010],
                      "low": [e - .0001, e + .0006, e + .0017, e + .0016], "close": [e + .001] * 4}, index=idx)
    closed = broker.manage(st, {"EURUSD": c}, {"USD": 1.08, "EUR": 1.0}, idx[-1] + pd.Timedelta(minutes=15))
    assert not closed and abs(st["open_positions"][0]["sl"] - (e + .0015)) < 1e-9
    # segnale: rottura del massimo di 20 ore con la H4 sopra la media
    i = pd.date_range("2026-10-01", periods=600, freq="1h", tz="UTC")
    px = pd.Series(1.0 + 0.00002 * pd.RangeIndex(600), index=i)
    h1 = pd.DataFrame({"open": px, "high": px + 1e-4, "low": px - 1e-4, "close": px + 0.5e-4})
    h1.iloc[-1, h1.columns.get_loc("close")] += 0.01
    h1.iloc[-1, h1.columns.get_loc("high")] += 0.01
    b = nunzio.build(h1, {"pair": "EURUSD"})
    r = b.iloc[-1]
    assert r["signal"] == 1 and r["sl"] < r["entry"] and abs(r["tp"] - r["entry"] - 0.005) < 1e-9
