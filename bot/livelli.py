"""Aggiunta IN PROVA (V4): rottura di livelli giornalieri sugli indici (S&P 500, Dow Jones, DAX).

Decisa da Drew l'11/12/2026 come aggiunta al breakout di Londra, con 1R a operazione. Studio e controlli:
research/drew_method/MIGLIORA.txt (Parte 1) e research/drew_method/V4_CHECK.txt (nota di implementazione, 17 punti).
Non ha passato la soglia statistica prefissata (t sviluppo 2,24 < 2,5): beneficio atteso piccolo, circa +0,1R a
settimana sul sistema; va seguita dal vivo separatamente dal London (strategy "livelli").

Regole (candele orarie chiuse, UTC; giorni come bot/london.py: giorno UTC con almeno 12 candele):
1. "ieri" = ultima giornata valida prima del giorno UTC della candela; ATR giornaliero = media SEMPLICE dei true range
   degli ultimi 14 giorni validi; trend = pendenza della media a 50 giorni (SMA50 di ieri - SMA50 di 5 giorni prima):
   > 0 solo acquisti, < 0 solo vendite, 0 o non calcolabile niente.
2. Swing D1 (2 giorni per lato) tra 60 e 3 giorni validi fa; prezzi di massimi e minimi messi insieme e raggruppati
   (gruppo largo al massimo 0,25 x ATR giornaliero, almeno 2 prezzi) = zone. Resistenze: zone tutte sopra la chiusura
   di ieri; supporti: zone tutte sotto.
3. Finestre: candele che aprono alle 07-10 e alle 13-15 di Londra.
4. Rottura: chiusura oltre zona + 0,1 x ATR orario (14 candele prima di quella del segnale) e chiusura precedente
   non ancora oltre; più zone insieme -> quella più lontana nel verso del trend.
5. Stop dall'altro lato della zona + 0,25 x ATR giornaliero; se il rischio supera 1,5 x ATR giornaliero niente
   (e il giorno resta libero). Al massimo un segnale al giorno (data di Londra) per indice: il giorno si consuma
   anche se poi il bot lo scarta all'ingresso.
6. Uscite come il London dal vivo: stop che segue il prezzo (a +1,5R, 1R dietro), tetto TP_R, chiusura alle 20:00
   di Londra dello stesso giorno. Mai posizioni la notte.
"""
import numpy as np
import pandas as pd

from . import london

NAME = "Rottura di livelli giornalieri (indici, in prova)"
PAIRS = ("US500", "US30", "GER40")
TZ = london.TZ
MIN_DAY_HOURS = london.MIN_DAY_HOURS
LOOK = 60                    # finestra degli swing in giorni validi
SWING_K = 2
ATR_D, ATR_H = 14, 14
SMA_N, SLOPE_LAG = 50, 5
ZONE_TOL = 0.25              # x ATR giornaliero
BREAK_BUF = 0.1              # x ATR orario
STOP_BUF = 0.25              # x ATR giornaliero
MAX_RISK_ATR = 1.5           # x ATR giornaliero
WINDOW_HOURS = (7, 8, 9, 10, 13, 14, 15)   # ora di APERTURA della candela, Londra
EXIT_HOUR = london.EXIT_HOUR
TP_R = london.TP_R
TRAIL = london.TRAIL


def daily(h1: pd.DataFrame) -> pd.DataFrame:
    """Giorni D1 come london.build: giorno UTC, solo giorni con almeno MIN_DAY_HOURS candele."""
    d = h1.resample("1D").agg({"high": "max", "low": "min", "close": "last", "open": "count"}).dropna()
    return d[d.pop("open") >= MIN_DAY_HOURS]


def swings(hi: np.ndarray, lo: np.ndarray, k: int = SWING_K):
    """Massimo di swing: più alto (stretto) dei k giorni prima e >= dei k giorni dopo; minimo speculare."""
    n = len(hi)
    sh = np.zeros(n, bool)
    sl = np.zeros(n, bool)
    for i in range(k, n - k):
        if hi[i] > hi[i - k:i].max() and hi[i] >= hi[i + 1:i + k + 1].max():
            sh[i] = True
        if lo[i] < lo[i - k:i].min() and lo[i] <= lo[i + 1:i + k + 1].min():
            sl[i] = True
    return sh, sl


def zones(prices: np.ndarray, tol: float):
    """Raggruppamento greedy dal prezzo più basso: un gruppo con almeno 2 prezzi è una zona [primo, ultimo]."""
    if len(prices) < 2:
        return np.empty(0), np.empty(0)
    p = np.sort(prices)
    los, his = [], []
    s = 0
    for i in range(1, len(p) + 1):
        if i == len(p) or p[i] - p[s] > tol:
            if i - s >= 2:
                los.append(p[s])
                his.append(p[i - 1])
            s = i
    return np.array(los), np.array(his)


def build(h1: pd.DataFrame, params: dict | None = None) -> pd.DataFrame:
    """h1: candele orarie chiuse indicizzate per ora di APERTURA (UTC). Restituisce h1 con le colonne per il bot:
    signal (+1/-1/0), entry, sl, tp, score, exit_at, risk_mult, datr, zone_lo, zone_hi, level. Nessuno sguardo al
    futuro: il segnale di una candela dipende solo da quella candela e da quelle prima."""
    df = h1[["open", "high", "low", "close"]].copy()
    n = len(df)
    sig = np.zeros(n, dtype=int)
    stop = np.full(n, np.nan)
    z_lo = np.full(n, np.nan)
    z_hi = np.full(n, np.nan)
    lvl_out = np.full(n, np.nan)
    datr_out = np.full(n, np.nan)

    loc = df.index.tz_convert(TZ)
    day = loc.normalize().tz_localize(None)
    exit_local = pd.DatetimeIndex(day).tz_localize(TZ, ambiguous="NaT", nonexistent="shift_forward") + pd.Timedelta(hours=EXIT_HOUR)
    exit_utc = exit_local.tz_convert("UTC")

    if n >= ATR_H + 2:
        d = daily(df)
        dh, dl, dc = d["high"].values, d["low"].values, d["close"].values
        dpc = d["close"].shift()
        dtr = pd.concat([d["high"] - d["low"], (d["high"] - dpc).abs(), (d["low"] - dpc).abs()], axis=1).max(axis=1)
        datr = dtr.rolling(ATR_D).mean().values
        sma = d["close"].rolling(SMA_N).mean()
        slope = (sma - sma.shift(SLOPE_LAG)).values
        sh, sl = swings(dh, dl)
        # posizione di "ieri" nella lista dei giorni validi: ultimo giorno con data UTC < data UTC della candela
        pos = np.searchsorted(d.index.values, df.index.floor("1D").values, side="left") - 1
        c = df["close"].values
        pc = df["close"].shift()
        htr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
        a1 = htr.rolling(ATR_H).mean().values
        hour = loc.hour
        win = np.isin(hour, WINDOW_HOURS)
        bar_end = df.index + pd.Timedelta(hours=1)
        Z = {}
        taken = set()
        for t in np.flatnonzero(win):
            p = pos[t]
            if t < 1 or p < LOOK or not np.isfinite(datr[p]) or not np.isfinite(slope[p]) or slope[p] == 0:
                continue
            a = a1[t - 1]
            if not (a > 0):
                continue
            if day[t] in taken:
                continue
            if p not in Z:
                idx = np.arange(p - LOOK + 1, p - 1)          # giorni da p-59 a p-2 (swing confermati entro ieri)
                pr = np.concatenate([dh[idx][sh[idx]], dl[idx][sl[idx]]])
                Z[p] = zones(pr, ZONE_TOL * datr[p])
            zl, zh = Z[p]
            if len(zl) == 0:
                continue
            tr = 1 if slope[p] > 0 else -1
            if tr == 1:
                lvl = zh + BREAK_BUF * a
                brk = (zl > dc[p]) & (c[t] > lvl) & (c[t - 1] <= lvl)
                if not brk.any():
                    continue
                j = int(np.argmax(np.where(brk, zh, -np.inf)))
                st = zl[j] - STOP_BUF * datr[p]
            else:
                lvl = zl - BREAK_BUF * a
                brk = (zh < dc[p]) & (c[t] < lvl) & (c[t - 1] >= lvl)
                if not brk.any():
                    continue
                j = int(np.argmin(np.where(brk, zl, np.inf)))
                st = zh[j] + STOP_BUF * datr[p]
            if abs(c[t] - st) > MAX_RISK_ATR * datr[p]:
                continue                                     # rischio troppo grande: il giorno NON si consuma
            if pd.isna(exit_utc[t]) or bar_end[t] >= exit_utc[t]:
                continue
            taken.add(day[t])                                # da qui il giorno è consumato (anche se il bot scarta)
            sig[t] = tr
            stop[t] = st
            z_lo[t], z_hi[t], lvl_out[t] = zl[j], zh[j], lvl[j]
            datr_out[t] = datr[p]

    df["signal"] = sig
    df["entry"] = df["close"]
    df["sl"] = stop
    risk = (df["entry"] - df["sl"]).abs()
    df["tp"] = np.where(sig == 1, df["entry"] + TP_R * risk, np.where(sig == -1, df["entry"] - TP_R * risk, np.nan))
    df["score"] = np.where(sig != 0, 50, 0)
    df["exit_at"] = exit_utc
    df["risk_mult"] = 1.0                                    # 1R: niente pesi stretto/largo del London
    df["exhausted"] = False                                  # il filtro "spinta esaurita" è solo del London
    df["datr"] = datr_out
    df["zone_lo"] = z_lo
    df["zone_hi"] = z_hi
    df["level"] = lvl_out
    return df


def watch(h1: pd.DataFrame):
    """Per l'app: il prossimo livello giornaliero da rompere oggi nel verso del trend, come lo vede build() adesso.
    Restituisce (verso, prezzo che una chiusura oraria deve superare, zona_lo, zona_hi) oppure None."""
    df = h1[["open", "high", "low", "close"]]
    if len(df) < ATR_H + 2:
        return None
    d = daily(df)
    p = int(np.searchsorted(d.index.values, df.index[-1].floor("1D").to_datetime64(), side="left")) - 1
    if p < LOOK:
        return None
    dh, dl, dc = d["high"].values, d["low"].values, d["close"].values
    dpc = d["close"].shift()
    dtr = pd.concat([d["high"] - d["low"], (d["high"] - dpc).abs(), (d["low"] - dpc).abs()], axis=1).max(axis=1)
    datr = dtr.rolling(ATR_D).mean().values
    sma = d["close"].rolling(SMA_N).mean()
    slope = (sma - sma.shift(SLOPE_LAG)).values
    if not (np.isfinite(datr[p]) and np.isfinite(slope[p])) or slope[p] == 0:
        return None
    sh, sl = swings(dh, dl)
    idx = np.arange(p - LOOK + 1, p - 1)
    zl, zh = zones(np.concatenate([dh[idx][sh[idx]], dl[idx][sl[idx]]]), ZONE_TOL * datr[p])
    pc = df["close"].shift()
    htr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    a = float(htr.rolling(ATR_H).mean().iloc[-1])
    c = float(df["close"].iloc[-1])
    if not len(zl) or not (a > 0):
        return None
    if slope[p] > 0:
        ok = (zl > dc[p]) & (zh + BREAK_BUF * a > c)
        if not ok.any():
            return None
        j = int(np.argmin(np.where(ok, zh, np.inf)))
        return 1, float(zh[j] + BREAK_BUF * a), float(zl[j]), float(zh[j])
    ok = (zh < dc[p]) & (zl - BREAK_BUF * a < c)
    if not ok.any():
        return None
    j = int(np.argmax(np.where(ok, zl, -np.inf)))
    return -1, float(zl[j] - BREAK_BUF * a), float(zl[j]), float(zh[j])

def _n(x) -> str:
    return f"{float(x):,.1f}".replace(",", "X").replace(".", ",").replace("X", ".")


def describe(row: pd.Series, side: int) -> str:
    zona = ""
    if pd.notna(row.get("zone_lo")) and pd.notna(row.get("zone_hi")):
        zona = f" (zona {_n(row['zone_lo'])}–{_n(row['zone_hi'])})"
    if side == 1:
        return (f"Rottura di un livello giornaliero: il prezzo ha chiuso sopra una zona dove nei giorni scorsi si è "
                f"fermato più volte{zona}, e il trend delle ultime settimane è in salita. Stop sotto la zona; quando "
                f"va in guadagno lo stop la segue, e alle 20 di Londra si chiude da sola.")
    return (f"Rottura di un livello giornaliero: il prezzo ha chiuso sotto una zona dove nei giorni scorsi si è "
            f"fermato più volte{zona}, e il trend delle ultime settimane è in discesa. Stop sopra la zona; quando "
            f"va in guadagno lo stop la segue, e alle 20 di Londra si chiude da sola.")
