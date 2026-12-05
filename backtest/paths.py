"""Shared paths for the backtest scripts (everything lives under backtest/)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"                       # downloaded raw data (git-ignored)
VAASTAV = DATA / "vaastav"                 # vaastav/Fantasy-Premier-League per season
ELO_GW = DATA / "elo" / "By Gameweek"      # olbauday/FPL-Elo-Insights 2026-2027 per GW
WORK = ROOT / "work"                       # intermediate parquet files (git-ignored)
RESULTS = ROOT / "results"
SEASONS = ["2022-23", "2023-24", "2024-25", "2025-26", "2026-27"]
LIVE_SEASON = "2026-27"
TEAM_ID = 6749446
for p in (DATA, WORK, RESULTS):
    p.mkdir(parents=True, exist_ok=True)
