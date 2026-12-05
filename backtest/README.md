# Backtest: rebuilt model, 2026-27 season

The original `src/fpl/` package was lost before it was pushed. This folder is a
**rebuild of the model from the design in `../README.md` and `../MODEL_NOTES.md`**,
plus a season simulator that answers: *"if I had played exactly as the model
said, how would XGBoost United (team 6749446) have done?"*

It is not the dashboard backend: `app.py` and `cli.py` still import the missing
`fpl` package, so the dashboard won't run until that package is rebuilt.

## Run it

```bash
pip install -r ../requirements.txt
cd backtest
python fetch_data.py      # ~25 MB of public data -> data/
python fetch_team.py      # your real picks for every finished GW -> picks.json
python build_data.py      # one player-fixture table -> work/all.parquet
python model.py           # walk-forward projections, ~30 s per GW -> work/projections.parquet
python sim.py             # scenarios -> results/sim_raw.csv
XP_MODE=iso python sim.py # same, with the isotonic-calibrated projections
```

New gameweeks are picked up automatically when you rerun these scripts.

## What the model does (`model.py`)

For each gameweek *g*, every model is trained **only on data from before g**
(walk-forward), then projects GW g to g+4 for every player.

- **Features:** player form as exponentially weighted averages over about 4 and about 12
  GWs (points, minutes, starts, xG, xA, xGC, BPS, bonus, ICT parts, saves, clean sheets,
  defensive contributions), per-90 rates, season-to-date averages, price, home/away,
  and team and opponent attack/defence strength (goals and xG).
- **Minutes model:** XGBoost estimates the probability a player plays, and of playing 60+ minutes.
- **Points:** a hurdle model (P(plays) × expected points if he plays) blended 50/50
  with a Poisson model.
- **Recency weighting:** half-life of 14 GW (as in `config.json`), with a floor of 0.1.
- **Injury news:** FPL availability flags from the snapshot taken after GW g-1 scale P(plays).
- **Isotonic calibration** per position, fitted out-of-sample on the 3 GWs before g.
  It is saved, but the simulator uses the uncalibrated blend by default (see the findings below).

The data comes from [vaastav/Fantasy-Premier-League](https://github.com/vaastav/Fantasy-Premier-League)
(2022-23 to 2026-27), with GWs it hasn't published yet filled from
[olbauday/FPL-Elo-Insights](https://github.com/olbauday/FPL-Elo-Insights).

## Simulator (`sim.py`)

| Scenario | What the model controls |
|---|---|
| A | Starts from your real GW1 squad. The model picks the XI, captain, vice-captain and bench order every week, makes transfers from GW2 with a 5-GW MILP (free transfers bank up to 5, at most 2 hits of −4), and may play one wildcard when it gains at least 20 projected points. |
| B | Same as A, but the model also drafts its own GW1 squad (£100m). |
| C | Your real squad every week. The model picks only the XI and captain. |

Scoring uses actual FPL points with real autosub rules (bench order, GK for GK,
legal formation) and vice-captain fallback. `python sim.py check` recomputes
your real score from `picks.json` and matched all 13 GWs exactly.

## Results, GW1-13 (`results/`)

| Projections | A | B | C | You (actual) | Average manager |
|---|---|---|---|---|---|
| raw blend (default) | 716 | 756 | 729 | 720 | 687 |
| 50/50 raw + isotonic | 764 | 815 | 739 | | |
| isotonic | 726 | 784 | 719 | | |

Findings:

- **Following the model end to end scores about the same as you.** Scenario A finished at
  716 to 764 depending on calibration, against your 720.
- **Captaincy is the model's clearest edge.** On your squads its captains scored 91 base
  points against 62 for yours.
- **Its transfers didn't help.** It used its wildcard in GW2 and took 20 to 44 points of hits.
- **The choice of calibration moves the result by about 50 points,** as much as any gap
  between scenarios. Thirteen GWs is a small sample.
- **Prediction accuracy over GW1-13:** MAE 1.10 and mean Spearman 0.72, close to the
  0.742 the original README reports for 2025-26.
- **Isotonic calibration fitted on only 3 GWs overfits the top end** (one projection hit 17
  points). Its top-20 projections averaged 5.7 points against 4.0 actual, while the raw
  blend's averaged 5.0 against 4.5. A longer calibration window is the obvious fix.

## Limitations

- This is a rebuild that follows the original design, not the original code.
- Historical injury news isn't available for training. The live flags only apply from GW2 onwards.
- Prices for GWs filled from FPL-Elo-Insights use the previous GW's snapshot.
- The simulator plays a wildcard only. Bench Boost, Triple Captain and Free Hit aren't modelled.
