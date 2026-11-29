"""
Checks on update.build_form: each player's last 3 / 5 / 10 completed
gameweeks and the season, summed from FPL's per-gameweek live rows.

No network: the live replies are stubbed. Run: python form_test.py
"""
import pathlib, sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import update as U

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print("  ok  ", name)
    else:
        failed += 1
        print("  FAIL", name, detail)


U.log = lambda *a, **k: None

# Twelve gameweeks, one fixture each between teams 1 and 2 (enough for the
# windows). GW12 is under way: one game played, one not. Team 1 has a
# double in GW10 (a second fixture against team 3) and a blank in GW11.
fixtures = []
fid = 0
for gw in range(1, 13):
    if gw == 11:
        fixtures.append({"id": (fid := fid + 1), "event": gw, "team_h": 3, "team_a": 4, "finished": True})
        continue
    fixtures.append({"id": (fid := fid + 1), "event": gw, "team_h": 1, "team_a": 2, "finished": gw < 12})
    if gw == 10:
        fixtures.append({"id": (fid := fid + 1), "event": gw, "team_h": 3, "team_a": 1, "finished": True})
    if gw == 12:
        fixtures.append({"id": (fid := fid + 1), "event": gw, "team_h": 3, "team_a": 4, "finished": True})
# a postponed match with no gameweek is ignored
fixtures.append({"id": 999, "event": None, "team_h": 1, "team_a": 4, "finished": False})


def row(pid, minutes, pts, g=0, a=0, xg="0.00", xa="0.00", starts=1, cs=0, gc=1, sv=0, dc=0, bonus=0, xgc="1.00"):
    return {"id": pid, "stats": {"minutes": minutes, "total_points": pts, "goals_scored": g, "assists": a,
            "expected_goals": xg, "expected_assists": xa,
            "expected_goal_involvements": f"{float(xg) + float(xa):.2f}", "expected_goals_conceded": xgc,
            "starts": starts, "clean_sheets": cs, "goals_conceded": gc, "saves": sv,
            "defensive_contribution": dc, "bonus": bonus}}


def squads(gw):
    """Twenty-two other players for every game played that week, so the
    reply covers the round the way FPL's does."""
    games = sum(1 for f in fixtures if f["event"] == gw and f["finished"])
    return [row(1000 + k, 90, 2) for k in range(22 * games)]


def live(gw):
    rows = squads(gw)
    if gw == 11:                                  # team 1 blank: player 7 plays no game
        rows.append(row(7, 0, 0, starts=0, gc=0, xgc="0.00"))
    elif gw == 10:                                # double: the live row adds both games
        rows.append(row(7, 180, 15, g=2, a=1, xg="1.25", xa="0.40", starts=2, gc=2, xgc="2.10", bonus=3))
    else:
        rows.append(row(7, 90, 6, g=1, xg="0.50", xa="0.10", bonus=1 if gw % 2 else 0))
    rows.append(row(8, 0, 0, starts=0, gc=0, xgc="0.00"))           # never plays
    rows.append(row(9, 20 if gw == 9 else 0, 1 if gw == 9 else 0, starts=0, gc=0, xgc="0.00"))
    return {"elements": rows}


calls = []


def fetch(url):
    calls.append(url)
    gw = int(url.rstrip("/").split("/")[-2])
    return live(gw)


print("\nCompleted gameweeks")
gws = U.completed_gameweeks(fixtures)
check("a round still being played is left out", gws == list(range(1, 12)), str(gws))

print("\nWindows")
F = U.build_form(fixtures, fetch)
check("last 3 / 5 / 10 / season are the right gameweeks",
      F["windows"]["3"] == [9, 10, 11] and F["windows"]["5"] == [7, 8, 9, 10, 11]
      and F["windows"]["10"] == list(range(2, 12)) and F["windows"]["all"] == list(range(1, 12)))
check("fields are named, in order", F["fields"] == list(U.FORM_FIELDS))
check("each completed gameweek is read once", len(calls) == 11, str(len(calls)))

i = {k: n for n, k in enumerate(F["fields"])}
p7 = F["players"]["7"]
check("a player who never plays is left out, not shown as zeros", "8" not in F["players"])
check("a cameo player is kept", "9" in F["players"] and F["players"]["9"]["3"][i["min"]] == 20)
# last 3: GW9 (90), GW10 double (180), GW11 blank (0)
check("last 3 adds a double gameweek's two games", p7["3"][i["min"]] == 270, str(p7["3"]))
check("apps counts gameweeks played, the blank not at all", p7["3"][i["apps"]] == 2)
check("starts count both games of a double", p7["3"][i["starts"]] == 3)
check("points summed", p7["3"][i["pts"]] == 6 + 15 + 0)
check("goals and assists summed", p7["3"][i["g"]] == 3 and p7["3"][i["a"]] == 1)
check("xG summed and rounded to 2 dp", p7["3"][i["xg"]] == 1.75 and p7["3"][i["xgi"]] == 2.25, str(p7["3"]))
check("season: 9 single games + a double", p7["all"][i["min"]] == 9 * 90 + 180, str(p7["all"]))
check("season points", p7["all"][i["pts"]] == 9 * 6 + 15)

print("\nRefusing what cannot be true")


def bad_fetch(url):
    gw = int(url.rstrip("/").split("/")[-2])
    out = live(gw)
    if gw == 5:
        out["elements"][-3]["stats"]["minutes"] = 400  # more than two full games
    return out


try:
    U.build_form(fixtures, bad_fetch)
    check("400 minutes in one gameweek is refused", False)
except ValueError:
    check("400 minutes in one gameweek is refused", True)

def thin_fetch(url):
    gw = int(url.rstrip("/").split("/")[-2])
    return {"elements": []} if gw == 5 else live(gw)


try:
    U.build_form(fixtures, thin_fetch)
    check("an empty reply for a played round is refused, not read as zeros", False)
except ValueError:
    check("an empty reply for a played round is refused, not read as zeros", True)

# A match postponed on the day but still listed in GW10 does not drop GW10
# once a later round has started.
post = [dict(f) for f in fixtures]
post.append({"id": 500, "event": 10, "team_h": 5, "team_a": 6, "finished": False})
check("a postponed match left in its round does not drop the round",
      U.completed_gameweeks(post) == list(range(1, 12)), str(U.completed_gameweeks(post)))
check("...but the round being played now is still left out", 12 not in U.completed_gameweeks(post))

try:
    U.build_form([{"id": 1, "event": 1, "team_h": 1, "team_a": 2, "finished": False}], fetch)
    check("no completed gameweek is an error, not an empty file", False)
except ValueError:
    check("no completed gameweek is an error, not an empty file", True)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
