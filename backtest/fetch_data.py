"""Download the public data the backtest needs (about 25 MB).

* vaastav/Fantasy-Premier-League: merged_gw / fixtures / teams / players_raw
  for 2022-23 .. 2026-27 (this mirror tends to lag a few GWs in-season)
* olbauday/FPL-Elo-Insights: per-GW player stats for 2026-27, used to fill
  the GWs vaastav hasn't published yet

    python fetch_data.py
"""
import urllib.request
from urllib.parse import quote
from paths import VAASTAV, ELO_GW, SEASONS

V = "https://raw.githubusercontent.com/vaastav/Fantasy-Premier-League/master/data"
E = "https://raw.githubusercontent.com/olbauday/FPL-Elo-Insights/main/data/2026-2027/By%20Gameweek"


def get(url, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        urllib.request.urlretrieve(url, dest)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  skip {url.rsplit('/', 2)[-2:]}: {exc}")
        return False


for s in SEASONS:
    print("vaastav", s)
    for f in ("gws/merged_gw.csv", "fixtures.csv", "teams.csv", "players_raw.csv"):
        get(f"{V}/{s}/{f}", VAASTAV / s / f.split("/")[-1])

print("FPL-Elo-Insights 2026-2027 per-GW stats")
for g in range(1, 39):
    if not get(f"{E}/{quote(f'GW{g}')}/player_gameweek_stats.csv", ELO_GW / f"GW{g}" / "player_gameweek_stats.csv"):
        break
print("done")
