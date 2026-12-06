"""Conti degli amici di Drew: ognuno ha il SUO conto finto, che copia le operazioni del bot dal giorno in cui entra.

Non apriamo operazioni separate per ogni amico: il suo conto segue in percentuale quello del bot.
Se il bot guadagna il 2% su un'operazione chiusa dopo che l'amico è entrato, anche il conto dell'amico fa +2%.
Le operazioni chiuse prima del suo ingresso non contano per lui.
"""
from __future__ import annotations

from .storage import iso, parse

DEFAULT_START = 300.0


def growth_points(history: list, start_balance: float) -> list[tuple]:
    """[(chiusura, indice dopo quell'operazione)]: indice = crescita composta del conto del bot (parte da 1)."""
    bal, idx, out = float(start_balance or 0) or 1.0, 1.0, []
    for t in sorted(history, key=lambda t: str(t.get("closed_at") or "")):
        pnl = float(t.get("pnl_eur") or 0)
        if bal > 0:
            idx *= 1 + pnl / bal
        bal += pnl
        out.append((parse(t.get("closed_at")), idx))
    return out


def index_at(points: list, when) -> float:
    """Indice del bot a un certo momento (contano solo le operazioni chiuse prima)."""
    idx = 1.0
    for t, v in points:
        if t is not None and when is not None and t <= when:
            idx = v
    return idx


def join(friends: dict, user_id, name: str, now, history: list, start_balance: float, capital: float = DEFAULT_START):
    """Crea (o rifà da capo con un nuovo capitale) il conto di un amico, a partire da adesso."""
    friends[str(user_id)] = {"name": name or "", "start": float(capital), "since": iso(now),
                             "base_idx": index_at(growth_points(history, start_balance), now)}
    return friends[str(user_id)]


def account(friend: dict, state: dict, history: list) -> dict:
    """Conto dell'amico adesso: chiuso (operazioni finite) + quanto vale con le operazioni ancora aperte."""
    pts = growth_points(history, state.get("start_balance"))
    idx_closed = pts[-1][1] if pts else 1.0
    bal = float(state.get("balance") or 0)
    unreal = sum(float(p.get("unrealized_eur") or 0) for p in state.get("open_positions", []))
    open_factor = (1 + unreal / bal) if bal > 0 else 1.0     # le aperte pesano come pesano sul conto del bot
    base = float(friend.get("base_idx") or 1.0) or 1.0
    start = float(friend.get("start") or DEFAULT_START)
    closed_eq = start * idx_closed / base
    since = parse(friend.get("since"))
    mine = [t for t in history if since and parse(t.get("closed_at")) and parse(t["closed_at"]) > since]
    return {"start": start, "since": friend.get("since"), "balance": round(closed_eq, 2),
            "equity": round(closed_eq * open_factor, 2), "scale": (closed_eq / bal) if bal > 0 else 0.0,
            "trades": len(mine), "wins": sum(1 for t in mine if float(t.get("pnl_eur") or 0) > 0)}
