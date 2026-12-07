"""Split every Premier League defender into Full-backs and Centre-backs.

Data: FotMob squad pages (the position codes FotMob gives each player).
Output: defenders.xlsx with three sheets: Full-backs, Centre-backs, All.

Run:  python3 defenders.py            (writes defenders.xlsx)
      python3 defenders.py out.xlsx   (custom file name)
"""

import json
import re
import sys
import time

import pandas as pd
import requests

LEAGUE_URL = "https://www.fotmob.com/leagues/47/table/premier-league"
SQUAD_URL = "https://www.fotmob.com/teams/{id}/squad/{slug}"

# FotMob position codes -> our two groups
FULL_BACK = {"RB", "LB", "RWB", "LWB"}
CENTRE_BACK = {"CB"}

session = requests.Session()


def next_data(url):
    """Download a FotMob page and return the JSON embedded in it."""
    html = session.get(url, timeout=30).text
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise RuntimeError(f"No page data found at {url}")
    return json.loads(m.group(1))


def walk(obj):
    """Yield every dict inside a nested JSON object."""
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk(v)


def league_teams():
    """Return [(team_id, name, slug)] for the 20 Premier League clubs."""
    data = next_data(LEAGUE_URL)
    teams = {}
    for d in walk(data):
        # rows of the league table have id, name and a pageUrl like /teams/9825/overview/arsenal
        url = d.get("pageUrl")
        if isinstance(url, str) and url.startswith("/teams/") and "id" in d and "name" in d and "pts" in d:
            slug = url.rstrip("/").split("/")[-1]
            teams[d["id"]] = (d["id"], d["name"], slug)
    if len(teams) != 20:
        print(f"Warning: found {len(teams)} teams, expected 20", file=sys.stderr)
    return sorted(teams.values(), key=lambda t: t[1])


def classify(codes):
    """Use the player's main (first) position to pick a group."""
    main = codes[0] if codes else ""
    if main in FULL_BACK:
        return "Full-back"
    if main in CENTRE_BACK:
        return "Centre-back"
    # main position is not a defensive one: fall back to any defensive code listed
    if any(c in FULL_BACK for c in codes):
        return "Full-back"
    if any(c in CENTRE_BACK for c in codes):
        return "Centre-back"
    return "Unknown"


def team_defenders(team_id, team_name, slug):
    data = next_data(SQUAD_URL.format(id=team_id, slug=slug))
    rows = []
    for d in walk(data):
        if d.get("title") == "defenders" and isinstance(d.get("members"), list):
            for p in d["members"]:
                codes = [c.strip() for c in (p.get("positionIdsDesc") or "").split(",") if c.strip()]
                rows.append({
                    "Player": p.get("name"),
                    "Club": team_name,
                    "Group": classify(codes),
                    "Main position": codes[0] if codes else "",
                    "All positions": ", ".join(codes),
                    "Age": p.get("age"),
                    "Country": p.get("cname"),
                    "Shirt": p.get("shirtNumber"),
                    "FotMob ID": p.get("id"),
                })
            break  # the first "defenders" block is the squad list
    return rows


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "defenders.xlsx"
    rows = []
    for team_id, name, slug in league_teams():
        found = team_defenders(team_id, name, slug)
        print(f"{name:<25} {len(found)} defenders")
        rows += found
        time.sleep(1)  # be polite to FotMob

    df = pd.DataFrame(rows).drop_duplicates("FotMob ID").sort_values(["Group", "Club", "Player"])
    with pd.ExcelWriter(out, engine="openpyxl") as xl:
        for group, sheet in [("Full-back", "Full-backs"), ("Centre-back", "Centre-backs")]:
            df[df["Group"] == group].to_excel(xl, sheet_name=sheet, index=False)
        df.to_excel(xl, sheet_name="All", index=False)
        for ws in xl.book.worksheets:  # readable column widths + frozen header
            ws.freeze_panes = "A2"
            for col in ws.columns:
                ws.column_dimensions[col[0].column_letter].width = max(len(str(c.value or "")) for c in col) + 2

    counts = df["Group"].value_counts()
    print(f"\nSaved {out}: {len(df)} defenders -> " + ", ".join(f"{k}: {v}" for k, v in counts.items()))


if __name__ == "__main__":
    main()
