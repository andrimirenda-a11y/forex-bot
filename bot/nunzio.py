"""Metodo di Nunzio per le valute (solo nel bot «🧬 Fusione», vedi bot/profile.py).

Ricopiato dal suo EA MT5 «TN_MT5_Multivaluta_R3» (letto come testo, mai eseguito):
* segnale sulla candela H1 appena chiusa: chiusura sopra il massimo delle 20 H1 precedenti e ultima H4 chiusa
  sopra la sua media esponenziale a 50 (vendita: tutto al contrario);
* stop a 2 volte l'ATR14 dell'ultima H1 chiusa, niente tetto al guadagno (vedi sotto);
* stop "a scatti": a +15 pip di guadagno lo stop va a +5, a +30 pip va a +15, poi sale ancora ogni 15 pip
  (+45 → +30, +60 → +45...), chiesto da Drew il 23/12/2026 al posto del take profit fisso a 50 pip.
  Su 7.700 operazioni: 2018-22 -199R invece di -248R, 2023-24 -96R invece di -99R (perde un po' meno, resta in perdita);
* una sola posizione sulle valute alla volta; stop sulle valute per il resto del giorno dopo -2% di perdite;
* le H4 sono quelle del broker (giorno che cambia alle 17:00 di New York), come in MT5.

Differenze volute (10/12/2026): rischio 1% per operazione, metà di quello degli indici (lui 0,5%: con 300 € e lo
0,5% quasi tutte le operazioni sarebbero sotto il lotto minimo; il 2% pieno, con un metodo che nei test perde,
svuoterebbe il conto in pochi mesi), niente blocco permanente al -5% dal
massimo (a lui ha fermato l'EA per mesi), solo le coppie che il bot già segue (manca NZD/USD).

Sui dati suoi questo metodo perdeva (circa -2,5/-3 pip a operazione): qui lo si prova dal vivo con soldi finti.
"""
import numpy as np
import pandas as pd

from .config import PAIRS

NAME = "Metodo di Nunzio (rottura 20 ore + media H4)"
PAIRS_NZ = ("EURUSD", "GBPUSD", "AUDUSD", "USDJPY", "USDCHF")
LOOKBACK = 20
EMA_H4 = 50
ATR_N = 14
SL_ATR = 2.0
TP_PIPS = 500.0                           # tetto lontano: di fatto chiude sempre lo stop che sale
STEP_EVERY = 15.0                         # dopo l'ultimo scatto se ne crea uno nuovo ogni 15 pip
STEPS = [(15.0, 5.0), (30.0, 15.0)]       # (guadagno in pip, stop bloccato a +pip)
DAILY_LOSS_PCT = 2.0
ON_ACCOUNT = True                         # Drew (28/12/2026): la Fusione deve avere sia gli indici sia le valute. False = solo carta
RISK_MULT = 0.5                           # metà del rischio del conto: 1% invece del 2% degli indici
PARAMS = {"breakeven_r": 0, "steps": STEPS, "step_every": STEP_EVERY}


def _h4_close_ema(h1: pd.DataFrame):
    """Chiusura e EMA50 dell'ultima H4 *chiusa* del broker (ora server = New York + 7h), per ogni H1."""
    srv = h1.index.tz_convert("America/New_York").tz_localize(None) + pd.Timedelta(hours=7)
    key = srv.floor("4h")
    h4 = h1["close"].groupby(key).last()
    ema = h4.ewm(span=EMA_H4, adjust=False).mean()
    # una H4 è chiusa quando è chiusa la sua ultima H1: per la H1 che inizia in `srv` contano le H4 finite
    # entro la sua chiusura (srv + 1h)
    end = h4.index + pd.Timedelta(hours=4)
    pos = np.searchsorted(end.values, (srv + pd.Timedelta(hours=1)).values, side="right") - 1
    ok = pos >= 0
    c = np.where(ok, h4.values[np.clip(pos, 0, None)], np.nan)
    e = np.where(ok, ema.values[np.clip(pos, 0, None)], np.nan)
    return c, e


def build(h1: pd.DataFrame, params: dict | None = None) -> pd.DataFrame:
    """Colonne per il bot: signal (+1/-1/0), entry, sl, tp, score, nz_score. Usa solo candele chiuse.
    params deve contenere "pair" (serve il valore del pip per il tetto in pip)."""
    df = h1[["open", "high", "low", "close"]].copy()
    hi = df["high"].rolling(LOOKBACK).max().shift(1)
    lo = df["low"].rolling(LOOKBACK).min().shift(1)
    prev_c = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev_c).abs(), (df["low"] - prev_c).abs()], axis=1).max(axis=1)
    atr = tr.rolling(ATR_N).mean()                     # come iATR di MT5 (media semplice)
    c4, e4 = _h4_close_ema(df)
    buy = (df["close"] > hi) & (c4 > e4)
    sell = (df["close"] < lo) & (c4 < e4)
    sig = np.where(buy, 1, np.where(sell, -1, 0))
    df["signal"] = sig
    df["atr"] = atr
    df["nz_hi"], df["nz_lo"], df["nz_up"] = hi, lo, np.nan_to_num(np.sign(np.asarray(c4, float) - np.asarray(e4, float)))
    df["entry"] = df["close"]
    d = pd.Series(sig, index=df.index)
    df["sl"] = df["close"] - d * SL_ATR * atr
    df["tp"] = df["close"] + d * TP_PIPS * PAIRS[(params or {})["pair"]]["pip"]
    excess = np.where(sig == 1, df["close"] - hi, np.where(sig == -1, lo - df["close"], 0.0))
    df["nz_score"] = excess / atr
    df["score"] = 50
    df.loc[~(atr > 0), "signal"] = 0
    return df


def describe(row: pd.Series, side: int) -> str:
    return (f"Metodo di Nunzio: la candela oraria ha chiuso {'sopra il massimo' if side == 1 else 'sotto il minimo'} "
            f"delle 20 ore prima e la media a 4 ore va nella stessa direzione. Stop a 2 volte il movimento medio "
            f"orario, stop a scatti (+15 pip → +5, +30 pip → +15, poi sale ogni 15 pip) e nessun tetto al guadagno. Nessuna chiusura a orario.")
