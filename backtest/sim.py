"""Season simulator: what would XGBoost United score following the rebuilt model?

Scenarios
  A  model_full   : start from Piyush's real GW1 squad; from GW1 the model picks XI,
                    captain, vice and bench order; from GW2 it makes transfers via
                    MILP (5-GW horizon, banked FTs up to 5, max 2 hits) and may play
                    ONE wildcard when it gains >= WC_GAIN projected points.
  B  model_draft  : same, but the model also drafts its own GW1 squad (GBP100m).
  C  lineup_only  : Piyush's real squads each week; model picks only XI + captain.
  ACTUAL          : Piyush's real points (from FPL).
"""
import json, sys, os
import numpy as np, pandas as pd, pulp
from paths import ROOT, VAASTAV, WORK, RESULTS

HZ, DISC, BENCH_W, FT_VALUE, MAX_HITS, WC_GAIN = 5, 0.85, 0.1, 1.5, 2, 20.0

df = pd.read_parquet(WORK / "all.parquet")
live = df[df.sidx == 4]
P = pd.read_parquet(WORK / "projections.parquet")
LAST = int(P.dec_gw.max())
pr = pd.read_csv(VAASTAV / "2026-27" / "players_raw.csv")
POS = dict(zip(pr.id, pr.element_type))
TEAM = dict(zip(pr.id, pr.team))
NAME = dict(zip(pr.id, pr.web_name))
act = live.groupby(["element", "GW"]).agg(pts=("total_points", "sum"), mins=("minutes", "sum"),
                                          value=("value", "first")).reset_index()
PTS = {(r.element, r.GW): r.pts for r in act.itertuples()}
MIN = {(r.element, r.GW): r.mins for r in act.itertuples()}
VAL = {(r.element, r.GW): r.value for r in act.itertuples()}


def price(e, g):
    for gg in range(g, 0, -1):
        if (e, gg) in VAL:
            return int(VAL[(e, gg)])
    return 45


def sell_price(buy, now):
    return buy + (now - buy) // 2 if now > buy else now


# ------------------------------------------------------------------ scoring
def valid(xi):
    c = pd.Series([POS[e] for e in xi]).value_counts()
    return c.get(1, 0) == 1 and c.get(2, 0) >= 3 and c.get(3, 0) >= 2 and c.get(4, 0) >= 1


def score(xi, bench, cap, vice, g, mult=2):
    """FPL autosubs (bench in order, GK-for-GK, valid formation) + captaincy."""
    xi, bench = list(xi), list(bench)
    for s in [e for e in xi if MIN.get((e, g), 0) == 0]:
        for b in bench:
            if MIN.get((b, g), 0) == 0:
                continue
            if (POS[s] == 1) != (POS[b] == 1):
                continue
            trial = [b if e == s else e for e in xi]
            if valid(trial):
                xi = trial
                bench.remove(b)
                break
    pts = sum(PTS.get((e, g), 0) for e in xi)
    c = cap if (cap in xi and MIN.get((cap, g), 0) > 0) else (vice if vice in xi and MIN.get((vice, g), 0) > 0 else None)
    if c is not None:
        pts += (mult - 1) * PTS.get((c, g), 0)
    return pts, xi, c


# ------------------------------------------------------------------ projections
def proj_table(g):
    """element x k (0..HZ-1) expected points, decision made before GW g."""
    mode = os.environ.get("XP_MODE", "raw")
    col = {"raw": lambda d: d.raw, "blend": lambda d: d.xpts, "iso": lambda d: 2 * d.xpts - d.raw}[mode]
    p = P[P.dec_gw == g].assign(xp=lambda d: col(d).clip(upper=11)).groupby(["element", "target_gw"]).xp.sum().unstack(fill_value=0.0)
    p = p.reindex(columns=range(g, g + HZ), fill_value=0.0)
    p.columns = range(HZ)
    return p


def pick_xi(squad, xp):
    """Best legal XI/captain/vice/bench order for one GW from expected points."""
    sq = sorted(squad, key=lambda e: -xp.get(e, 0))
    gks = [e for e in sq if POS[e] == 1]
    best = None
    for d in range(3, 6):
        for m in range(2, 6):
            f = 10 - d - m
            if not 1 <= f <= 3:
                continue
            xi = [gks[0]] + [e for e in sq if POS[e] == 2][:d] + [e for e in sq if POS[e] == 3][:m] + \
                 [e for e in sq if POS[e] == 4][:f]
            if len(xi) != 11:
                continue
            v = sum(xp.get(e, 0) for e in xi)
            if best is None or v > best[0]:
                best = (v, xi)
    xi = best[1]
    order = sorted(xi, key=lambda e: -xp.get(e, 0))
    bench_out = sorted([e for e in squad if e not in xi and POS[e] != 1], key=lambda e: -xp.get(e, 0))
    bench = [gks[1]] + bench_out
    return xi, bench, order[0], order[1]


def optimise(owned, bank, ft, g, wildcard=False, draft=False):
    """MILP over a 5-GW horizon. owned: {element: buy_price}. Returns new squad + n transfers."""
    pt = proj_table(g)
    cand = set(owned)
    tot = pt.mul([DISC ** k for k in range(HZ)], axis=1).sum(axis=1)
    elig = [e for e in pt.index if e in POS]
    for p in (1, 2, 3, 4):
        es = [e for e in elig if POS[e] == p]
        es_tot = tot.reindex(es).sort_values(ascending=False)
        cand |= set(es_tot.index[:35])
        val = (es_tot / pd.Series({e: price(e, g) for e in es})).sort_values(ascending=False)
        cand |= set(val.index[:15])
    cand = sorted(cand)
    pr_now = {e: price(e, g) for e in cand}
    sellv = {e: sell_price(b, price(e, g)) for e, b in owned.items()}
    xp = {(e, k): float(pt.loc[e, k]) if e in pt.index else 0.0 for e in cand for k in range(HZ)}

    m = pulp.LpProblem("fpl", pulp.LpMaximize)
    x = {e: pulp.LpVariable(f"x_{e}", cat="Binary") for e in cand}
    s = {(e, k): pulp.LpVariable(f"s_{e}_{k}", cat="Binary") for e in cand for k in range(HZ)}
    c = {(e, k): pulp.LpVariable(f"c_{e}_{k}", cat="Binary") for e in cand for k in range(HZ)}
    new = [e for e in cand if e not in owned]
    t = pulp.lpSum(x[e] for e in new)
    hits = pulp.LpVariable("hits", lowBound=0)
    obj = pulp.lpSum(DISC ** k * (xp[e, k] * (s[e, k] + c[e, k] + BENCH_W * (x[e] - s[e, k])))
                     for e in cand for k in range(HZ))
    if not (wildcard or draft):
        m += hits >= t - ft
        m += t <= ft + MAX_HITS
        churn = FT_VALUE if ft < 5 else 0.0
        obj = obj - 4 * hits - churn * t
    m += obj
    m += pulp.lpSum(x.values()) == 15
    for p, n in {1: 2, 2: 5, 3: 5, 4: 3}.items():
        m += pulp.lpSum(x[e] for e in cand if POS[e] == p) == n
    for tm in set(TEAM[e] for e in cand):
        m += pulp.lpSum(x[e] for e in cand if TEAM[e] == tm) <= 3
    budget = bank + sum(sellv.values())
    m += pulp.lpSum(x[e] * (pr_now[e] if e in new else sellv[e]) for e in cand) <= budget
    for k in range(HZ):
        m += pulp.lpSum(s[e, k] for e in cand) == 11
        m += pulp.lpSum(c[e, k] for e in cand) == 1
        for lo, hi, p in [(1, 1, 1), (3, 5, 2), (2, 5, 3), (1, 3, 4)]:
            q = pulp.lpSum(s[e, k] for e in cand if POS[e] == p)
            m += q >= lo
            m += q <= hi
        for e in cand:
            m += s[e, k] <= x[e]
            m += c[e, k] <= s[e, k]
    m.solve(pulp.PULP_CBC_CMD(msg=0, timeLimit=60))
    squad = [e for e in cand if x[e].value() > 0.5]
    n_tr = len([e for e in squad if e not in owned])
    spend = sum(pr_now[e] if e not in owned else sellv[e] for e in squad)
    return squad, n_tr, budget - spend, pulp.value(m.objective), pr_now


def run_model(start_squad=None, label="A"):
    log = []
    g = 1
    pt1 = proj_table(1)
    if start_squad is None:
        squad, _, bank, _, prn = optimise({}, 1000, 0, 1, draft=True)
        owned = {e: prn[e] for e in squad}
    else:
        owned = {e: price(e, 1) for e in start_squad}
        bank = 1000 - sum(owned.values())
    ft, wc_used, total = 0, False, 0
    for g in range(1, LAST + 1):
        hits_cost, n_tr, chip, ins, outs = 0, 0, None, [], []
        if g >= 2:
            sq_n, n_n, bank_n, obj_n, prn = optimise(owned, bank, ft, g)
            hits_n = max(0, n_n - ft)
            choice = (sq_n, n_n, bank_n, prn, hits_n)
            if not wc_used and g <= 19:
                sq_w, n_w, bank_w, obj_w, prn_w = optimise(owned, bank, ft, g, wildcard=True)
                if obj_w - obj_n >= WC_GAIN:
                    choice = (sq_w, n_w, bank_w, prn_w, 0)
                    wc_used, chip = True, "wildcard"
            sq_new, n_tr, bank, prn, hits = choice
            ins = [e for e in sq_new if e not in owned]
            outs = [e for e in owned if e not in sq_new]
            owned = {e: (owned[e] if e in owned else prn[e]) for e in sq_new}
            hits_cost = 4 * hits
            ft = 1 if chip else min(5, max(0, ft - n_tr) + 1)
        else:
            ft = 1
        xp = proj_table(g)[0].to_dict()
        xi, bench, cap, vice = pick_xi(list(owned), xp)
        pts, final_xi, used_cap = score(xi, bench, cap, vice, g)
        net = pts - hits_cost
        total += net
        log.append(dict(scenario=label, gw=g, pts=pts, hits=hits_cost, net=net, total=total, chip=chip,
                        captain=NAME[cap], cap_pts=PTS.get((cap, g), 0), transfers=n_tr,
                        ins=", ".join(NAME[e] for e in ins), outs=", ".join(NAME[e] for e in outs),
                        xi_xpts=round(sum(xp.get(e, 0) for e in xi) + xp.get(cap, 0), 1),
                        bank=bank, ft_next=ft,
                        squad_value=sum(price(e, g) for e in owned)))
        print(label, g, net, total, chip or "", NAME[cap], "| in:", log[-1]["ins"], "| out:", log[-1]["outs"], flush=True)
    return log


def run_lineup_only(picks):
    log, total = [], 0
    for g in range(1, LAST + 1):
        squad = picks[g]
        xp = proj_table(g)[0].to_dict()
        xi, bench, cap, vice = pick_xi(squad, xp)
        pts, _, _ = score(xi, bench, cap, vice, g)
        total += pts
        log.append(dict(scenario="C", gw=g, pts=pts, hits=0, net=pts, total=total, captain=NAME[cap],
                        cap_pts=PTS.get((cap, g), 0)))
    return log


def actual_check(picks_full):
    """Recompute Piyush's real points from his picks to validate the scorer."""
    out = []
    for g in range(1, LAST + 1):
        pk = picks_full[g]
        xi = [e for e, mlt in pk[:11]]
        bench = [e for e, mlt in pk[11:]]
        cap = [e for e, mlt in pk if mlt >= 2]
        cap = cap[0] if cap else None
        pts, _, _ = score(xi, bench, cap, None, g)
        out.append(pts)
    return out


if __name__ == "__main__":
    picks_full = {int(k): v for k, v in json.load(open(ROOT / "picks.json")).items()}
    picks = {g: [e for e, _ in v] for g, v in picks_full.items()}
    which = sys.argv[1:] or ["check", "C", "A", "B"]
    res = []
    if "check" in which:
        print("recomputed actual:", actual_check(picks_full))
    if "C" in which:
        res += run_lineup_only(picks)
    if "A" in which:
        res += run_model(picks[1], "A")
    if "B" in which:
        res += run_model(None, "B")
    pd.DataFrame(res).assign(mode=os.environ.get("XP_MODE", "raw")).to_csv(RESULTS / f"sim_{os.environ.get('XP_MODE','raw')}.csv", index=False)
