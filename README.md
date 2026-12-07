# FANTASY DATABASE

An expected-goals fixture ticker and player database for Fantasy Premier League.

**Live site:** https://fantasydatabase.app

## What it does

- **Fixture ticker** — replaces FPL's 1–5 difficulty rating with an expected-goals
  model. Attack and defence are rated separately, since scoring goals and keeping
  clean sheets do not track together. Home advantage scales with the opponent.
- **Player database** — points, minutes, defensive contributions, saves, clean
  sheets, non-penalty xG, xA and shots, with per-90 counterparts and a minutes
  floor so short cameos cannot fake a good rate.
- **Yellow card counter** — each player's yellows against the count that brings his
  next ban (5 before his club's 19th league game, 10 before its 32nd, 15 at any
  point), on the player database and the search page.

## How it stays current

`update.py` rebuilds `data.json` and `players.json` from the FPL API and Understat.
A GitHub Action wakes every hour; `cadence.py` decides what each wake-up does.
The site is scheduled to rebuild every two hours (hourly in the six before a deadline).
GitHub runs scheduled jobs late or skips them when busy, so the real gap is often
eight to nine hours; pages warn visitors once the data is more than 18 hours old.
Bookmaker odds, which cost credits, are fetched about every seven hours, plus
the day before and twice in the last three hours before each deadline. That is
about 450 of The Odds API's 500 free credits a month; the balance is checked
free of charge every hour, and `cadence.json` records each paid request so a
failed build can never trigger a second one. Nothing needs to be done
by hand; the Actions tab's "Run workflow" button forces a rebuild, with or
without odds.

## Files

| File | Purpose |
| --- | --- |
| `index.html` | Fixture ticker |
| `players.html` | Player database |
| `search.html` | Player search: game-by-game history, per-90, next-5 xP, compare two players |
| `compare.html` | Redirect: old /compare links go to /search |
| `planner.html` / `planner.js` | Squad and transfer planner / its rules engine |
| `methodology.html` | How the model works (linked from every page's footer) |
| `privacy.html` | Privacy notice (linked from every page's footer) |
| `model.js` | The fixture model, shared by every page |
| `ui.css` | Shared tokens, page frame and components |
| `site.js` | Shared page helpers: crests, data loading, freshness stamp, watchlist |
| `export.js` | Branded image export (portrait 1080×1350, landscape 1600×900) |
| `form.json` | Generated — each player's last 3 / 5 / 10 completed gameweeks and the season, from FPL's per-gameweek data (Compare page) |
| `form_test.py` | Tests for the recent-form builder in `update.py` |
| `defroles.json` | Hand-kept — which defenders are centre-backs (CB) or full-backs (FB), by FPL player code; Search hides attacking stats for CBs. A defender not listed counts as FB |
| `fonts/` | Self-hosted Barlow and Roboto Mono, so no page calls Google |
| `update.py` | Builds both data files |
| `data.json` / `players.json` / `form.json` | Generated — do not edit by hand |
