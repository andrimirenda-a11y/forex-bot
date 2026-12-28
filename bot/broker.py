"""Conto virtuale: apre, gestisce e chiude le posizioni con prezzi reali.

Tutti i calcoli imitano un broker vero: lo spread viene pagato all'ingresso,
lo stop si sposta a pareggio quando il trade guadagna breakeven_r, e se in una
stessa candela vengono toccati sia stop sia target si assume il caso peggiore (stop).
"""
import pandas as pd

from .config import PAIRS
from .risk import pip_value_eur
from .storage import iso, parse


def holiday(t) -> bool:
    """Natale e Capodanno: mercato chiuso dalle 22:00 UTC della vigilia alle 22:00 UTC del giorno dopo.
    Qualche prezzo arriva lo stesso, ma nessuno può comprare o vendere davvero: non conta né per aprire né per chiudere."""
    d = pd.Timestamp(t) + pd.Timedelta(hours=2)
    return (d.month, d.day) in ((12, 25), (1, 1))


def _pips(pair, a, b):
    return (a - b) / PAIRS[pair]["pip"]


def open_position(state, pair, side, entry, sl, tp, sizing, score, reason, when, params):
    spread = PAIRS[pair]["spread"] * PAIRS[pair]["pip"]
    # il prezzo di ingresso include metà spread (bid/ask), l'altra metà si paga all'uscita
    fill = entry + spread / 2 if side == "BUY" else entry - spread / 2
    pos = {
        "id": f"{pair}-{pd.Timestamp(when).strftime('%Y%m%dT%H%M')}",
        "pair": pair, "side": side,
        "entry": round(fill, 6), "signal_price": round(entry, 6),
        "sl": round(sl, 6), "tp": round(tp, 6), "sl_initial": round(sl, 6),
        "lots": sizing["lots"], "risk_eur": sizing["risk_eur"],
        "pip_value_eur": sizing["pip_value_eur"], "margin_eur": sizing["margin_eur"],
        "opened_at": iso(when), "last_check": iso(when),
        "last_tick": pd.Timestamp(when).timestamp(),   # le quotazioni di prima dell'apertura non contano
        "score": int(score), "reason": reason, "be_moved": False,
        "breakeven_r": params.get("breakeven_r", 1.0),
        "last_price": round(entry, 6), "unrealized_eur": 0.0, "unrealized_pips": 0.0,
        "lots_initial": sizing["lots"], "realized_eur": 0.0, "realized_r": 0.0,
    }
    targets = params.get("targets")      # es. [(1.5, 1/3), (2.5, 1/3), (4.0, 1/3)]
    if targets:
        d = 1 if side == "BUY" else -1
        risk = abs(fill - sl)
        pos["targets"] = [{"r": r, "frac": f, "price": round(fill + d * r * risk, 6), "done": False}
                          for r, f in targets]
        pos["tp"] = pos["targets"][-1]["price"]
        pos["be_after_target"] = params.get("be_after_target", True)
    if params.get("trail"):
        pos["trail"] = list(params["trail"])
    if params.get("steps"):              # stop a scatti in pip (metodo di Nunzio, solo nella Fusione)
        pos["steps"] = [list(x) for x in params["steps"]]
        if params.get("step_every"):
            pos["step_every"] = params["step_every"]
    state["open_positions"].append(pos)
    return pos


def _partial(pos, target, when, eur_rates):
    """Chiude una parte della posizione all'obiettivo `target`. Restituisce False se la quota è troppo piccola."""
    pair = pos["pair"]
    step = 0.0001 if pos.get("studio") else 0.01
    chunk = round(round(pos["lots_initial"] * target["frac"] / step) * step, 4)
    remaining_after = round(pos["lots"] - chunk, 4)
    if chunk <= 0 or remaining_after < 0:
        return False
    spread = PAIRS[pair]["spread"] * PAIRS[pair]["pip"]
    direction = 1 if pos["side"] == "BUY" else -1
    exit_fill = target["price"] - spread / 2 if direction == 1 else target["price"] + spread / 2
    pips = _pips(pair, exit_fill, pos["entry"]) * direction
    eur = pips * pip_value_eur(pair, eur_rates, chunk)
    risk_pips = abs(_pips(pair, pos["entry"], pos["sl_initial"])) or 1
    pos["realized_eur"] = round(pos.get("realized_eur", 0.0) + eur, 2)
    pos["realized_r"] = round(pos.get("realized_r", 0.0) + pips / risk_pips * chunk / pos["lots_initial"], 3)
    pos["lots"] = remaining_after
    pos["pip_value_eur"] = round(pip_value_eur(pair, eur_rates, remaining_after), 4) if remaining_after else 0.0
    pos["risk_eur"] = round(pos["risk_eur"] * (remaining_after / (remaining_after + chunk)), 2) if remaining_after + chunk else 0
    pos.setdefault("partials", []).append({"t": iso(when), "r": target["r"], "lots": chunk, "eur": round(eur, 2)})
    pos.setdefault("events", []).append({"t": iso(when), "msg": f"Obiettivo {target['r']}R: incassati {eur:+.2f} €"})
    return True


def _close(pos, price, when, result, eur_rates):
    pair = pos["pair"]
    spread = PAIRS[pair]["spread"] * PAIRS[pair]["pip"]
    exit_fill = price - spread / 2 if pos["side"] == "BUY" else price + spread / 2
    direction = 1 if pos["side"] == "BUY" else -1
    pips = _pips(pair, exit_fill, pos["entry"]) * direction
    pv = pip_value_eur(pair, eur_rates, pos["lots"])
    pnl = pips * pv
    risk_pips = abs(_pips(pair, pos["entry"], pos["sl_initial"]))
    lots0 = pos.get("lots_initial") or pos["lots"]
    share = pos["lots"] / lots0 if lots0 else 1.0
    r_total = (pips / risk_pips * share if risk_pips else 0.0) + pos.get("realized_r", 0.0)
    pnl = pnl + pos.get("realized_eur", 0.0)
    if pos.get("partials") and result in ("BE", "SL", "TEMPO", "STOP_MANUALE"):
        result = {"BE": "PARZIALE", "SL": "PARZIALE"}.get(result, result)
    return {
        "id": pos["id"], "pair": pair, "side": pos["side"],
        "entry": pos["entry"], "exit": round(exit_fill, 6),
        "sl_initial": pos["sl_initial"], "tp": pos["tp"], "lots": lots0,
        "opened_at": pos["opened_at"], "closed_at": iso(when), "result": result,
        "pnl_eur": round(pnl, 2), "pnl_pips": round(pips, 1),
        "r_multiple": round(r_total, 2),
        **({"partials": pos["partials"]} if pos.get("partials") else {}),
        "score": pos["score"],
        **{k: pos[k] for k in ("ctx", "strategy", "lesson", "news_shield", "rs_n", "rs_moved", "false_break") if pos.get(k) is not None},
    }


def _tick_time(c):
    """Ora (secondi) della quotazione in tempo reale se la riga è un prezzo aggiunto dal bot, altrimenti None."""
    v = c.get("live") if hasattr(c, "get") else None
    return float(v) if v is not None and v == v and v > 0 else None


def _is_tick(c, t) -> bool:
    """Riga di prezzo in tempo reale (aggiunta dal bot) e non candela vera da 15 minuti."""
    if "live" in getattr(c, "index", []):
        return _tick_time(c) is not None
    return t != t.floor("15min")


def be_price(pos) -> float:
    """Stop "a pareggio" vero: un pelo oltre l'ingresso, quanto il costo di uscita (metà spread),
    così se scatta il risultato è davvero zero e non una piccola perdita."""
    half = PAIRS[pos["pair"]]["spread"] * PAIRS[pos["pair"]]["pip"] / 2
    return round(pos["entry"] + (half if pos["side"] == "BUY" else -half), 6)


def _trail(pos, c, long, risk, t, moved_at=None):
    """Stop che segue il prezzo: arrivato a +start R, lo stop resta a `dist` R dal punto migliore toccato."""
    tr = pos.get("trail")
    if not tr or risk <= 0:
        return
    start, dist = tr
    best_px = c["high"] if long else c["low"]
    prev = pos.get("best_price")
    if prev is not None:
        best_px = max(best_px, prev) if long else min(best_px, prev)
    pos["best_price"] = round(float(best_px), 6)
    d = 1 if long else -1
    best_r = (best_px - pos["entry"]) * d / risk
    if best_r < start:
        return
    new_sl = round(float(pos["entry"] + d * (best_r - dist) * risk), 6)
    if (new_sl - pos["sl"]) * d > 0:
        first = (pos["sl"] - be_price(pos)) * d <= 1e-9
        pos["sl"] = new_sl
        pos["be_moved"] = True
        pos["sl_bar"] = iso(t)
        pos["sl_moved"] = iso(moved_at or t)
        if first:
            pos.setdefault("events", []).append({"t": iso(t), "msg": "Guadagno bloccato: lo stop ora segue il prezzo"})


def _chase(pos, c, long, risk, t, now):
    """Ristudio (solo Fusione): stop che insegue a `chase` R dal punto migliore toccato da quando è stato deciso.
    Solo con i prezzi in tempo reale: una candela può avere massimi di prima della decisione."""
    back = pos.get("chase")
    if not back or not _is_tick(c, t):
        return
    d = 1 if long else -1
    px = float(c["high"] if long else c["low"])
    pos["chase_px"] = max(pos["chase_px"], px) if long else min(pos["chase_px"], px)
    move_sl(pos, pos["chase_px"] - d * back * risk, now)


def move_sl(pos, new_sl, now):
    """Sposta lo stop solo in avanti."""
    d = 1 if pos["side"] == "BUY" else -1
    new_sl = round(float(new_sl), 6)
    if (new_sl - pos["sl"]) * d > 1e-9:
        pos["sl"] = new_sl
        pos["be_moved"] = pos["be_moved"] or (new_sl - be_price(pos)) * d >= -1e-9
        pos["sl_moved"] = iso(now)


def _steps(pos, c, long, t, moved_at=None):
    """Stop a scatti: raggiunti +g pip di guadagno, lo stop va a +lock pip dall'ingresso (mai indietro)."""
    st = pos.get("steps")
    if not st:
        return
    pip = PAIRS[pos["pair"]]["pip"]
    d = 1 if long else -1
    gain = ((c["high"] if long else c["low"]) - pos["entry"]) * d / pip
    every = pos.get("step_every")
    while every and gain >= st[-1][0]:       # raggiunto l'ultimo scatto: se ne crea un altro più avanti
        st.append([st[-1][0] + every, st[-1][0]])
    lock = max((lk for g, lk in st if gain >= g), default=None)
    if lock is None:
        return
    new_sl = round(float(pos["entry"] + d * lock * pip), 6)
    if (new_sl - pos["sl"]) * d > 1e-12:
        pos["sl"] = new_sl
        pos["be_moved"] = True
        pos["sl_bar"] = iso(t)
        pos["sl_moved"] = iso(moved_at or t)
        pos.setdefault("events", []).append({"t": iso(t), "msg": f"Guadagno bloccato: stop a +{lock:g} pip"})


def manage(state, candles_by_pair: dict, eur_rates: dict, now) -> list[dict]:
    """Controlla ogni posizione aperta sulle candele (15 min) arrivate dall'ultimo controllo.
    Restituisce la lista dei trade chiusi (e aggiorna state)."""
    closed, still_open = [], []
    for pos in state["open_positions"]:
        pair = pos["pair"]
        df = candles_by_pair.get(pair)
        if df is None or df.empty:
            still_open.append(pos)
            continue
        since = pd.Timestamp(parse(pos["last_check"]))
        opened = pd.Timestamp(parse(pos["opened_at"]))
        # candele dalla quella in cui si è entrati in poi (ricontrolliamo sempre l'ultima, che può essere in corso)
        new = df[(df.index >= since.floor("15min")) & (df.index >= opened.floor("15min"))]
        shut = [holiday(t) for t in new.index]
        if any(shut):                     # festa: quelle candele non esistono, si riparte alla riapertura
            new = new[[not x for x in shut]]
        long = pos["side"] == "BUY"
        risk = abs(pos["entry"] - pos["sl_initial"])
        result = None
        exit_at = pd.Timestamp(parse(pos["exit_at"])) if pos.get("exit_at") else None
        skipped_last = False
        for t, c in new.iterrows():
            skipped_last = False
            if exit_at is not None and t >= exit_at:  # uscita a tempo all'apertura della candela
                result = ("TEMPO", float(c["open"]), t)
                break
            mv = pos.get("sl_moved") or pos.get("sl_bar")
            mvt = pd.Timestamp(parse(mv)) if mv else None
            tick = _is_tick(c, t)             # prezzo in tempo reale (una sola quotazione)
            tt = _tick_time(c)
            if tt is not None:
                if tt <= pos.get("last_tick", 0):
                    skipped_last = True
                    continue                  # quotazione già controllata in un giro precedente (prezzo vecchio)
                pos["last_tick"] = tt
            elif tick and t < since:
                continue                      # (righe senza ora della quotazione) già controllata prima
            if pos.get("false_break") and tick:   # la candela vera ha smentito il segnale: esco al prezzo di adesso
                result = ("TEMPO", float(c["close"]), pd.Timestamp(now))
                break
            gap = False
            if mvt is not None and not tick and t < mvt:
                # candela iniziata PRIMA che lo stop venisse spostato (dal prezzo in tempo reale o prima di una notizia):
                # minimi/massimi e chiusura possono essere di prima dello spostamento, quindi non contano per lo stop
                # nuovo. A controllarlo ci pensano i prezzi in tempo reale e le candele successive.
                hit_sl = False
            elif mvt is not None and not tick and t == mvt:
                # lo stop è stato spostato durante questa candela: non sappiamo se il minimo/massimo è venuto prima,
                # quindi controlliamo solo l'ultimo prezzo
                hit_sl = c["close"] <= pos["sl"] if long else c["close"] >= pos["sl"]
            else:
                hit_sl = c["low"] <= pos["sl"] if long else c["high"] >= pos["sl"]
                # l'apertura della candela d'ingresso è di prima dell'ingresso: lì non c'è "salto"
                gap = t >= opened and (c["open"] < pos["sl"] if long else c["open"] > pos["sl"])
            hit_tp = c["high"] >= pos["tp"] if long else c["low"] <= pos["tp"]
            if hit_tp and not tick and pos.get("tp_moved") and t < pd.Timestamp(parse(pos["tp_moved"])):
                hit_tp = False                # candela iniziata prima che il take profit venisse spostato: non conta
            if hit_sl:  # caso peggiore se tocca entrambi
                # se il prezzo è "saltato" oltre lo stop (notizia, buco tra un controllo e l'altro) si esce al prezzo vero
                price = float(c["open"]) if gap else pos["sl"]
                d = 1 if long else -1
                locked = (price - be_price(pos)) * d > 1e-9          # oltre il pareggio: guadagno bloccato
                at_be = pos["be_moved"] and (price - pos["entry"]) * d >= -1e-9
                res = "PROTETTO" if locked else "BE" if at_be else "SL"
                result = (res, price, t + pd.Timedelta(minutes=15))
                break
            if pos.get("targets"):
                when_t = min(t + pd.Timedelta(minutes=15), pd.Timestamp(now))
                for k, tg in enumerate(pos["targets"]):
                    if tg["done"]:
                        continue
                    reached = c["high"] >= tg["price"] if long else c["low"] <= tg["price"]
                    if not reached:
                        break
                    if k == len(pos["targets"]) - 1:      # ultimo obiettivo: chiude tutto il resto
                        tg["done"] = True
                        result = ("TP", tg["price"], t + pd.Timedelta(minutes=15))
                        break
                    tg["done"] = _partial(pos, tg, when_t, eur_rates) or True
                    if pos.get("be_after_target") and not pos["be_moved"]:
                        pos["sl"] = be_price(pos)
                        pos["be_moved"] = True
                        pos["sl_bar"] = iso(t)
                        pos["sl_moved"] = iso(now if _is_tick(c, t) else t)
                        pos.setdefault("events", []).append({"t": iso(t), "msg": "Stop spostato a pareggio"})
                if result:
                    break
                _trail(pos, c, long, risk, t, now if _is_tick(c, t) else None)
                continue
            if hit_tp:
                result = ("TP", pos["tp"], t + pd.Timedelta(minutes=15))
                break
            _trail(pos, c, long, risk, t, now if _is_tick(c, t) else None)
            _chase(pos, c, long, risk, t, now)
            _steps(pos, c, long, t, now if _is_tick(c, t) else None)
            # sposta lo stop a pareggio
            be = pos.get("breakeven_r") or 0
            if be and not pos["be_moved"]:
                fav = (c["high"] - pos["entry"]) if long else (pos["entry"] - c["low"])
                if fav >= be * risk:
                    pos["sl"] = be_price(pos)
                    pos["be_moved"] = True
                    pos["sl_moved"] = iso(now if _is_tick(c, t) else t)
                    pos.setdefault("events", []).append({"t": iso(t), "msg": "Stop spostato a pareggio"})
        last = float(df["close"].iloc[-1])
        if skipped_last:       # l'ultima riga era una quotazione vecchia: per il guadagno mostrato uso l'ultima buona
            good = [c for _, c in new.iterrows() if not (_tick_time(c) is not None and _tick_time(c) < pos.get("last_tick", 0))]
            if good:
                last = float(good[-1]["close"])
        if result:
            res, price, when = result
            closed.append(_close(pos, price, min(when, pd.Timestamp(now)), res, eur_rates))
        else:
            direction = 1 if long else -1
            pv = pip_value_eur(pair, eur_rates, pos["lots"])
            spread = PAIRS[pair]["spread"] * PAIRS[pair]["pip"]
            exit_now = last - spread / 2 if long else last + spread / 2
            pips = _pips(pair, exit_now, pos["entry"]) * direction
            pos["last_price"] = round(last, 6)
            # per l'app: valore di 1 pip ADESSO e costo di uscita (metà spread), così mostra gli stessi € del bot
            pos["pip_value_now"] = round(pv, 4)
            pos["exit_cost"] = round(spread / 2 / PAIRS[pair]["pip"] * pv, 2)
            pos["unrealized_pips"] = round(pips, 1)
            pos["unrealized_eur"] = round(pips * pv + pos.get("realized_eur", 0.0), 2)
            if len(df):
                pos["last_check"] = iso(df.index[-1])
            still_open.append(pos)
    state["open_positions"] = still_open
    for tr in closed:
        state["balance"] = round(state["balance"] + tr["pnl_eur"], 2)
    return closed


def close_all(state, prices: dict, eur_rates: dict, now, reason="STOP_MANUALE") -> list[dict]:
    closed = []
    for pos in state["open_positions"]:
        price = prices.get(pos["pair"], pos["last_price"])
        tr = _close(pos, price, now, reason, eur_rates)
        state["balance"] = round(state["balance"] + tr["pnl_eur"], 2)
        closed.append(tr)
    state["open_positions"] = []
    return closed


def equity(state) -> float:
    return round(state["balance"] + sum(p.get("unrealized_eur", 0) for p in state["open_positions"]), 2)


def margin_used(state) -> float:
    return round(sum(p.get("margin_eur", 0) for p in state["open_positions"]), 2)
