"""Rotture contro il trend (17/12/2026): solo sulla carta, mai insieme a un segnale vero, stop dall'altro lato del range."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot import london  # noqa: E402

RES = Path(__file__).resolve().parent.parent / "research"


def load(pair):
    df = pd.read_csv(RES / f"h1_{pair}.csv.gz", index_col=0, parse_dates=True)
    df.index = pd.to_datetime(df.index, utc=True)
    return df[["open", "high", "low", "close"]].sort_index()


def test_controtrend_columns():
    for pair in ("US500", "US30", "GER40"):
        b = london.build(load(pair))
        ct = b[b["ct_signal"] != 0]
        assert len(ct) > 20
        assert (b.loc[b["ct_signal"] != 0, "signal"] == 0).all()           # mai insieme al segnale vero
        assert (ct["ct_signal"] == -ct["dtrend"]).all()                   # sempre contro il trend
        buy = ct[ct["ct_signal"] == 1]
        sell = ct[ct["ct_signal"] == -1]
        assert np.allclose(buy["ct_sl"], buy["range_lo"]) and (buy["ct_tp"] > buy["entry"]).all()
        assert np.allclose(sell["ct_sl"], sell["range_hi"]) and (sell["ct_tp"] < sell["entry"]).all()
        day = b.index.tz_convert(london.TZ).normalize()
        both = ((b["signal"] != 0) | (b["ct_signal"] != 0)).groupby(day).sum()
        assert both.max() <= 1                                           # al massimo una rottura al giorno
