"""Un'operazione di studio non seguita deve lasciare una riga nel registro (10/12/2026: USDCAD ed EURUSD sparite senza motivo)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bot import main as M  # noqa: E402


def _bot():
    b = M.Bot.__new__(M.Bot)
    b.log_items = []
    b.study = {"open_positions": [], "closed": [], "balance": 0.0}
    b.state = {"open_positions": [], "last_prices": {"EURUSD": {"price": 1.0800}}}
    return b


def test_study_skip_when_price_ran_is_logged():
    b = _bot()
    # SELL a 1.0850 con stop 1.0880 (rischio 30 pip): il prezzo è già a 1.0800 (+50 pip) -> non si segue
    assert b.open_study("EURUSD", "SELL", 1.0850, 1.0880, 1.0, {"score": 50}, {}, "test") is None
    assert b.study["open_positions"] == []
    assert any("già mosso troppo" in e["msg"] for e in b.log_items)


def test_study_skip_when_already_open_is_logged():
    b = _bot()
    b.state["open_positions"] = [{"pair": "EURUSD"}]
    assert b.open_study("EURUSD", "SELL", 1.0850, 1.0880, 1.0, {"score": 50}, {}, "test") is None
    assert any("già un'operazione aperta" in e["msg"] for e in b.log_items)
