"""Assemble one player-fixture table: 2022-23..2025-26 + every finished 2026-27 GW.

Finished live GWs come from vaastav merged_gw while it has them; the rest are
filled from FPL-Elo-Insights player_gameweek_stats (one row per player-GW, so
a DGW there would be merged into one fixture — a warning is printed), with
opponent/home from the FPL fixture list. Prices for those GWs use the previous
GW's snapshot cost.   Run after fetch_data.py:  python build_data.py
"""
import pandas as pd, numpy as np
from paths import VAASTAV as V, ELO_GW as E, SEASONS, WORK
KEEP = ["element", "GW", "fixture", "opponent_team", "was_home", "minutes", "total_points",
        "goals_scored", "assists", "clean_sheets", "goals_conceded", "bonus", "bps",
        "influence", "creativity", "threat", "ict_index", "expected_goals",
        "expected_assists", "expected_goals_conceded", "saves", "starts", "value",
        "selected", "transfers_balance", "kickoff_time", "team_h_score", "team_a_score",
        "defensive_contribution", "xP"]

frames = []
for si, s in enumerate(SEASONS):
    d = pd.read_csv(f"{V}/{s}/merged_gw.csv")
    pr = pd.read_csv(f"{V}/{s}/players_raw.csv")[["id", "code", "element_type", "team", "web_name"]]
    teams = pd.read_csv(f"{V}/{s}/teams.csv")[["id", "name"]]
    tmap = dict(zip(teams.id, teams.name))
    for c in KEEP:
        if c not in d:
            d[c] = np.nan
    d = d[KEEP].merge(pr.rename(columns={"id": "element"}), on="element", how="left")
    if s == "2026-27":
        fx = pd.read_csv(f"{V}/{s}/fixtures.csv")
        v_max = int(d.GW.max())
        d = d[d.GW <= v_max]
        add, g = [], v_max
        while True:
            g += 1
            path = E / f"GW{g}" / "player_gameweek_stats.csv"
            if not path.exists() or pd.read_csv(path).empty:
                break
            if pd.read_csv(path).minutes.sum() < 10000:
                break                                  # GW not played / not finished yet
            if (pd.concat([fx[fx.event == g].team_h, fx[fx.event == g].team_a]).value_counts() > 1).any():
                print(f"warning: GW{g} is a double gameweek; per-fixture split unavailable")
            e = pd.read_csv(path)
            prev = pd.read_csv(E / f"GW{g-1}" / "player_gameweek_stats.csv")[["id", "now_cost"]]
            e = e.merge(prev.rename(columns={"now_cost": "pcost"}), on="id", how="left")
            e = e.drop(columns=["web_name"]).rename(columns={"id": "element"})
            e["GW"] = g
            e["value"] = (e.pcost.fillna(e.now_cost) * 10).round()
            e["selected"] = np.nan
            e["transfers_balance"] = e.transfers_in - e.transfers_out
            e = e.merge(pr.rename(columns={"id": "element"}), on="element", how="left")
            f = fx[fx.event == g]
            home = f[["id", "team_h", "team_a", "kickoff_time", "team_h_score", "team_a_score"]].rename(
                columns={"team_h": "team", "team_a": "opponent_team", "id": "fixture"}).assign(was_home=True)
            away = f[["id", "team_a", "team_h", "kickoff_time", "team_h_score", "team_a_score"]].rename(
                columns={"team_a": "team", "team_h": "opponent_team", "id": "fixture"}).assign(was_home=False)
            e = e.merge(pd.concat([home, away]), on="team", how="left")
            e["xP"] = np.nan
            add.append(e[[c for c in d.columns]])
        d = pd.concat([d] + add, ignore_index=True)
    d["season"] = s
    d["sidx"] = si
    d["team_name"] = d.team.map(tmap)
    d["opp_name"] = d.opponent_team.map(tmap)
    frames.append(d)

df = pd.concat(frames, ignore_index=True)
df["kickoff_time"] = pd.to_datetime(df.kickoff_time, utc=True, errors="coerce")
df["was_home"] = df.was_home.astype(str).str.lower().isin(["true", "1"])
num = [c for c in KEEP if c not in ("kickoff_time", "was_home")]
df[num] = df[num].apply(pd.to_numeric, errors="coerce")
df = df.dropna(subset=["code", "element_type"])
df["t"] = df.sidx * 40 + df.GW            # global time index (GW units)
df = df.sort_values(["code", "kickoff_time", "fixture"]).reset_index(drop=True)
df.to_parquet(WORK / "all.parquet")
print(df.shape)
print(df.groupby("season").GW.max())
print(df[df.season == "2026-27"].groupby("GW").agg(n=("code", "size"), pts=("total_points", "sum"),
                                                     opp=("opp_name", lambda x: x.isna().sum())))
