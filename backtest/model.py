"""Rebuild of the FPL-Predictor model (from README / MODEL_NOTES spec), walk-forward.

For each decision GW g of 2026-27 the models are trained ONLY on player-GWs
before g, then project GW g..g+4 for every player. Components:
  * leakage-free features: player EWM form (shifted by GW), season-to-date,
    team/opponent attack & defence strength (EWM of goals and xG, shifted)
  * MinutesModel  : XGB P(plays), P(60+)
  * Hurdle points : P(plays) x XGB E[pts | plays]
  * Poisson points: XGB count:poisson on max(pts,0)
  * blend 50/50 -> per-position isotonic calibration fitted out-of-sample on
    the 3 GWs before g (models refit on t < g-3 for that purpose)
  * recency weights: half-life 14 GW (config.json), floor 0.1
  * FPL availability flags (status / chance_of_playing from the snapshot
    after GW g-1) scale P(plays) — as the app's fit/75%/out pills did.
"""
import numpy as np, pandas as pd, xgboost as xgb
from sklearn.isotonic import IsotonicRegression
from paths import ELO_GW as E, VAASTAV, WORK
LIVE = 4                       # sidx of 2026-27
T0 = LIVE * 40                 # t = T0 + GW
HALF_LIFE, HORIZON = 14, 5

df = pd.read_parquet(WORK / "all.parquet")
fx_live = pd.read_csv(VAASTAV / "2026-27" / "fixtures.csv")
teams_live = pd.read_csv(VAASTAV / "2026-27" / "teams.csv")
tmap_live = dict(zip(teams_live.id, teams_live.name))

# ---------------------------------------------------------------- player-GW state
pg = df.groupby(["code", "t"]).agg(
    season=("season", "first"), sidx=("sidx", "first"), GW=("GW", "first"),
    pos=("element_type", "first"), value=("value", "first"), nfix=("fixture", "size"),
    pts=("total_points", "sum"), mins=("minutes", "sum"), starts=("starts", "sum"),
    xg=("expected_goals", "sum"), xa=("expected_assists", "sum"), xgc=("expected_goals_conceded", "sum"),
    bps=("bps", "sum"), bonus=("bonus", "sum"), threat=("threat", "sum"), creat=("creativity", "sum"),
    infl=("influence", "sum"), saves=("saves", "sum"), cs=("clean_sheets", "sum"),
    dc=("defensive_contribution", "sum"), goals=("goals_scored", "sum"), assists=("assists", "sum"),
).reset_index().sort_values(["code", "t"])
pg["played"] = (pg.mins > 0).astype(float)
pg["m60"] = (pg.mins >= 60 * pg.nfix.clip(upper=1)).astype(float)
STATS = ["pts", "mins", "starts", "xg", "xa", "xgc", "bps", "bonus", "threat", "creat", "infl",
         "saves", "cs", "dc", "goals", "assists", "played", "m60"]
# normalise per fixture so DGWs don't distort form
for c in STATS:
    pg[c + "_pf"] = pg[c] / pg.nfix.clip(lower=1)
g = pg.groupby("code")
feat = pg[["code", "t", "season", "sidx", "GW", "pos", "value"]].copy()
for c in STATS:
    s = g[c + "_pf"].shift(1)
    feat[f"e4_{c}"] = s.groupby(pg.code).transform(lambda x: x.ewm(span=4, ignore_na=True).mean())
    feat[f"e12_{c}"] = s.groupby(pg.code).transform(lambda x: x.ewm(span=12, ignore_na=True).mean())
# per-90 rates over last ~12 (only when playing)
for c in ["pts", "xg", "xa", "bps", "dc", "saves"]:
    feat[f"p90_{c}"] = feat[f"e12_{c}"] / (feat["e12_mins"].clip(lower=1) / 90)
gs = pg.groupby(["code", "sidx"])
feat["sea_n"] = gs.cumcount()
feat["sea_pts"] = gs.pts_pf.transform(lambda x: x.shift(1).expanding().mean())
feat["sea_mins"] = gs.mins_pf.transform(lambda x: x.shift(1).expanding().mean())
feat["hist_n"] = g.cumcount()
feat["gap_played"] = feat.t - pg.t.where(pg.mins > 0).groupby(pg.code).transform(lambda x: x.shift(1).ffill())
feat["value_chg"] = feat.value - g.value.transform("first")   # within-player price drift
for c in ["pts", "mins", "xg", "xa", "bps", "threat", "played"]:
    feat[f"last_{c}"] = g[c + "_pf"].shift(1)

# ---------------------------------------------------------------- team state
tf = df.groupby(["team_name", "fixture", "sidx", "t", "kickoff_time"]).agg(
    xgf=("expected_goals", "sum"), was_home=("was_home", "first"),
    hs=("team_h_score", "first"), as_=("team_a_score", "first"), opp=("opp_name", "first")).reset_index()
tf["gf"] = np.where(tf.was_home, tf.hs, tf.as_)
tf["ga"] = np.where(tf.was_home, tf.as_, tf.hs)
opp_xg = tf[["fixture", "sidx", "team_name", "xgf"]].rename(columns={"team_name": "opp", "xgf": "xga"})
tf = tf.merge(opp_xg, on=["fixture", "sidx", "opp"], how="left").sort_values(["team_name", "kickoff_time"])
for c in ["gf", "ga", "xgf", "xga"]:
    tf[f"te_{c}"] = tf.groupby("team_name")[c].transform(lambda x: x.shift(1).ewm(span=10, ignore_na=True).mean())
# a team's state as of the start of each GW t (latest pre-t value)
tstate = tf.groupby(["team_name", "t"])[[f"te_{c}" for c in ["gf", "ga", "xgf", "xga"]]].first().reset_index()
TCOLS = [f"te_{c}" for c in ["gf", "ga", "xgf", "xga"]]
promoted_prior = tstate[TCOLS].quantile([0.2, 0.8]).values  # weak-team prior for unseen teams


def team_state_at(t_dec):
    """Latest strength of every team using fixtures strictly before GW t_dec."""
    past = tf[tf.t < t_dec].sort_values("kickoff_time")
    st = {}
    for tn, grp in past.groupby("team_name"):
        vals = {}
        for c in ["gf", "ga", "xgf", "xga"]:
            vals[f"te_{c}"] = grp[c].ewm(span=10, ignore_na=True).mean().iloc[-1]
        st[tn] = vals
    return st


def ctx_cols(X, own, opp, home):
    X["home"] = home.astype(float)
    for c in TCOLS:
        X["own_" + c] = own[c].values
        X["opp_" + c] = opp[c].values
    X["atk_vs_def"] = X.own_te_xgf + X.opp_te_xga
    X["def_vs_atk"] = X.own_te_xga + X.opp_te_xgf


# training rows: one per player-fixture with pre-GW player state + pre-fixture team state
rows = df[["code", "t", "team_name", "opp_name", "was_home", "total_points", "minutes", "fixture", "sidx"]]
rows = rows.merge(feat, on=["code", "t"], how="left", suffixes=("", "_f"))
own = rows[["team_name", "fixture", "sidx"]].merge(
    tf[["team_name", "fixture", "sidx"] + TCOLS], on=["team_name", "fixture", "sidx"], how="left")
opp = rows[["opp_name", "fixture", "sidx"]].rename(columns={"opp_name": "team_name"}).merge(
    tf[["team_name", "fixture", "sidx"] + TCOLS], on=["team_name", "fixture", "sidx"], how="left")
for c in TCOLS:
    own[c] = own[c].fillna(promoted_prior[0][TCOLS.index(c)] if "f" in c[3:5] else promoted_prior[1][TCOLS.index(c)])
    opp[c] = opp[c].fillna(promoted_prior[0][TCOLS.index(c)] if "f" in c[3:5] else promoted_prior[1][TCOLS.index(c)])
ctx_cols(rows, own, opp, rows.was_home)
FEATS = ["pos", "value", "value_chg", "sea_n", "sea_pts", "sea_mins", "hist_n", "gap_played", "home"] + \
        [c for c in feat.columns if c.startswith(("e4_", "e12_", "p90_", "last_"))] + \
        ["own_" + c for c in TCOLS] + ["opp_" + c for c in TCOLS] + ["atk_vs_def", "def_vs_atk"]
rows["played"] = (rows.minutes > 0).astype(int)
rows["m60"] = (rows.minutes >= 60).astype(int)

PARAMS = dict(n_estimators=300, max_depth=5, learning_rate=0.05, subsample=0.8,
              colsample_bytree=0.7, min_child_weight=20, tree_method="hist", n_jobs=2)


def fit(train, t_now):
    w = np.maximum(0.5 ** ((t_now - train.t) / HALF_LIFE), 0.1)
    X = train[FEATS]
    m_play = xgb.XGBClassifier(**PARAMS).fit(X, train.played, sample_weight=w)
    m_60 = xgb.XGBClassifier(**PARAMS).fit(X, train.m60, sample_weight=w)
    pl = train.played == 1
    m_cond = xgb.XGBRegressor(**PARAMS).fit(X[pl], train.total_points[pl], sample_weight=w[pl])
    m_poi = xgb.XGBRegressor(objective="count:poisson", **PARAMS).fit(
        X, train.total_points.clip(lower=0), sample_weight=w)
    return m_play, m_60, m_cond, m_poi


def predict(models, X, avail=None):
    m_play, m_60, m_cond, m_poi = models
    p = m_play.predict_proba(X[FEATS])[:, 1]
    p60 = m_60.predict_proba(X[FEATS])[:, 1]
    cond = m_cond.predict(X[FEATS])
    poi = m_poi.predict(X[FEATS])
    raw_unscaled = 0.5 * p * cond + 0.5 * poi
    if avail is not None:                       # news: scale by chance of playing
        p = p * avail
        p60 = p60 * avail
        raw = 0.5 * p * cond + 0.5 * poi * avail
    else:
        raw = raw_unscaled
    return raw, p, p60


def avail_for(gw):
    """chance multiplier from the FPL snapshot taken after GW gw-1 (None for GW1)."""
    if gw <= 1:
        return None
    s = pd.read_csv(E / f"GW{gw-1}" / "player_gameweek_stats.csv")[["id", "status", "chance_of_playing_next_round"]]
    ch = s.chance_of_playing_next_round / 100
    ch = np.where(s.status == "a", 1.0, np.where(ch.isna(), np.where(s.status.isin(["i", "s", "u", "n"]), 0.0, 1.0), ch))
    return dict(zip(s.id, ch))


codes_live = df[df.sidx == LIVE][["code", "element", "element_type", "team_name", "web_name"]].drop_duplicates("code")
elem_of = dict(zip(codes_live.code, codes_live.element))


def future_rows(gw_dec):
    """One row per player x fixture for GW gw_dec..gw_dec+4, with state as of gw_dec."""
    t_dec = T0 + gw_dec
    st = feat[(feat.sidx == LIVE) & (feat.GW == gw_dec)]           # player state before gw_dec
    tst = team_state_at(t_dec)
    tdf = pd.DataFrame(tst).T
    meta = df[(df.sidx == LIVE) & (df.GW == gw_dec)][["code", "team_name"]].drop_duplicates("code")
    st = st.merge(meta, on="code")
    out = []
    for k in range(HORIZON):
        g = gw_dec + k
        f = fx_live[fx_live.event == g]
        for home_flag, tcol, ocol in [(True, "team_h", "team_a"), (False, "team_a", "team_h")]:
            m = f[[tcol, ocol, "id"]].copy()
            m["team_name"] = m[tcol].map(tmap_live)
            m["opp_name"] = m[ocol].map(tmap_live)
            m["home"] = home_flag
            r = st.merge(m[["team_name", "opp_name", "home", "id"]], on="team_name")
            r["target_gw"] = g
            out.append(r)
    R = pd.concat(out, ignore_index=True)
    ownS = tdf.reindex(R.team_name).reset_index(drop=True)
    oppS = tdf.reindex(R.opp_name).reset_index(drop=True)
    for i, c in enumerate(TCOLS):
        fill = promoted_prior[0][i] if c in ("te_gf", "te_xgf") else promoted_prior[1][i]
        ownS[c] = ownS[c].astype(float).fillna(fill)
        oppS[c] = oppS[c].astype(float).fillna(fill)
    ctx_cols(R, ownS, oppS, R.home)
    return R


def calibrators(gw_dec):
    """Per-position isotonic maps fitted on OOS predictions for the 3 GWs before gw_dec."""
    t_dec = T0 + gw_dec
    t_cut = t_dec - 3 if gw_dec > 3 else None
    if gw_dec <= 3:          # window spans last season's final GWs
        tr = rows[rows.t < 3 * 40 + 36]
        ho = rows[(rows.t >= 3 * 40 + 36) & (rows.t <= 3 * 40 + 38)]
        t_fit = 3 * 40 + 36
    else:
        tr = rows[rows.t < t_cut]
        ho = rows[(rows.t >= t_cut) & (rows.t < t_dec)]
        t_fit = t_cut
    models = fit(tr, t_fit)
    raw, _, _ = predict(models, ho)
    cal = {}
    for p in (1, 2, 3, 4):
        m = (ho.pos == p).values
        cal[p] = IsotonicRegression(out_of_bounds="clip", y_min=-1).fit(raw[m], ho.total_points.values[m])
    return cal


if __name__ == "__main__":
    import time, sys
    allp = []
    gws = [int(a) for a in sys.argv[1:]] or list(range(1, int(df[df.sidx == LIVE].GW.max()) + 1))
    for gw in gws:
        t0 = time.time()
        t_dec = T0 + gw
        cal = calibrators(gw)
        models = fit(rows[rows.t < t_dec], t_dec)
        R = future_rows(gw)
        av = avail_for(gw)
        R["element"] = R.code.map(elem_of)
        a = None
        if av is not None:
            a = R.element.map(av).fillna(1.0).values
            # news only meaningfully informs the next GW; fade it over the horizon
            fade = np.where(R.target_gw == gw, 1.0, np.where(R.target_gw == gw + 1, 0.5, 0.0))
            a = 1 - (1 - a) * fade
        raw, p, p60 = predict(models, R, a)
        R["raw"] = raw
        iso = np.array([cal[int(ps)].predict([r])[0] for ps, r in zip(R.pos, raw)])
        R["xpts"] = 0.5 * iso + 0.5 * raw      # isotonic keeps it calibrated, raw breaks plateau ties
        if a is not None:          # calibration maps raw->pts; keep news scaling after it
            pass
        R["p_play"], R["p60"] = p, p60
        R["dec_gw"] = gw
        allp.append(R[["dec_gw", "target_gw", "code", "element", "pos", "value", "team_name", "opp_name",
                       "home", "raw", "xpts", "p_play", "p60"]])
        print(f"GW{gw} done in {time.time()-t0:.0f}s, rows={len(R)}", flush=True)
    P = pd.concat(allp, ignore_index=True)
    P.to_parquet(WORK / ("projections.parquet" if len(gws) > 1 else "proj_test.parquet"))
    print(P[P.dec_gw == P.target_gw].groupby("dec_gw").xpts.describe())
