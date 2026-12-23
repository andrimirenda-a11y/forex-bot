"""Crea ristudio.npz (vedi bot/ristudio.py) dai dati al minuto 2018-2022 del branch research-m1. Uso: python -m research.ristudio_build m1 out.npz"""
import glob
import sys

import numpy as np
import pandas as pd

from bot import london, ristudio
from bot.config import PAIRS


def outcomes(hi, lo, op, cl, s, e, r, best0, stop0):
    """Risultato finale (R) di ogni scelta da qui alla chiusura, minuto per minuto, stop prima del take profit."""
    o = (op - e) * s / r
    l, h = ((lo - e) / r, (hi - e) / r) if s > 0 else ((e - hi) / r, (e - lo) / r)
    now, end, n = cl[0], (cl[-1] - e) * s / r, len(o)
    now = (now - e) * s / r                     # cl[0] = prezzo di adesso, poi le chiusure dei minuti dopo
    before = lambda a, first: np.maximum(first, np.concatenate([[first], np.maximum.accumulate(a)[:-1]]))  # noqa: E731
    best = before(h, best0)
    norm = np.maximum(stop0, np.maximum.accumulate(np.where(best >= 1.5, best - 1, -9)))
    peak = before(h, now)
    out = []
    for back, tp in ristudio.CAND:
        st = np.maximum(norm, peak - back) if back else norm
        a = np.flatnonzero(l <= st); b = np.flatnonzero(h >= now + tp) if tp else a[:0]
        i, j = a[0] if len(a) else n, b[0] if len(b) else n
        out.append(end if i == n and j == n else min(st[i], o[i]) if i <= j else now + tp)
    return out


def main(folder, dest, first=2018, last=2022):
    X, Y = [], []
    for p in ("US500", "US30", "GER40"):
        m = pd.concat([pd.read_csv(f, index_col=0) for f in sorted(glob.glob(f"{folder}/m1_{p}_20*.csv.gz")) if first <= int(f[-11:-7]) <= last])
        m.index = pd.to_datetime(m.index, utc=True)
        m = m.sort_index(); m = m[~m.index.duplicated()]
        h = m.resample("1h").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
        b = london.build(h)
        half = PAIRS[p]["spread"] * PAIRS[p]["pip"] / 2
        ma = h.close.rolling(20).mean().shift(1)
        d = h.resample("1D").agg({"high": "max", "low": "min"}).dropna()
        atr = (d.high - d.low).rolling(14).mean()
        O, H, L, C = (m[k].values.astype(float) for k in ("open", "high", "low", "close"))
        t, ex = m.index, pd.DatetimeIndex(b.exit_at)
        av = pd.Series(np.abs(np.diff(C, prepend=C[0]))).rolling(120).mean().values
        mah = ma.reindex(t, method="ffill").values
        for k in np.flatnonzero((b.signal.values != 0) & ~b.exhausted.values.astype(bool)):
            s, t0 = float(b.signal.values[k]), b.index[k] + pd.Timedelta(hours=1)
            i, z = t.searchsorted(t0), t.searchsorted(ex[k])
            if i >= len(t) or z - i < 60 or t[i] - t0 > pd.Timedelta(minutes=10):
                continue
            e = O[i] + s * half; r = abs(e - b.sl.values[k])
            if (e - b.sl.values[k]) * s <= 0:
                continue
            A = atr.asof(t0.normalize() - pd.Timedelta(days=1))
            best, stop = 0.0, -1.0
            for j in range(i, z):
                if j > i and (j - i) % 20 == 0:
                    q = j - 1
                    x = ristudio.features((C[q] - e) * s / r, best, (z - j) / 60, (C[q] - C[max(0, q - 15)]) * s / r,
                                          (C[q] - C[max(0, q - 60)]) * s / r, av[q] / r * 60 ** .5, (C[q] - mah[q]) * s / r, r / A)
                    if np.isfinite(x).all():
                        X.append(x); Y.append(outcomes(H[j:z], L[j:z], O[j:z], C[q:z], s, e, r, best, stop))
                lo = ((L[j] - e) if s > 0 else (e - H[j])) / r
                if lo <= stop:
                    break
                best = max(best, ((H[j] - e) if s > 0 else (e - L[j])) / r)
                if best >= 1.5:
                    stop = max(stop, best - 1)
    X, Y = np.array(X), np.array(Y)
    mu, sd = X.mean(0), X.std(0)
    np.savez_compressed(dest, Z=ristudio.normal(X, mu, sd).astype(np.float16), D=(Y - Y[:, [0]]).astype(np.float16), mu=mu, sd=sd)
    print("situazioni", len(X), "media delle scelte", np.round((Y - Y[:, [0]]).mean(0), 3))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
