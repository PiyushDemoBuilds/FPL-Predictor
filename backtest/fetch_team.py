"""Fetch your real FPL picks + points for every finished GW into picks.json.

Run on your own machine (the FPL API needs normal internet access):
    python fetch_team.py            # team id from paths.TEAM_ID
    python fetch_team.py 1234567
"""
import json, sys, urllib.request
from paths import ROOT, TEAM_ID

tid = int(sys.argv[1]) if len(sys.argv) > 1 else TEAM_ID
api = "https://fantasy.premierleague.com/api"
get = lambda u: json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})))

hist = get(f"{api}/entry/{tid}/history/")
picks, actual = {}, {}
for ev in hist["current"]:
    g = ev["event"]
    p = get(f"{api}/entry/{tid}/event/{g}/picks/")
    picks[g] = [[x["element"], x["multiplier"]] for x in sorted(p["picks"], key=lambda x: x["position"])]
    actual[g] = {"points": ev["points"], "hits": ev["event_transfers_cost"]}
json.dump(picks, open(ROOT / "picks.json", "w"))
json.dump(actual, open(ROOT / "actual.json", "w"), indent=1)
print(f"saved {len(picks)} GWs of picks for team {tid}")
