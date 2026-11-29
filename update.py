"""
Rebuilds data.json for the Fixture Run Planner.

Pulls fixtures and difficulty ratings from the Fantasy Premier League API and
expected goals from Understat, rates every team on opponent-adjusted
non-penalty xG, and writes the result.

Runs from GitHub Actions; cadence.py decides how often (every two hours, and
when to spend odds credits). Nothing is written unless the new data passes
the checks at the bottom, so a bad run leaves the live site on the last good
version rather than breaking it.
"""

import json, math, os, sys, time, gzip, zlib, re, unicodedata, urllib.request, urllib.error, datetime, pathlib

import collections

import minutes as MN
import points as PT
import odds as odds_mod
import elevenify as EL
import cadence

FPL = "https://fantasy.premierleague.com/api"
UND = "https://understat.com"
OUT = pathlib.Path(__file__).parent / "data.json"
OUT_P = pathlib.Path(__file__).parent / "players.json"
OUT_M = pathlib.Path(__file__).parent / "market.json"
OUT_S = pathlib.Path(__file__).parent / "cadence.json"   # refresh schedule state, cadence.py
# Recent form: each player's last 3 / 5 / 10 completed gameweeks and the
# season, from FPL's per-gameweek data. Only the Compare page reads it.
OUT_F = pathlib.Path(__file__).parent / "form.json"
# Last season's per-fixture minutes, for the minutes model. Built each
# summer by minutes_prior.py; never edited by hand.
PRIOR_MIN = pathlib.Path(__file__).parent / "minutes_prior.json"
# Last season's attacking / saves / DefCon / cards record per player, for the
# points model. Built alongside minutes_prior.json by minutes_prior.py.
PRIOR_PTS = pathlib.Path(__file__).parent / "points_prior.json"

# Understat's full team names -> FPL's short codes. Covers every side to appear
# in the Premier League recently, so promotion and relegation need no edits.
NAME2SHORT = {
    "Arsenal": "ARS", "Aston Villa": "AVL", "Bournemouth": "BOU", "Brentford": "BRE",
    "Brighton": "BHA", "Burnley": "BUR", "Chelsea": "CHE", "Coventry": "COV",
    "Crystal Palace": "CRY", "Everton": "EVE", "Fulham": "FUL", "Hull": "HUL",
    "Ipswich": "IPS", "Leeds": "LEE", "Leicester": "LEI", "Liverpool": "LIV",
    "Luton": "LUT", "Manchester City": "MCI", "Manchester United": "MUN",
    "Newcastle United": "NEW", "Norwich": "NOR", "Nottingham Forest": "NFO",
    "Sheffield United": "SHU", "Southampton": "SOU", "Sunderland": "SUN",
    "Tottenham": "TOT", "Watford": "WAT", "West Ham": "WHU",
    "Wolverhampton Wanderers": "WOL",
}
SLUG = {n: n.replace(" ", "_") for n in NAME2SHORT}

# Averaged over the fifteen sides promoted in the five seasons to 2025/26,
# in their first year up. Non-penalty xG and xGA per game.
PROMOTED_PRIOR = {"a": 1.1145, "d": 1.9492}
# Promoted sides have no record of their own, so their blend constant is a
# judgement rather than a fitted value. Matches the front end.
PROMOTED_K = 4

# Attack blend constant. fit_k() measures how well half a season predicts the
# other half, which is the right question within one season but cannot see a
# summer of transfers, so it under-trusts last season (it gives 8). Scored
# against the bookmakers' prices for GW5-9 of 2026/27 -- 100 team-fixtures,
# each held out in turn -- attack is best anywhere from 20 to 48 and 24 sits
# in the middle (16 is within noise of it); five earlier backtests all wanted
# it higher than 8 too. Defence keeps fit_k()'s value: the same test finds
# nothing to choose between kDef 10-35.
ATTACK_K = 24
# Overall goal level. The model ran +0.08 xG a side above the market in every
# one of GW5-9 (this season's Understat xG is ~5% above last season's and the
# market does not believe it). 0.95 removes that bias; fitted on four weeks it
# beat the old model on the fifth in all five folds. See
# claude/backtest-level-and-katk.md. Refit with that harness, not by hand.
GOAL_LEVEL = 0.95
# How far each side's ratings lean toward the bookmakers' view of it: weight
# mN/(mN + MARKET_K), mN being the fixtures the books priced for that side in
# the last odds.WINDOW rounds -- so at most 6/16 = 0.375. Forecasting the market
# 2-4 weeks ahead, GW5-9 2026/27, anything from 3 to 10 helped about equally;
# an independent review found 10 as good as 5 and steadier, and the gain small
# and not yet shown against results. claude/backtest-market-blend.md.
# 0 switches it off.
MARKET_K = 10
# How far each side's ratings then lean toward Elevenify's projections (its
# live season-long sheet, read every build; elevenify.py): weight eN/(eN +
# ELEVENIFY_K), eN being the upcoming fixtures it projects for that side in the
# next elevenify.WINDOW rounds -- so at most 6/26 = 0.23. Applied after the
# market blend, so a typical side ends up about half our xG model, a third
# bookmakers and a fifth Elevenify. Chosen, not fitted: the sheet re-simulates
# past rounds from today's ratings, so it cannot be backtested honestly.
# 0 switches it off.
ELEVENIFY_K = 20
# How long the last good Elevenify ratings are carried over when the sheet
# cannot be read. Past this, the build goes out without them.
ELEVENIFY_STALE_DAYS = 14


def goal_scale(fit):
    """Penalties back in, and the overall level -- every projected goal uses both."""
    return fit["pen"] * fit.get("level", 1.0)

# Both sources sit behind Cloudflare and refuse traffic that does not look like
# a browser, so present as one and retry a few times before giving up.
UA = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"),
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Accept-Language": "en-GB,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
}


def _decode(body, encoding):
    """Cloudflare compresses replies for anything that looks like a browser."""
    encoding = (encoding or "").lower()
    if encoding == "gzip" or body[:2] == b"\x1f\x8b":
        body = gzip.decompress(body)
    elif encoding == "deflate":
        try:
            body = zlib.decompress(body)
        except zlib.error:
            body = zlib.decompress(body, -zlib.MAX_WBITS)
    return body.decode("utf-8")


def get_json(url, headers=None, tries=4):
    """Fetch and parse JSON, retrying only on errors worth retrying."""
    last = None
    for attempt in range(1, tries + 1):
        req = urllib.request.Request(url, headers={**UA, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                return json.loads(_decode(r.read(), r.headers.get("Content-Encoding")))
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code} {e.reason}"
        except urllib.error.URLError as e:
            last = f"network: {e.reason}"
        except (UnicodeDecodeError, json.JSONDecodeError, OSError) as e:
            # not transient — retrying will fail the same way
            raise RuntimeError(f"could not read {url} — {type(e).__name__}: {e}")
        if attempt < tries:
            time.sleep(2 ** attempt)
    raise RuntimeError(f"could not fetch {url} after {tries} tries — {last}")


def understat_season(today=None):
    """Understat labels a season by the calendar year it starts in."""
    d = today or datetime.date.today()
    return d.year if d.month >= 7 else d.year - 1


def team_matches(slug, season):
    """Every completed match for one team: (opponent short, home?, xG, xGA)."""
    d = get_json(f"{UND}/getTeamData/{slug}/{season}",
                 {"X-Requested-With": "XMLHttpRequest"})
    out = []
    for m in d["dates"]:
        if not m["isResult"]:
            continue
        home = m["side"] == "h"
        opp = m["a" if home else "h"]["title"]
        if opp not in NAME2SHORT:
            raise KeyError(f"unmapped opponent {opp!r} — add it to NAME2SHORT")
        out.append((NAME2SHORT[opp], home,
                    float(m["xG"]["h" if home else "a"]),
                    float(m["xG"]["a" if home else "h"])))
    return out, d


def np_share(payload):
    """What fraction of a team's xG and xGA was not from penalties."""
    sit = payload["statistics"]["situation"]
    xg = sum(v["xG"] for v in sit.values())
    xga = sum(v["against"]["xG"] for v in sit.values())
    pen = sit.get("Penalty", {"xG": 0, "against": {"xG": 0}})
    a = (xg - pen["xG"]) / xg if xg else 1.0
    d = (xga - pen["against"]["xG"]) / xga if xga else 1.0
    return a, d


def solve(matches, iters=60):
    """
    Attack and defence ratings that explain the season's xG, adjusting each
    match for the opponent faced and the venue. Iterated to convergence.
    """
    teams = list(matches)
    hx = ax = hn = an = 0
    for t in teams:
        for _, home, f, _ in matches[t]:
            if home: hx, hn = hx + f, hn + 1
            else:    ax, an = ax + f, an + 1
    hfac = math.sqrt((hx / hn) / (ax / an))
    flat = [m[2] for t in teams for m in matches[t]]
    base = sum(flat) / len(flat)

    A = {t: 1.0 for t in teams}
    D = {t: 1.0 for t in teams}
    for _ in range(iters):
        nA, nD = {}, {}
        for t in teams:
            sf = ef = sa = ea = 0.0
            for opp, home, f, a in matches[t]:
                if opp not in D:
                    continue
                m = hfac if home else 1 / hfac
                sf += f; ef += base * D[opp] * m
                sa += a; ea += base * A[opp] / m
            nA[t] = sf / ef if ef else 1.0
            nD[t] = sa / ea if ea else 1.0
        ma = sum(nA.values()) / len(nA)
        md = sum(nD.values()) / len(nD)
        A = {t: nA[t] / ma for t in teams}
        D = {t: nD[t] / md for t in teams}
    return A, D, base, hfac


def corr(x, y):
    n = len(x)
    mx, my = sum(x) / n, sum(y) / n
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y))
    sx = sum((a - mx) ** 2 for a in x)
    sy = sum((b - my) ** 2 for b in y)
    return sxy / math.sqrt(sx * sy) if sx and sy else 0.0


def fit_k(matches, A, D, base, hfac):
    """
    Split each team's season into odd and even matches, rate both halves, and
    see how well a team predicts itself. k = n(1-r)/r turns that reliability
    into a blend constant. Attack and defence are not equally repeatable, so
    they get their own.
    """
    halves = {0: ([], []), 1: ([], [])}
    for t in matches:
        for par in (0, 1):
            ms = matches[t][par::2]
            sf = ef = sa = ea = 0.0
            for opp, home, f, a in ms:
                m = hfac if home else 1 / hfac
                sf += f; ef += base * D.get(opp, 1) * m
                sa += a; ea += base * A.get(opp, 1) / m
            halves[par][0].append(sf / ef if ef else 1)
            halves[par][1].append(sa / ea if ea else 1)
    n = len(matches[next(iter(matches))]) / 2
    out = {}
    for i, key in enumerate(("kAtk", "kDef")):
        r = corr(halves[0][i], halves[1][i])
        out[key] = max(0, round(n * (1 - r) / r)) if r > 0 else 40
    return out



def market_step(teams, fixtures, next_gw, hfac, data, prev_m, fetch_priced):
    """
    Fetch the bookmakers' prices, add them to the season's history, and attach
    the market's own attack and defence to each team in `teams` (mA / mD / mN),
    setting data["fit"]["kMarket"].

    Never raises. If the odds cannot be fetched the history kept in the last
    market.json still applies; if anything about the history itself is wrong,
    the ratings go out without the market and the build carries on -- the same
    model the site ran before 24 Oct 2026.

    Returns (odds_ok, by_gw, credits remaining, history).
    """
    # A new season starts a new history: gameweek numbers repeat every year,
    # and last season's sides are not this season's.
    history = prev_m.get("history") or {}
    if prev_m.get("season") != data.get("season"):
        if history:
            log(f"   market history is from {prev_m.get('season')}, not {data.get('season')} -- starting afresh")
        history = {}
    odds_ok, by_gw, remaining = False, {}, None
    try:
        if not os.environ.get("ODDS_API_KEY"):
            raise RuntimeError("ODDS_API_KEY is not set")
        priced, remaining = fetch_priced()
        if not priced:
            raise ValueError("the odds feed returned no priced fixtures")

        # Join each priced fixture to its gameweek through data.json's own
        # fixture list, keyed on (home id, away id) -- unique within a season.
        # Joining on the fixture rather than the date means a rearranged game
        # lands in the right gameweek, which a date lookup would get wrong.
        id_by_short = {t["short"]: tid for tid, t in teams.items()}
        pair_gw = {(str(f[1]), str(f[2])): f[0] for f in fixtures}
        unjoined, fx_by_gw = [], {}
        for pf in priced:
            h, a = id_by_short.get(pf["home"]), id_by_short.get(pf["away"])
            gw = pair_gw.get((h, a)) if h and a else None
            if gw is None:
                unjoined.append(f"{pf['home']}-{pf['away']}")
                continue
            slot = by_gw.setdefault(str(gw), {})
            slot[pf["home"]] = round(pf["home_xg"], 3)
            slot[pf["away"]] = round(pf["away_xg"], 3)
            fx_by_gw.setdefault(str(gw), []).append(
                [pf["home"], pf["away"], round(pf["home_xg"], 3), round(pf["away_xg"], 3)])
        # by_gw holds ONE price per team per round. A team with two games in a
        # round (a double gameweek) has two prices, and the second would
        # silently overwrite the first and then be read for both games -- by
        # the ticker and by the points model. Leave such a team to the model
        # for that round. fx_by_gw keeps both fixtures for the scorecard.
        games = {}
        for f in fixtures:
            for tid in (f[1], f[2]):
                k = (str(f[0]), str(tid))
                games[k] = games.get(k, 0) + 1
        # ...and so is the side it plays, whose only game that round is the
        # ambiguous one -- the same rule expected_points() applies per fixture.
        doubled = {k for k, n in games.items() if n > 1}
        facing = set()
        for f in fixtures:
            g, h, a = str(f[0]), str(f[1]), str(f[2])
            if (g, h) in doubled:
                facing.add((g, a))
            if (g, a) in doubled:
                facing.add((g, h))
        for gw in list(by_gw):
            for short, tid in id_by_short.items():
                if (gw, str(tid)) in doubled or (gw, str(tid)) in facing:
                    by_gw[gw].pop(short, None)
            if not by_gw[gw]:
                del by_gw[gw]
        if unjoined:
            log(f"   odds: {len(unjoined)} priced fixtures matched no scheduled "
                f"game and were dropped ({', '.join(unjoined[:5])})")
        if not by_gw:
            raise ValueError("no priced fixture could be joined to a gameweek")
        history = odds_mod.update_history(history, fx_by_gw, next_gw)
        # A game postponed out of a round still open must not keep its old
        # price there, or it counts twice once it is rescheduled.
        for g in list(history):
            if int(g) >= next_gw:
                history[g] = [r for r in history[g]
                              if pair_gw.get((id_by_short.get(r[0]), id_by_short.get(r[1]))) == int(g)]
        odds_ok = True
    except Exception as e:
        by_gw = {}
        if type(e).__name__ == "OddsSkipped":
            log(f"   odds not fetched this run ({e}) - keeping the previous market.json")
        else:
            log(f"!! odds not fetched ({e}) - keeping the previous market.json")

    # The market's own attack and defence for each side, from the last
    # odds.WINDOW rounds the books have priced -- rounds whose deadline has
    # passed, frozen at their last prices, plus the next one.
    try:
        if not MARKET_K:
            raise RuntimeError("MARKET_K is 0")
        mrat = odds_mod.implied_ratings(history, hfac, next_gw)
        if not mrat:
            raise ValueError("too few priced fixtures yet")
        bad = [s for s, v in mrat.items()
               if not (0.3 <= v["mA"] <= 3 and 0.3 <= v["mD"] <= 3)]
        if bad:
            raise ValueError(f"market rating out of range for {', '.join(bad)}")
        shorts = {t["short"] for t in teams.values()}
        missing = shorts - set(mrat)
        if missing:
            raise ValueError(f"no market rating for {', '.join(sorted(missing))}")
        for rec in teams.values():
            rec.update(mrat[rec["short"]])
        data["fit"]["kMarket"] = MARKET_K
        rounds = sorted(int(g) for g in history if int(g) <= next_gw and history[g])[-odds_mod.WINDOW:]
        log(f"market ratings from {sum(len(history[str(g)]) for g in rounds)} priced "
            f"fixtures (GW{rounds[0]}-{rounds[-1]}), kMarket={MARKET_K}")
    except Exception as e:
        for rec in teams.values():
            for k in ("mA", "mD", "mN"):
                rec.pop(k, None)
        data["fit"].pop("kMarket", None)
        log(f"!! market ratings not used ({e}) - xG ratings alone this build")
    return odds_ok, by_gw, remaining, history

def elevenify_step(teams, fixtures, next_gw, hfac, data, previous):
    """
    Read Elevenify's live sheet and attach its attack and defence to each team
    in `teams` (eA / eD / eN), setting data["fit"]["kEleven"] and
    data["elevenify"] (when it was read, and which rounds were used).

    Never raises. If the sheet cannot be read or does not check out, the
    last good Elevenify ratings in `previous` (the last data.json) are carried
    over for up to ELEVENIFY_STALE_DAYS; after that, or with none, the ratings
    go out without Elevenify -- the model the site ran before 6 Nov 2026.
    """
    keys = ("eA", "eD", "eN")
    if not ELEVENIFY_K:              # switched off: no fallback to an earlier read either
        for rec in teams.values():
            for k in keys:
                rec.pop(k, None)
        data["fit"].pop("kEleven", None)
        data.pop("elevenify", None)
        log("   Elevenify switched off (ELEVENIFY_K = 0)")
        return False
    try:
        req = urllib.request.Request(EL.SHEET, headers=UA)
        with urllib.request.urlopen(req, timeout=45) as r:
            text = _decode(r.read(), r.headers.get("Content-Encoding")).lstrip("﻿")
        sheet = EL.parse(text)
        last = min(38, next_gw + EL.WINDOW - 1)
        hist, dropped = EL.fixtures_by_gw(sheet, teams, fixtures, next_gw, last)
        if dropped:
            log(f"   Elevenify: {len(dropped)} fixtures left out ({'; '.join(dropped[:4])})")
        rat = odds_mod.implied_ratings(hist, hfac, last, window=EL.WINDOW, min_rounds=EL.MIN_ROUNDS)
        if not rat:
            raise ValueError("too few upcoming rounds in the sheet")
        bad = [s for s, v in rat.items() if not (0.3 <= v["mA"] <= 3 and 0.3 <= v["mD"] <= 3)]
        if bad:
            raise ValueError(f"Elevenify rating out of range for {', '.join(bad)}")
        missing = {t["short"] for t in teams.values()} - set(rat)
        if missing:
            raise ValueError(f"no Elevenify rating for {', '.join(sorted(missing))}")
        for rec in teams.values():
            v = rat[rec["short"]]
            rec.update({"eA": v["mA"], "eD": v["mD"], "eN": v["mN"]})
        rounds = sorted(int(g) for g in hist)
        data["fit"]["kEleven"] = ELEVENIFY_K
        data["elevenify"] = {"read": data["generated"], "rounds": [rounds[0], rounds[-1]],
                             "fixtures": sum(len(v) for v in hist.values())}
        log(f"Elevenify ratings from {data['elevenify']['fixtures']} projected fixtures "
            f"(GW{rounds[0]}-{rounds[-1]}), kEleven={ELEVENIFY_K}")
        return True
    except Exception as e:
        why = e
    # fall back to the last good read, if it is recent enough
    try:
        pe = (previous or {}).get("elevenify") or {}
        read = datetime.datetime.fromisoformat(pe["read"])
        age = datetime.datetime.now(datetime.timezone.utc) - read
        if age > datetime.timedelta(days=ELEVENIFY_STALE_DAYS):
            raise ValueError(f"last good read is {age.days} days old")
        old = previous["teams"]
        for tid, rec in teams.items():
            o = old[str(tid)]
            rec.update({k: o[k] for k in keys})
        data["fit"]["kEleven"] = previous["fit"]["kEleven"]
        data["elevenify"] = pe
        log(f"!! Elevenify sheet not read ({why}) - keeping its ratings from {pe['read'][:16]}")
        return False
    except Exception as e2:
        for rec in teams.values():
            for k in keys:
                rec.pop(k, None)
        data["fit"].pop("kEleven", None)
        data.pop("elevenify", None)
        log(f"!! Elevenify not used ({why}; no usable earlier read: {e2}) - ratings without it this build")
        return False


def score_against_market(data, market, blended=False):
    """
    Put the model's next-gameweek projection beside the market's and score it.

    bias  - do we project more goals than the market, on average
    rmse  - typical distance from it; the number to watch week to week
    r     - do we rank the teams the same way
    slope - regress market on model; ~1 means our spread is right, >1 too flat

    blended=False scores the xG model alone, ignoring the market ratings the
    site now blends in -- the honest test of our own modelling. blended=True
    scores what the site shows, which has partly borrowed from the market and
    so will always look closer to it.

    Read-only: it never touches a rating.
    """
    gw = data["nextGw"]
    fit = data["fit"]
    S = PT.strengths(data["teams"], data["matchesPlayed"], fit["kAtk"], fit["kDef"],
                     PROMOTED_K, fit.get("kMarket") if blended else None,
                     fit.get("kEleven") if blended else None)
    atk, dfn, base = S["ATK"], S["DEF"], S["base"]

    model = {}
    for fx in data["fixtures"]:
        if fx[0] != gw:
            continue
        h, a = str(fx[1]), str(fx[2])
        model[data["teams"][h]["short"]] = round(
            base * atk[h] * dfn[a] * fit["home"] * goal_scale(fit), 3)
        model[data["teams"][a]["short"]] = round(
            base * atk[a] * dfn[h] / fit["home"] * goal_scale(fit), 3)

    pairs = [(model[k], market[k]) for k in model if k in market]
    card = {"n": len(pairs)}
    if len(pairs) >= 4:
        n = len(pairs)
        errs = [x - y for x, y in pairs]
        mx = sum(x for x, _ in pairs) / n
        my = sum(y for _, y in pairs) / n
        sxy = sum((x - mx) * (y - my) for x, y in pairs)
        sxx = sum((x - mx) ** 2 for x, _ in pairs)
        syy = sum((y - my) ** 2 for _, y in pairs)
        card.update(
            bias=round(sum(errs) / n, 4),
            rmse=round(math.sqrt(sum(e * e for e in errs) / n), 4),
            r=round(sxy / math.sqrt(sxx * syy), 4) if sxx and syy else None,
            slope=round(sxy / sxx, 4) if sxx else None,
        )
    else:
        card.update(bias=None, rmse=None, r=None, slope=None)

    rows = sorted(({"team": k, "model": model[k], "market": market[k],
                    "diff": round(model[k] - market[k], 3)}
                   for k in model if k in market),
                  key=lambda r: -abs(r["diff"]))
    return {"model": model, "scorecard": card, "worst": rows[:5]}


def log(msg):
    print(msg, flush=True)
    # A part of the build that failed but did not stop it ("!! ...") used to
    # leave a green tick and nothing else. On GitHub Actions it is also raised
    # as a warning, so it shows on the run's summary page and in its list.
    if os.environ.get("GITHUB_ACTIONS") == "true" and str(msg).lstrip().startswith("!!"):
        print("::warning title=Data refresh::" + str(msg).strip().lstrip("!").strip()
              .replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A"), flush=True)


# ---------------------------------------------------------------- players ---

def strip_name(s):
    """Fold accents and punctuation so the two sources' spellings can meet."""
    out = unicodedata.normalize("NFD", s)
    out = "".join(c for c in out if unicodedata.category(c) != "Mn").lower()
    return re.sub(r"[^a-z ]", "", out).strip()


MATCH_MIN_GAP = 180      # a loose name match this far off on minutes is someone else


def match_player(full, web, pool, mins=None):
    """
    Find an Understat player for an FPL one. Tried in order of confidence:
    exact, one name being a subset of the other, shared surname, web name.

    mins: the FPL minutes. A loose (non-exact) candidate whose Understat
    minutes differ by more than MATCH_MIN_GAP is skipped -- Arsenal's
    Understat "Gabriel" (the centre-back) is a subset of Gabriel Martinelli
    and Gabriel Jesus too. An exact match is never skipped.
    """
    f, w = strip_name(full), strip_name(web)
    toks = f.split()
    if not toks:
        return None
    for cand in pool:
        if cand["n"] == f:
            return cand

    def near(cand):
        m = cand.get("min")
        return mins is None or m is None or abs(m - mins) <= MATCH_MIN_GAP

    loose = [c for c in pool if near(c)]
    for cand in loose:
        if cand["n"] and all(t in toks for t in cand["n"].split()):
            return cand
    for cand in loose:
        if all(t in cand["n"].split() for t in toks):
            return cand
    last = toks[-1]
    for cand in loose:
        if cand["n"] == last or cand["n"].endswith(" " + last):
            return cand
    bare = re.sub(r"^[a-z]\.", "", w).strip()
    for cand in loose:
        if bare and bare in cand["n"]:
            return cand
    return None


def _int_or_none(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def build_players(boot, season, short2name, short2id, played, offline=False):
    """Every FPL player, with non-penalty xG and shots joined from Understat.
    offline: Understat is down -- do not ask it. xG, xA and goals then come
    from FPL's own (Opta) figures, which count penalties; FPL has no shots,
    so main() carries those over from the last players.json (carry_shots)."""
    und_by_team, unmatched = {}, 0
    for sh, tid in ({} if offline else short2id).items():
        name = short2name.get(sh)
        if not name:
            continue
        try:
            d = get_json(f"{UND}/getTeamData/{SLUG[name]}/{season}",
                         {"X-Requested-With": "XMLHttpRequest"})
            und_by_team[tid] = [
                {"n": strip_name(p["player_name"]),
                 "npxg": float(p["npxG"]), "xa": float(p["xA"]),
                 # non-penalty goals: the actual output that npxG predicts.
                 # Optional, so a missing or odd field cannot cost a team its npxG.
                 "npg": _int_or_none(p.get("npg")),
                 "sh": int(p["shots"]), "min": int(p["time"])}
                for p in d["players"]]
        except Exception as e:
            log(f"   no Understat players for {sh}: {e}")
            und_by_team[tid] = []

    def per90(total, minutes):
        return round(total / minutes * 90, 3) if minutes and total is not None else None

    # Match everyone first: one Understat row may only go to one FPL player.
    # If several claim it, the one whose minutes are closest keeps it.
    matched = {}
    for e in boot["elements"]:
        if offline:
            break
        u = match_player(f"{e['first_name']} {e['second_name']}", e["web_name"],
                         und_by_team.get(e["team"], []), e["minutes"])
        if u is not None:
            matched[e["id"]] = u
    claims = collections.defaultdict(list)
    mins_of = {e["id"]: e["minutes"] for e in boot["elements"]}
    for pid, u in matched.items():
        claims[id(u)].append(pid)
    for pids in claims.values():
        if len(pids) > 1:
            u = matched[pids[0]]
            keep = min(pids, key=lambda pid: abs(mins_of[pid] - (u.get("min") or 0)))
            for pid in pids:
                if pid != keep:
                    del matched[pid]

    out = []
    for e in boot["elements"]:
        mins = e["minutes"]
        if offline:
            # FPL's Opta figures. Penalties included, so "npxg"/"npg" here
            # are really xG and goals; players.json says so (xgSource).
            npxg = float(e["expected_goals"])
            xa = float(e["expected_assists"])
            npg = e["goals_scored"]
            shots = None
        else:
            u = matched.get(e["id"])
            if u is None and mins > 0:
                unmatched += 1
            npxg = u["npxg"] if u else None
            xa = u["xa"] if u else None
            npg = u["npg"] if u else None
            shots = u["sh"] if u else None
        npxgi = (npxg + xa) if (npxg is not None and xa is not None) else None

        out.append({
            "i": e["id"], "n": e["web_name"], "t": e["team"], "p": e["element_type"],
            # FPL's permanent player code: the pages build his headshot URL from it.
            "pc": e["code"],
            "c": e["now_cost"], "own": float(e["selected_by_percent"]),
            "st": e["status"], "news": (e["news"] or "")[:90],
            "cop": e["chance_of_playing_next_round"],
            "min": mins, "starts": e["starts"],
            # Minutes per team game, NOT per start. Dividing by starts hands a
            # player with one start and two cameos 150 min/start, which cannot
            # happen in football. Against matches played it reads as availability
            # and is bounded by 90.
            "mpg": round(mins / played, 1) if played else None,
            "pts": e["total_points"],
            # FPL's own season bonus and points per game, from the same snapshot
            # as the points above (form.json stops at the last completed round).
            "bonus": e.get("bonus"),
            "ppg": float(e["points_per_game"]) if e.get("points_per_game") not in (None, "") else None,
            "dc": e["defensive_contribution"],
            "sv": e["saves"], "cs": e["clean_sheets"],
            "gc": e["goals_conceded"],
            "xgc": round(float(e["expected_goals_conceded"]), 2),
            "g": e["goals_scored"], "a": e["assists"],
            # Understat's goals minus penalties, so it lines up with npxG. FPL's
            # "g" counts penalties and would flatter whoever takes them.
            # While Understat is down this is FPL's goals (see xgSource).
            "npg": npg,
            "npxg": round(npxg, 2) if npxg is not None else None,
            "xa": round(xa, 2) if xa is not None else None,
            "npxgi": round(npxgi, 2) if npxgi is not None else None,
            "sh": shots,
            "pen": e["penalties_order"],
            "ck": e["corners_and_indirect_freekicks_order"],
            "fk": e["direct_freekicks_order"],
            # rates, all computed the same way so nothing is inconsistent
            "pts90": per90(e["total_points"], mins),
            "dc90": per90(e["defensive_contribution"], mins),
            "sv90": per90(e["saves"], mins),
            "cs90": per90(e["clean_sheets"], mins),
            "gc90": per90(e["goals_conceded"], mins),
            "xgc90": per90(float(e["expected_goals_conceded"]), mins),
            "npxg90": per90(npxg, mins), "xa90": per90(xa, mins),
            "npxgi90": per90(npxgi, mins), "sh90": per90(shots, mins),
            "npg90": per90(npg, mins), "a90": per90(e["assists"], mins),
        })
    if not offline:
        log(f"players: {len(out)} built, {unmatched} with minutes had no Understat row")
    return out


# ---------------------------------------------------------------- minutes ---
MINUTES_HORIZON = 8      # gameweeks of expected minutes and points written per player


def shown(p):
    """
    A probability as published: two places, and never 1.00 -- in the
    backtest the few players rated 99.5%+ started about 96% of the time.
    """
    return min(round(p, 2), 0.99)


def build_minutes(boot, raw_fixtures, next_gw, season, today=None, fetch=None, model=None, market=None):
    """
    The minutes model (minutes.py; claude/backtest-minutes.md) for every
    player: expected minutes in each of the next MINUTES_HORIZON gameweeks,
    and the chance of starting, of playing 60+ and of appearing at all in
    his next fixture.

    Reads one event/{gw}/live/ reply per gameweek played so far -- each lists
    every registered player with his minutes in every team fixture, a
    0-minute entry included when he did not play -- plus last season from
    minutes_prior.json. FPL's injury news is applied on top, then each side's
    line-up is filled back up to its usual shape.

    With `model` (data.json as just built) it also projects expected points
    (points.py) for each of those gameweeks, from the same per-fixture minutes,
    the side's expected goals from the fixture model -- or the bookmakers'
    number where `market` ({gw: {team id: xG}}) has one, as on the ticker --
    and each player's own record.

    Returns ({player id: fields}, summary). Raises if the rows look wrong, so
    the caller publishes the players without these fields rather than
    publishing something wrong.
    """
    fetch = fetch or get_json
    today = today or datetime.datetime.now(datetime.timezone.utc).date()

    finished = {f["id"]: (f["event"], f.get("kickoff_time") or "")
                for f in raw_fixtures
                if f.get("event") and (f.get("finished") or f.get("finished_provisional"))}
    lives = {gw: fetch(f"{FPL}/event/{gw}/live/")
             for gw in sorted({g for g, _ in finished.values()})}
    frows = MN.live_fixture_rows(lives, finished)
    rows = MN.live_rows(frows)

    # The rows must add up. Each gameweek, FPL's starts total exactly 22 per
    # fixture -- exact even in a double gameweek, where the split between the
    # two games is a guess (see live_fixture_rows), so the exact test is per
    # gameweek and the per-fixture one is loose. It is skipped for a gameweek
    # still being played: FPL's starts then include the game in progress. A
    # player FPL has since deleted could leave a gameweek a start or two
    # short, which is harmless. Anything else means the replies were read
    # wrongly. A finished fixture with no rows at all is FPL not having caught
    # up yet: skipped, and picked up on the next run.
    rows_fx = collections.Counter(f for _, f, _, _, _ in frows)
    per_fx = {f: 0 for f in rows_fx}
    for _, f, _, st, _ in frows:
        per_fx[f] += st
    live_gws = {f["event"] for f in raw_fixtures
                if f.get("event") and f["id"] not in finished}
    per_gw, fx_in_gw = collections.Counter(), collections.Counter()
    for f, n in per_fx.items():
        per_gw[finished[f][0]] += n
        fx_in_gw[finished[f][0]] += 1
    short = {gw: 22 * fx_in_gw[gw] - n for gw, n in per_gw.items()
             if gw not in live_gws and n != 22 * fx_in_gw[gw]}
    loose = {f: n for f, n in per_fx.items() if not 19 <= n <= 25}
    thin = {f: n for f, n in rows_fx.items() if n < 40}
    if any(v < 0 or v > 2 for v in short.values()) or loose or thin:
        raise ValueError(f"FPL's live rows do not add up -- starters short per gameweek {short}, "
                         f"odd fixtures {dict(list(loose.items())[:4])}, "
                         f"fixtures with under 40 players listed {dict(list(thin.items())[:4])}")
    if short:
        log(f"   minutes: gameweek(s) {short} a start or two short -- carrying on")
    missing = sorted(set(finished) - set(rows_fx))
    if missing:
        log(f"   minutes: {len(missing)} finished fixture(s) not in FPL's live data yet: {missing[:6]}")

    want = f"{season - 1}/{str(season)[2:]}"
    prior = {}
    if PRIOR_MIN.exists():
        pf = json.loads(PRIOR_MIN.read_text())
        if pf.get("season") == want:
            prior = pf["players"]
        else:
            log(f"!! minutes_prior.json is for {pf.get('season')}, not {want} -- "
                f"run `python minutes_prior.py {want.replace('/', '-')}` once the "
                f"archive has it. Using no prior season.")
    else:
        log("!! minutes_prior.json missing -- using no prior season")

    players = [e for e in boot["elements"] if e["element_type"] in MN.FPL_POS]
    pos_of = {e["id"]: MN.FPL_POS[e["element_type"]] for e in players}

    horizon = list(range(next_gw, min(38, next_gw + MINUTES_HORIZON - 1) + 1))
    fixtures = sorted((f for f in raw_fixtures if f.get("event") in horizon),
                      key=lambda f: (f["event"], f.get("kickoff_time") or "", f["id"]))

    # forecast every player for every fixture his side plays in the window,
    # then fill each side's line-up: one keeper, ten outfield players
    mem = {e["id"]: MN.fold(rows.get(e["id"], []),
                            MN.decode_prior(prior.get(str(e["code"]), [])))
           for e in players}
    by_team = collections.defaultdict(list)
    for e in players:
        by_team[e["team"]].append(e)
    fc, raw_sum = {}, {}
    for f in fixtures:
        gw = f["event"]; h = horizon.index(gw) + 1
        k = f.get("kickoff_time")
        day = datetime.date.fromisoformat(k[:10]) if k else today
        for t in (f["team_h"], f["team_a"]):
            groups = collections.defaultdict(list)
            for e in by_team[t]:
                av = MN.availability(e["status"], e["chance_of_playing_next_round"],
                                     e["news"], day, today, gw == next_gw)
                o = MN.forecast(mem[e["id"]], pos_of[e["id"]], e["now_cost"] / 10, h, av)
                groups[MN.group(pos_of[e["id"]])].append((e["id"], o, av))
            if gw == next_gw:
                raw_sum[(t, f["id"])] = sum(o["start"] for g in groups.values() for _, o, _ in g)
            for g, members in groups.items():
                filled = MN.fill_lineup([o for _, o, _ in members], MN.LINEUP[g],
                                        [a for _, _, a in members])
                for (pid, _, _), o in zip(members, filled):
                    fc[(pid, f["id"])] = (gw, o, t, f)

    # ---- expected points (points.py) ----
    # In its own try: a failure here costs the points, never the minutes.
    pts = None
    if model is not None:
        try:
            pts = expected_points(players, pos_of, fc, lives, finished, raw_fixtures, want, model, market)
        except Exception as e:
            log(f"!! points model not run ({e}) -- minutes published without expected points")

    out, filled_sum = {}, collections.Counter()
    for e in players:
        pid = e["id"]; xm = [0.0] * len(horizon); xp = [0.0] * len(horizon); first = None
        for f in fixtures:
            if (pid, f["id"]) in fc:
                gw, o, _, _ = fc[(pid, f["id"])]
                xm[horizon.index(gw)] += o["xmin"]
                if pts is not None:
                    xp[horizon.index(gw)] += pts[(pid, f["id"])]
                if gw == next_gw and first is None:
                    first = o
        rec = {"xm": [round(x) for x in xm]}
        if pts is not None:
            rec["xp"] = [round(x, 1) for x in xp]
        if first is not None:
            rec.update(ps=shown(first["start"]), p60=shown(first["p60"]), pa=shown(first["app"]))
            filled_sum[e["team"]] += first["start"]      # a double counts its first game
        out[pid] = rec

    # Before the fill, a side's chances of starting in a fixture should
    # already be roughly eleven -- a little under when injury news has taken
    # players out. Far outside that, the rows or the news were read wrongly.
    if not raw_sum:
        raise ValueError(f"no player has a fixture in GW{next_gw}")
    bad = {k: round(v, 1) for k, v in raw_sum.items() if not 7.0 <= v <= 14.0}
    if bad:
        raise ValueError(f"expected starters per side and fixture out of range before the fill: {bad}")
    n_rows = sum(len(v) for v in rows.values())
    log(f"minutes: {len(out)} players, {n_rows} player-fixtures this season "
        f"({len(lives)} gameweeks) + {len(prior)} players carried from "
        f"{want if prior else 'nowhere'}; starters per side before the line-up "
        f"fill {min(raw_sum.values()):.1f}-{max(raw_sum.values()):.1f}, after "
        f"{min(filled_sum.values()):.1f}-{max(filled_sum.values()):.1f}")
    if pts is not None:
        tops = sorted(((sum(r["xp"][:1]), pid) for pid, r in out.items()), reverse=True)[:3]
        log(f"points: next gameweek's top three {[(p, round(x, 1)) for x, p in tops]}")
    summary = {"gws": horizon, "priorSeason": want if prior else None,
               "built": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
               "about": "xm / xp: expected minutes / expected FPL points in each gameweek "
                        "listed in gws (0 = no fixture; a double adds both games). "
                        "ps / p60 / pa: chance of starting, of playing 60+ and of appearing "
                        "at all in the next fixture. See minutes.py and points.py."}
    return out, summary


def expected_points(players, pos_of, fc, lives, finished, raw_fixtures, want, model, market):
    """
    {(player id, fixture id): expected FPL points} for every forecast in fc,
    from points.py: each player's record this season (FPL's live data) and
    last season (points_prior.json), his minutes forecast, and his side's
    expected goals for and against from the fixture model -- or the
    bookmakers', exactly as the ticker shows them.
    """
    S = PT.strengths(model["teams"], model["matchesPlayed"],
                     model["fit"]["kAtk"], model["fit"]["kDef"], PROMOTED_K,
                     model["fit"].get("kMarket"), model["fit"].get("kEleven"))
    sides = {f["id"]: (f["team_h"], f["team_a"]) for f in raw_fixtures}
    team_of = {e["id"]: e["team"] for e in players}
    srows = PT.live_stat_rows(lives, finished)
    placed = PT.row_sides(srows, sides, team_of)
    sxg = PT.side_xg_live(srows, sides, team_of, placed)
    pprior = {}
    if PRIOR_PTS.exists():
        pp = json.loads(PRIOR_PTS.read_text())
        if pp.get("season") != want:
            log(f"!! points_prior.json is for {pp.get('season')}, not {want} -- using no prior season")
        elif pp.get("lam") not in (None, PT.LAM_P):
            log(f"!! points_prior.json was built with lam={pp.get('lam')}, points.py has "
                f"{PT.LAM_P} -- rebuild it with minutes_prior.py. Using no prior season.")
        else:
            pprior = pp["players"]
    else:
        log("!! points_prior.json missing -- every player starts from the price prior")
    per, unplaced = collections.defaultdict(list), 0
    for (pid, f), r in sorted(srows.items(), key=lambda kv: kv[1]["key"]):
        t = placed.get((pid, f))
        if t is None:
            unplaced += 1                        # moved clubs, and cannot tell from where
            continue
        opp = sides[f][1] if sides[f][0] == t else sides[f][0]
        per[pid].append(dict(r, tf=sxg.get((f, t), 0.0), ta=sxg.get((f, opp), 0.0), pos=pos_of[pid]))
    if unplaced:
        log(f"   points: {unplaced} appearance(s) by players who changed clubs left out")
    rate = {}
    for e in players:
        st = PT.record(per.get(e["id"], []), prior_state=pprior.get(str(e["code"])))
        rate[e["id"]] = PT.rates(st, pos_of[e["id"]], e["now_cost"] / 10)

    # market.json holds one number per side per gameweek, so in a double
    # gameweek it cannot say which game it priced. Those fixtures use the
    # model only.
    games = collections.Counter()
    for gw, o, t, f in fc.values():
        games[(gw, t, f["id"])] = 1
    per_gw = collections.Counter((gw, t) for gw, t, _ in games)
    out = {}
    for (pid, fid), (gw, o, t, f) in fc.items():
        opp = f["team_a"] if t == f["team_h"] else f["team_h"]
        mk = None if (per_gw[(gw, t)] > 1 or per_gw[(gw, opp)] > 1) else market
        gf, ga = PT.side_goals(S, str(t), str(opp), t == f["team_h"], gw,
                               model["fit"]["home"], goal_scale(model["fit"]), mk)
        out[(pid, fid)] = PT.expected(rate[pid], o, gf, ga, pos_of[pid])["total"]
    if not all(-3.0 <= x <= 25.0 for x in out.values()):
        raise ValueError("an expected points figure is out of range")
    return out


def market_for_points(teams):
    """market.json's per-gameweek prices as {gw: {team id: xG}} -- the ticker's view."""
    try:
        m = json.loads(OUT_M.read_text())
    except Exception:
        return None
    id_by_short = {t["short"]: tid for tid, t in teams.items()}
    out = {}
    for gw, row in (m.get("gw") or {}).items():
        r = {id_by_short[k]: v for k, v in row.items() if k in id_by_short}
        if r:
            out[int(gw)] = r
    return out or None


MINUTES_KEEP_HOURS = 72


def finished_fixtures(raw_fixtures):
    """{fixture id: (gameweek, kickoff)} for every fixture that has been played."""
    return {f["id"]: (f["event"], f.get("kickoff_time") or "")
            for f in raw_fixtures
            if f.get("event") and (f.get("finished") or f.get("finished_provisional"))}


# ------------------------------------------------------------------ form ---
# What each column of form.json holds, in order. Everything is FPL's own
# per-gameweek figure: xG and xA are Opta's, penalties included (Understat,
# which the season columns elsewhere use, has no per-gameweek feed here).
FORM_FIELDS = ("apps", "min", "starts", "pts", "g", "a", "xg", "xa", "xgi",
               "xgc", "cs", "gc", "sv", "dc", "bonus")
FORM_WINDOWS = (3, 5, 10)
_LIVE_KEYS = {"min": "minutes", "starts": "starts", "pts": "total_points", "g": "goals_scored",
              "a": "assists", "xg": "expected_goals", "xa": "expected_assists",
              "xgi": "expected_goal_involvements", "xgc": "expected_goals_conceded",
              "cs": "clean_sheets", "gc": "goals_conceded", "sv": "saves",
              "dc": "defensive_contribution", "bonus": "bonus"}


def completed_gameweeks(raw_fixtures):
    """Gameweeks that are over, in order. A round still in progress is left
    out, so it never shows as a short one. A round counts as over when all its
    fixtures are played -- or when a later round has started, so a match
    postponed on the day but still listed in its round does not drop the
    whole round from every window."""
    all_done, any_done = {}, {}
    for f in raw_fixtures:
        if f.get("event"):
            done = bool(f.get("finished") or f.get("finished_provisional"))
            all_done[f["event"]] = all_done.get(f["event"], True) and done
            any_done[f["event"]] = any_done.get(f["event"], False) or done
    started = sorted(g for g, d in any_done.items() if d)
    last_started = started[-1] if started else 0
    return sorted(g for g in all_done
                  if any_done.get(g) and (all_done[g] or g < last_started))


def build_form(raw_fixtures, fetch=None):
    """
    Each player's record over the last 3, 5 and 10 completed gameweeks, and
    over the season, summed from event/{gw}/live/ -- the rows FPL scores on.

    Windows are gameweeks, not matches: a blank gameweek is one game fewer
    and a double gameweek counts both games (FPL's live row already adds
    them). "apps" is gameweeks in which he played at all. A player with no
    minutes all season is left out; the page reads that as no record, not as
    zeros.

        {"gws": [...], "windows": {"3": [gws], "5": [...], "10": [...], "all": [...]},
         "fields": [...], "players": {id: {"3": [values], ..., "all": [...]}}}
    """
    fetch = fetch or get_json
    gws = completed_gameweeks(raw_fixtures)
    if not gws:
        raise ValueError("no completed gameweek yet")
    windows = {str(n): gws[-n:] for n in FORM_WINDOWS}
    windows["all"] = gws
    per_gw = {}                                   # gw -> {player id: {field: value}}
    for gw in gws:
        rows = {}
        for e in fetch(f"{FPL}/event/{gw}/live/").get("elements", []):
            st = e.get("stats") or {}
            r = {k: float(st.get(src) or 0) for k, src in _LIVE_KEYS.items()}
            r["apps"] = 1.0 if r["min"] > 0 else 0.0
            # one gameweek is at most two games (and a double can bring a big haul)
            if not (0 <= r["min"] <= 180 and 0 <= r["starts"] <= 2 and -10 <= r["pts"] <= 80):
                raise ValueError(f"GW{gw} live row out of range for player {e['id']}: "
                                 f"{r['min']} min, {r['pts']} pts")
            rows[e["id"]] = r
        # A reply that does not cover the round would read as everyone
        # scoring nothing. Each played match puts at least eleven a side on
        # the pitch; ask for nine in ten of those before trusting it.
        games = sum(1 for f in raw_fixtures if f.get("event") == gw
                    and (f.get("finished") or f.get("finished_provisional")))
        played = sum(1 for r in rows.values() if r["min"] > 0)
        if played < int(0.9 * 22 * games):
            raise ValueError(f"GW{gw} live data covers {played} players for {games} games")
        per_gw[gw] = rows
    players = {}
    ids = {pid for rows in per_gw.values() for pid, r in rows.items() if r["min"] > 0}
    for pid in ids:
        rec = {}
        for name, wgws in windows.items():
            tot = {k: 0.0 for k in FORM_FIELDS}
            for gw in wgws:
                r = per_gw[gw].get(pid)
                if r:
                    for k in FORM_FIELDS:
                        tot[k] += r[k]
            rec[name] = [round(tot[k], 2) if k in ("xg", "xa", "xgi", "xgc") else int(round(tot[k]))
                         for k in FORM_FIELDS]
        players[str(pid)] = rec
    # Nothing goes out that cannot be true: at most two games a gameweek.
    i = {k: n for n, k in enumerate(FORM_FIELDS)}
    for pid, rec in players.items():
        for name, v in rec.items():
            n = len(windows[name])
            if not (0 <= v[i["min"]] <= 180 * n and 0 <= v[i["apps"]] <= n
                    and 0 <= v[i["starts"]] <= 2 * n and -10 * n <= v[i["pts"]] <= 80 * n
                    and all(v[i[k]] >= 0 for k in ("g", "a", "xg", "xa", "xgi", "xgc", "cs", "gc", "sv", "dc", "bonus"))):
                raise ValueError(f"form out of range for player {pid}, window {name}: {v}")
            if rec["all"][i["min"]] < v[i["min"]]:
                raise ValueError(f"form window {name} has more minutes than the season for {pid}")
    return {"gws": gws, "windows": windows, "fields": list(FORM_FIELDS), "players": players}


# ------------------------------------------------------------------ bans ---
# Premier League 2026/27 yellow-card bans: (yellows, the club league game the
# count must be reached before). 5 before the club's 19th game is a one-match
# ban, 10 before its 32nd is two, 15 at any point is three. A threshold stays
# live while the club has played fewer games than its cut-off.
BAN_THRESHOLDS = ((5, 19), (10, 32), (15, None))


def team_games_played(raw_fixtures):
    """{team id: league games played}, from FPL's finished fixtures."""
    n = collections.Counter()
    for f in raw_fixtures:
        if f.get("finished") or f.get("finished_provisional"):
            n[f["team_h"]] += 1
            n[f["team_a"]] += 1
    return n


def ban_status(yellows, games_played, status):
    """
    A player's yellow-card position: yc (yellows), yth (the active threshold:
    the lowest one above his yellows whose cut-off has not passed), ytb
    (bookings to ban: yth - yc) and sus (FPL lists him as suspended).
    A suspended player is flagged instead: yth and ytb are None. So are they
    for a player already past every threshold.
    """
    if status == "s":
        return {"yc": yellows, "yth": None, "ytb": None, "sus": True}
    yth = next((t for t, cut in BAN_THRESHOLDS
                if t > yellows and (cut is None or games_played < cut)), None)
    return {"yc": yellows, "yth": yth,
            "ytb": yth - yellows if yth is not None else None, "sus": False}


def add_bans(players, elements, raw_fixtures):
    """Write ban_status() onto each player; returns how many are one booking from a ban."""
    games = team_games_played(raw_fixtures)
    by_id = {e["id"]: e for e in elements}
    for p in players:
        e = by_id[p["i"]]
        p.update(ban_status(e["yellow_cards"], games.get(e["team"], 0), e["status"]))
    return sum(1 for p in players if p["ytb"] == 1)


def defcon_record(raw_fixtures, fetch=None):
    """
    {player id: (games where he hit the DefCon threshold, games he played)}
    this season, from event/{gw}/live/.

    DefCon is a threshold per match, not a running total, so the hit rate is
    counted per fixture -- exact even in a double gameweek, because FPL's
    `explain` lists each fixture separately. A hit is a fixture where FPL
    awarded DefCon points: `explain` only lists defensive_contribution when
    the threshold was reached (10 for a defender, 12 otherwise), so the
    points FPL gave are the test and the threshold never has to be restated
    here. A game played is any fixture in which he had minutes.
    """
    fetch = fetch or get_json
    finished = finished_fixtures(raw_fixtures)
    out = {}
    for gw in sorted({g for g, _ in finished.values()}):
        for e in fetch(f"{FPL}/event/{gw}/live/").get("elements", []):
            hits, games = out.get(e["id"], (0, 0))
            for x in e.get("explain", []):
                if x["fixture"] not in finished:
                    continue
                st = {s["identifier"]: s for s in x["stats"]}
                if (st.get("minutes") or {}).get("value", 0) <= 0:
                    continue
                games += 1
                if (st.get("defensive_contribution") or {}).get("points", 0) > 0:
                    hits += 1
            if games:
                out[e["id"]] = (hits, games)
    return out


def keep_minutes(path, players, pdata, next_gw, now=None):
    """
    When the minutes model fails, carry the last published figures over --
    but only if they are from this season, cover exactly the same gameweeks,
    and are under MINUTES_KEEP_HOURS old. Anything else is dropped rather
    than shown for the wrong weeks or with news days out of date. Returns
    how many players kept figures.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    try:
        old = json.loads(pathlib.Path(path).read_text())
        mm = old.get("minutes") or {}
        built = datetime.datetime.fromisoformat(mm.get("built") or old["generated"])
        if (old.get("season") != pdata["season"] or (mm.get("gws") or [None])[0] != next_gw
                or now - built > datetime.timedelta(hours=MINUTES_KEEP_HOURS)):
            return 0
        prev = {q["i"]: q for q in old["players"]}
        kept = 0
        for p in players:
            q = prev.get(p["i"], {})
            if "xm" in q:
                p.update({k: q[k] for k in ("xm", "xp", "ps", "p60", "pa") if k in q})
                kept += 1
        if kept:
            pdata["minutes"] = dict(mm, stale=True, built=mm.get("built") or old["generated"])
        return kept
    except Exception:
        return 0


def derive_next_gw(events, now=None):
    """
    The gameweek the site should point at: the next one you can still transfer
    into.  Everything on the front end hangs off this, so it has to roll over
    the moment a deadline passes.

    Do NOT use ``event["finished"]``.  FPL only sets it once bonus points are
    confirmed and the round is data-checked, which lags the last kick-off by a
    day or more -- and stays False indefinitely if a fixture is postponed.  On
    7 Sep 2026 all ten GW3 matches were finished and ``finished`` was still
    False, which pinned the whole site to GW3.

    In order of trust:
      1. ``is_next`` -- FPL's own answer, flipped at each deadline.
      2. The first deadline still in the future.  Deterministic, and right even
         when the flags are mid-update.
      3. The first round not marked finished (the old behaviour, last resort).
      4. 38.
    """
    if not events:
        return 38
    now = now or datetime.datetime.now(datetime.timezone.utc)

    nxt = next((e["id"] for e in events if e.get("is_next")), None)
    if nxt:
        return nxt

    for e in events:
        raw = e.get("deadline_time")
        if not raw:
            continue
        when = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=datetime.timezone.utc)
        if when > now:
            return e["id"]

    # Past the last deadline of the season, or the calendar is unusable.
    cur = next((e["id"] for e in events if e.get("is_current")), None)
    if cur:
        return min(38, cur + 1) if cur < 38 else 38
    return next((e["id"] for e in events if not e.get("finished")), 38)


def next_gw_from_deadlines(deadlines, today=None):
    """
    Fallback for when FPL is unreachable and all we have is the date-only
    deadline list from the previous data.json.  A deadline dated today has not
    necessarily passed, so today still counts as upcoming.
    """
    today = today or datetime.date.today().isoformat()
    return next((i + 1 for i, d in enumerate(deadlines) if d[:10] >= today), 38)


def load_fpl(previous):
    """
    Fixtures, deadlines and difficulty ratings from the FPL API.

    The API refuses datacentre traffic often enough that this cannot be a hard
    dependency. When it will not answer we reuse whatever the last good
    data.json held — fixtures barely move, and the weekly change we actually
    care about is the expected goals, which come from Understat.
    """
    try:
        log("fetching FPL bootstrap…")
        boot = get_json(f"{FPL}/bootstrap-static/")
        log("fetching FPL fixtures…")
        raw = get_json(f"{FPL}/fixtures/")
        return {
            "live": True, "boot": boot, "rawFixtures": raw,
            "short2id": {t["short_name"]: t["id"] for t in boot["teams"]},
            # "code" is FPL's permanent club number; its shirt images are named by it.
            "meta": {t["id"]: {"name": t["name"],
                               "short": t["short_name"].lower(),
                               "code": t["code"]}
                     for t in boot["teams"]},
            "deadlines": [e["deadline_time"][:10] for e in boot["events"]],
            "deadlineTimes": [e["deadline_time"] for e in boot["events"]],
            "nextGw": derive_next_gw(boot["events"]),
            "fixtures": [[f["event"], f["team_h"], f["team_a"],
                          f["team_h_difficulty"], f["team_a_difficulty"]]
                         for f in raw if f["event"]],
        }
    except Exception as e:
        if not previous:
            raise RuntimeError(
                f"FPL unreachable and no previous data.json to fall back on — {e}")
        log(f"!! FPL unreachable ({e})")
        log("   falling back to the fixtures and deadlines already in data.json")
        meta = {int(k): {"name": v["name"], "short": v["short"],
                         **({"code": v["code"]} if "code" in v else {})}
                for k, v in previous["teams"].items()}
        return {
            "live": False, "boot": None, "rawFixtures": None,
            "short2id": {v["short"].upper(): k for k, v in meta.items()},
            "meta": meta,
            "deadlines": previous["deadlines"],
            "deadlineTimes": previous.get("deadlineTimes", []),
            "nextGw": None,          # worked out from the calendar below
            "fixtures": previous["fixtures"],
        }


class OddsSkipped(Exception):
    """Odds deliberately not fetched this run (cadence.py), not a failure."""


def _read_json(p):
    try:
        v = json.loads(p.read_text()) if p.exists() else {}
    except (OSError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def _write_state(state):
    """cadence.json: when the odds API was last asked, the credit balance it
    reported, and when the site last rebuilt. Written as soon as each happens,
    so a paid fetch is on record even if the build fails afterwards -- without
    it, every hourly wake-up would pay for the same fetch again."""
    try:
        OUT_S.write_text(json.dumps(state, indent=1) + "\n")
    except OSError as e:
        log(f"!! cadence.json not written ({e})")


def plan_run(state):
    """cadence.decide() on the files already in the repo. Never raises: if the
    decision itself goes wrong, rebuild without spending odds credits."""
    mode = (os.environ.get("REFRESH_ODDS") or "auto").strip().lower()
    if mode not in ("auto", "yes", "no"):
        mode = "auto"
    # Anything but the hourly schedule -- a hand-started run, or a run from a
    # laptop -- always rebuilds.
    manual = os.environ.get("GITHUB_EVENT_NAME", "") != "schedule"
    now = datetime.datetime.now(datetime.timezone.utc)
    # Today's balance, read free of charge. Kept in memory only -- written to
    # cadence.json with the rest of the state if this run goes on to build --
    # so a wake-up that does nothing still commits nothing.
    left = odds_mod.credits_left()
    if left is not None:
        state["credits"] = left
        state["creditsAt"] = now.isoformat(timespec="seconds")
    try:
        return cadence.decide(now, _read_json(OUT), _read_json(OUT_M), state,
                              mode=mode, manual=manual)
    except Exception as e:
        return True, False, f"schedule check failed ({e}), rebuilding without odds"


def ratings_from_understat(short2id, teams_meta, season):
    """
    The team ratings, fitted afresh from Understat: last season's matches set
    the long-run strength of every side, this season's so far set a26/d26.
    Returns what the rest of main() needs from it.
    """
    prev = season - 1
    # last season: everyone who was in the division
    anchor, _ = team_matches("Arsenal", prev)
    prev_shorts = sorted({opp for opp, *_ in anchor} | {"ARS"})
    short2name = {v: k for k, v in NAME2SHORT.items()}

    prev_matches, prev_share = {}, {}
    for sh in prev_shorts:
        ms, payload = team_matches(SLUG[short2name[sh]], prev)
        prev_share[sh] = np_share(payload)
        prev_matches[sh] = [(o, h, f * prev_share[sh][0], a * prev_share[sh][1])
                            for o, h, f, a in ms]

    log(f"last season: {len(prev_matches)} teams pulled")
    A, D, base, hfac = solve(prev_matches)
    fit = fit_k(prev_matches, A, D, base, hfac)

    # this season so far
    cur_shorts = sorted(short2id)
    cur_matches = {}
    for sh in cur_shorts:
        name = short2name.get(sh)
        if name is None:
            raise KeyError(f"no Understat name for FPL side {sh!r}")
        ms, payload = team_matches(SLUG[name], season)
        sa, sd = np_share(payload)
        cur_matches[sh] = [(o, h, f * sa, a * sd) for o, h, f, a in ms]

    log(f"this season: {len(cur_matches)} teams pulled")
    played = max((len(v) for v in cur_matches.values()), default=0)

    promoted = [sh for sh in cur_shorts if sh not in prev_matches]
    pa_rat = PROMOTED_PRIOR["a"] / base
    pd_rat = PROMOTED_PRIOR["d"] / base
    Aof = lambda t: pa_rat if t in promoted else A.get(t, 1.0)
    Dof = lambda t: pd_rat if t in promoted else D.get(t, 1.0)

    teams = {}
    for sh in cur_shorts:
        tid = short2id[sh]
        rec = dict(teams_meta[tid])
        if sh in promoted:
            rec["pa"], rec["pd"] = PROMOTED_PRIOR["a"], PROMOTED_PRIOR["d"]
            rec["promoted"] = 1
        else:
            rec["pa"] = round(A[sh] * base, 4)
            rec["pd"] = round(D[sh] * base, 4)

        sf = ef = sa = ea = 0.0
        for opp, home, f, a in cur_matches[sh]:
            m = hfac if home else 1 / hfac
            sf += f; ef += base * Dof(opp) * m
            sa += a; ea += base * Aof(opp) / m
        rec["a26"] = round(sf / ef * base, 4) if ef else rec["pa"]
        rec["d26"] = round(sa / ea * base, 4) if ea else rec["pd"]
        teams[str(tid)] = rec

    # penalties are stripped from the ratings; restore them when projecting goals
    tot = sum(m[2] for t in prev_matches for m in
              [(o, h, f / prev_share[t][0], a) for o, h, f, a in prev_matches[t]])
    npt = sum(m[2] for t in prev_matches for m in prev_matches[t])
    pen = round(tot / npt, 4) if npt else 1.0

    return {"teams": teams, "hfac": hfac, "kDef": fit["kDef"], "pen": pen, "played": played}


# Player fields that come from Understat. While it is down they are carried
# over from the last players.json as they were -- totals and per-90 together,
# so each pair stays consistent with itself.
UNDERSTAT_PLAYER_KEYS = ("npxg", "xa", "npxgi", "sh", "npg",
                         "npxg90", "xa90", "npxgi90", "sh90", "npg90")


SHOT_KEYS = ("sh", "sh90")


def carry_shots(players, path):
    """Understat is down: carry only the shots (sh, sh90) over from the last
    players.json, by FPL id -- FPL has no shot counts. Everything else comes
    from FPL (build_players(offline=True)). Returns how many got shots.

    The old file can hold one Understat row copied onto several teammates (the
    Gabriel mismatch). Those show up as identical (team, npxg, xa, sh, npg);
    only the one with the most minutes keeps the shots, the rest get none."""
    try:
        old_list = json.loads(path.read_text())["players"]
    except Exception:
        return 0
    groups = collections.defaultdict(list)
    for o in old_list:
        if o.get("sh"):
            groups[(o.get("t"), o.get("npxg"), o.get("xa"), o.get("sh"), o.get("npg"))].append(o)
    shared = set()
    for g in groups.values():
        if len(g) > 1:
            best = max(g, key=lambda o: o.get("min") or 0)
            shared.update(o["i"] for o in g if o is not best)
    old = {o["i"]: o for o in old_list}
    n = 0
    for p in players:
        o = old.get(p["i"])
        if not o or p["i"] in shared:
            continue
        for k in SHOT_KEYS:
            if k in o:
                p[k] = o[k]
        if o.get("sh") is not None:
            n += 1
    return n


def xg_source(understat_up, generated, path, ratings_as_of=None):
    """Top-level players.json fields saying where the xG came from.
    understatAsOf is when the Understat figures (now only shots) were last
    fetched: kept from the last players.json while Understat stays down."""
    if understat_up:
        return {"xgSource": "understat", "understatAsOf": generated}
    try:
        old = json.loads(path.read_text())
    except Exception:
        old = {}
    as_of = old.get("understatAsOf") or ratings_as_of or old.get("generated")
    return {"xgSource": "fpl", "understatAsOf": as_of, "stale": list(SHOT_KEYS)}


def carry_understat_fields(players, path):
    """Copy the Understat fields onto each player from the last players.json,
    by FPL id. Returns how many players had something to carry. A player new
    since then keeps the nulls build_players gave him."""
    try:
        old = {p["i"]: p for p in json.loads(path.read_text())["players"]}
    except Exception:
        return 0
    n = 0
    for p in players:
        o = old.get(p["i"])
        if not o:
            continue
        for k in UNDERSTAT_PLAYER_KEYS:
            if k in o:
                p[k] = o[k]
        n += 1
    return n


def ratings_frozen(previous, short2id, teams_meta, raw_fixtures):
    """
    The same shape as ratings_from_understat(), for when Understat is down:
    every side's ratings and the fitted constants as the last good data.json
    had them. FPL's own data -- fixtures, deadlines, injuries, prices, odds,
    minutes and expected points -- still refreshes around them. Matches
    played comes from FPL's finished fixtures where it can.
    """
    old = previous["teams"]
    teams = {}
    for sh, tid in sorted(short2id.items()):
        rec = dict(teams_meta[tid])
        o = old.get(str(tid))
        if not o:
            raise RuntimeError(f"Understat is down and the last data.json has no ratings for {sh}")
        for k in ("pa", "pd", "a26", "d26", "promoted"):
            if k in o:
                rec[k] = o[k]
        teams[str(tid)] = rec
    played = previous.get("matchesPlayed", 0)
    if raw_fixtures:
        n = collections.Counter()
        for f in raw_fixtures:
            if f.get("finished") or f.get("finished_provisional"):
                n[f["team_h"]] += 1; n[f["team_a"]] += 1
        if n:
            played = max(played, max(n.values()))
    fit = previous["fit"]
    return {"teams": teams, "hfac": fit["home"], "kDef": fit["kDef"], "pen": fit["pen"], "played": played}


# ------------------------------------------------------- Understat outages ---
# Understat supplies the xG behind the team ratings and the players' xG and
# shots -- and nothing else. When it is down (it was, for days, from 2 Nov 2026)
# a run keeps the team ratings exactly as the last good build had them
# (ratings_frozen), takes players' xG, xA and goals from FPL instead
# (build_players(offline=True)), carries only their shots over (carry_shots),
# and refreshes everything FPL and the bookmakers provide around them. Each such run says so
# with a warning annotation; it only fails if there is no earlier build at all.


def understat_reachable(tries=3, wait=10, timeout=20):
    """True only if Understat actually serves team data as JSON.

    Answering is not enough: during maintenance (from about 4 Nov 2026) the
    whole site, data endpoints included, returns a "We will come back soon"
    HTML page. The old any-answer check passed that, the JSON parse then failed
    and every run crashed. So ask a real data endpoint and parse the reply."""
    url = f"{UND}/getTeamData/Arsenal/{understat_season()}"
    for attempt in range(1, tries + 1):
        why = None
        try:
            req = urllib.request.Request(url, headers={**UA, "X-Requested-With": "XMLHttpRequest"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = json.loads(_decode(r.read(), r.headers.get("Content-Encoding")))
            if isinstance(body, dict) and body:
                return True
            why = "empty reply"
        except urllib.error.HTTPError as e:
            why = f"HTTP {e.code}"
        except (UnicodeDecodeError, json.JSONDecodeError, zlib.error) as e:
            why = "not JSON (maintenance page?)"
        except (urllib.error.URLError, OSError) as e:
            why = getattr(e, "reason", e)
        log(f"   Understat not serving data (try {attempt}/{tries}): {why}")
        if attempt < tries:
            time.sleep(wait * attempt)
    return False


def main():
    state = _read_json(OUT_S)
    build, want_odds, why = plan_run(state)
    if not build:
        log(f"nothing to do this hour: {why}")
        return
    # Before anything that could spend odds credits: with no Understat and no
    # earlier build there is nothing to publish, so stop before paying for odds.
    understat_up = understat_reachable()
    if not understat_up:
        try:
            last = json.loads(OUT.read_text())
            usable = len(last.get("teams", {})) == 20 and "fit" in last
        except Exception:
            usable = False
        if not usable:
            raise RuntimeError("Understat is unreachable and there is no earlier data.json "
                               "to carry its ratings over from -- nothing to build")
    log(f"rebuilding; odds {'fetched' if want_odds else 'skipped'} ({why})"
        + ("" if understat_up else "; Understat down, ratings frozen"))

    def fetch_priced():
        if not want_odds:
            raise OddsSkipped(why)
        # On record BEFORE the request: from here the API may charge.
        state["oddsAttempt"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        _write_state(state)
        priced, remaining = odds_mod.priced_fixtures()
        if cadence.as_int(remaining) is not None:
            state["credits"] = cadence.as_int(remaining)
            state["creditsAt"] = state["oddsAttempt"]
            _write_state(state)
        return priced, remaining

    previous = json.loads(OUT.read_text()) if OUT.exists() else None
    fpl = load_fpl(previous)
    short2id = fpl["short2id"]
    teams_meta = fpl["meta"]
    deadlines = fpl["deadlines"]
    fixtures = fpl["fixtures"]

    season = understat_season()
    if understat_up:
        r = ratings_from_understat(short2id, teams_meta, season)
        ratings_as_of = None                     # filled in with "generated" below
    else:
        r = ratings_frozen(previous, short2id, teams_meta, fpl["rawFixtures"])
        ratings_as_of = previous.get("ratingsAsOf") or previous["generated"]
        log(f"::warning title=Understat unreachable - ratings frozen::Understat is not answering, so team "
            f"ratings and players' shots stay as they were on {ratings_as_of[:16].replace('T', ' ')} UTC; "
            f"players' xG, xA and goals come from FPL instead. "
            f"Fixtures, injuries, prices, odds, minutes and expected points are refreshed as usual.")
    teams, hfac, played = r["teams"], r["hfac"], r["played"]
    short2name = {v: k for k, v in NAME2SHORT.items()}
    next_gw = fpl["nextGw"]
    if next_gw is None:
        next_gw = next_gw_from_deadlines(deadlines)
    log(f"{played} matches played, next GW{next_gw}"
        + ("" if fpl["live"] else "  (derived — FPL was unavailable)"))

    data = {
        "generated": datetime.datetime.now(datetime.timezone.utc)
                      .isoformat(timespec="seconds"),
        "season": f"{season}/{str(season + 1)[2:]}",
        "matchesPlayed": played,
        "nextGw": next_gw,
        "fit": {"kAtk": ATTACK_K, "kDef": r["kDef"],
                "home": round(hfac, 3), "pen": r["pen"], "level": GOAL_LEVEL},
        "promotedPrior": PROMOTED_PRIOR,
        "teams": teams,
        "deadlines": deadlines,
        "deadlineTimes": fpl["deadlineTimes"] or deadlines,
        "fixtures": fixtures,
        "fplLive": fpl["live"],
    }
    # When the team ratings were last fitted from Understat. Equal to
    # "generated" on a normal run; older while Understat is down.
    data["ratingsAsOf"] = ratings_as_of or data["generated"]

    # --- bookmaker odds, and the market's view of each side ----------------
    # Before data.json is written, because since 24 Oct 2026 the market's view
    # of each side feeds the ratings (MARKET_K). market_step() never raises.
    try:
        prev_m = json.loads(OUT_M.read_text()) if OUT_M.exists() else {}
    except ValueError:
        prev_m = {}
    odds_ok, by_gw, remaining, history = market_step(
        teams, fixtures, next_gw, hfac, data, prev_m, fetch_priced)

    # --- Elevenify's projections, a second outside view ----------------------
    # Also before data.json is written: it feeds the ratings (ELEVENIFY_K).
    # elevenify_step() never raises.
    elevenify_step(teams, fixtures, next_gw, hfac, data, previous)

    # --- refuse to publish anything that looks wrong -----------------------
    problems = []
    if len(data["teams"]) != 20:
        problems.append(f"{len(data['teams'])} teams, expected 20")
    if len(data["fixtures"]) < 300:
        problems.append(f"only {len(data['fixtures'])} fixtures")
    if len(data["deadlines"]) != 38:
        problems.append(f"{len(data['deadlines'])} deadlines, expected 38")
    if not (1 <= data["nextGw"] <= 38):
        problems.append(f"nextGw={data['nextGw']} is outside 1-38")
    # A gameweek whose own deadline has been and gone cannot be the next one.
    # This is the check that would have caught the GW3 stall on 7 Sep 2026:
    # GW3's deadline was the 4th, and nextGw was still 3.  Rescheduled matches
    # can put a team's played count ahead of the round number, so the calendar
    # is the thing to test against, not matchesPlayed.
    earliest = next_gw_from_deadlines(data["deadlines"])
    if data["nextGw"] < earliest:
        problems.append(
            f"nextGw={data['nextGw']} but its deadline "
            f"({data['deadlines'][data['nextGw'] - 1]}) has passed — "
            f"the calendar says GW{earliest}")
    for tid, t in data["teams"].items():
        for key in ("pa", "pd", "a26", "d26"):
            v = t.get(key)
            if v is None or not (0.05 < v < 6):
                problems.append(f"{t['name']} {key}={v}")
    if not (1.0 <= data["fit"]["home"] <= 1.4):
        problems.append(f"home factor {data['fit']['home']}")
    if not (0.8 <= data["fit"].get("level", 1.0) <= 1.2):
        problems.append(f"goal level {data['fit'].get('level')}")
    if problems:
        print("REFUSING TO WRITE — data failed validation:", file=sys.stderr)
        for p in problems:
            print("  -", p, file=sys.stderr)
        sys.exit(1)

    OUT.write_text(json.dumps(data, separators=(",", ":")))
    state["lastBuild"] = data["generated"]
    _write_state(state)

    if odds_ok:
        try:
            market = by_gw.get(str(next_gw), {})
            # Two scorecards. "scorecard" is the xG model alone -- the honest test
            # of our own modelling, since the blended one has borrowed from the very
            # market it is being scored against. "scorecardBlend" is what the site
            # actually shows. Read the first to judge the model.
            scored = score_against_market(data, market)
            blend = score_against_market(data, market, blended=True)
            OUT_M.write_text(json.dumps({
                "generated": data["generated"],
                "nextGw": next_gw,
                "creditsRemaining": remaining,
                "gw": by_gw,                  # every priced gameweek, for the ticker
                "market": market,             # the next one alone, for the scorecard
                "model": scored["model"],
                "scorecard": scored["scorecard"],
                "scorecardBlend": blend["scorecard"],
                "season": data["season"],     # the history below belongs to it
                "history": history,           # every round priced this season
            }, separators=(",", ":")))
            sc, sb = scored["scorecard"], blend["scorecard"]
            card = ("not enough priced fixtures to score" if sc["rmse"] is None else
                    f"xG alone: bias {sc['bias']:+.3f}, RMSE {sc['rmse']:.3f}, "
                    f"r {sc['r']:.3f}, slope {sc['slope']:.3f}; as shown: RMSE {sb['rmse']:.3f}")
            log(f"wrote {OUT_M.name}: GW{'/GW'.join(sorted(by_gw, key=int))} priced "
                f"({sum(len(v) for v in by_gw.values())} team-fixtures), {card} "
                f"({remaining} credits left)")
            for row in scored["worst"]:
                log(f"    {row['team'].upper():5} model {row['model']:.2f}  "
                    f"market {row['market']:.2f}  {row['diff']:+.2f}")
        except Exception as e:
            log(f"!! market.json not written ({e}) - keeping the previous one")

    # bookmaker odds were fetched above, before data.json, and written there

    # The odds run before the players now: the points model uses the same
    # bookmakers' numbers the ticker shows, and market.json is what the ticker
    # reads -- this run's if the odds were fetched, the last good one if not.
    # players are a separate file so the ticker never waits on them
    try:
        if fpl["boot"] is None:
            raise RuntimeError("FPL was unavailable, so there is no player data to build from")
        players = build_players(fpl["boot"], season, short2name, short2id, played,
                                offline=not understat_up)
        if not understat_up:
            carried = carry_shots(players, OUT_P)
            log(f"players: {len(players)} built; Understat down, xG from FPL, "
                f"shots carried over for {carried}")
        if len(players) < 300:
            raise ValueError(f"only {len(players)} players")
        pdata = {"generated": data["generated"], "season": data["season"],
                 **xg_source(understat_up, data["generated"], OUT_P, data.get("ratingsAsOf")),
                 "matchesPlayed": played, "nextGw": next_gw,
                 "teams": {k: {"name": v["name"], "short": v["short"]}
                           for k, v in data["teams"].items()},
                 "players": players}
        # One read of each gameweek's live data, shared by the DefCon hit
        # rate and the minutes model below.
        live_cache = {}
        def fetch_live(url):
            if url not in live_cache:
                live_cache[url] = get_json(url)
            return live_cache[url]

        # DefCon hit rate (dch / dcg): in its own try, so a failure costs
        # only that column.
        try:
            rec = defcon_record(fpl["rawFixtures"], fetch_live)
            for p in players:
                if p["p"] != 1:
                    p["dch"], p["dcg"] = rec.get(p["i"], (0, 0))
            bad = [p["i"] for p in players if p.get("dch", 0) > p.get("dcg", 0)]
            if bad:
                raise ValueError(f"more hits than games for {bad[:5]}")
            log(f"defcon: hit rate for {sum(1 for h, g in rec.values() if g)} players, "
                f"{sum(h for h, _ in rec.values())} hits in "
                f"{sum(g for _, g in rec.values())} player-games")
        except Exception as e:
            for p in players:
                p.pop("dch", None); p.pop("dcg", None)
            log(f"!! DefCon hit rate not built ({e}) -- players published without it")

        # Recent form (form.json): its own file and its own try. If it fails,
        # yesterday's form.json stays and nothing else is affected.
        try:
            form = build_form(fpl["rawFixtures"], fetch_live)
            OUT_F.write_text(json.dumps({"generated": data["generated"], "season": data["season"],
                                         "source": "fpl", **form}, separators=(",", ":")))
            log(f"form: {len(form['players'])} players over GW{form['gws'][0]}-GW{form['gws'][-1]}")
        except Exception as e:
            log(f"!! form not built ({e}) -- keeping the previous form.json")

        # Yellow-card bans (yc / yth / ytb / sus): also in their own try.
        try:
            one = add_bans(players, fpl["boot"]["elements"], fpl["rawFixtures"])
            log(f"bans: {sum(p['sus'] for p in players)} suspended, "
                f"{one} one booking from a ban")
        except Exception as e:
            for p in players:
                for k in ("yc", "yth", "ytb", "sus"):
                    p.pop(k, None)
            log(f"!! yellow-card bans not built ({e}) -- players published without them")

        # The minutes model goes in its own try: if it fails, the players
        # still publish. Yesterday's minutes are kept when they still cover
        # the same gameweeks -- a single failed fetch should not blank them --
        # and dropped once they would describe the wrong ones.
        try:
            mins, summary = build_minutes(fpl["boot"], fpl["rawFixtures"], next_gw, season,
                                          fetch=fetch_live,
                                          model=data, market=market_for_points(teams))
            for p in players:
                p.update(mins.get(p["i"], {}))
            pdata["minutes"] = summary
        except Exception as e:
            kept = keep_minutes(OUT_P, players, pdata, next_gw)
            log(f"!! minutes model not run ({e}) -- "
                + (f"kept the last run's figures for {kept} players" if kept
                   else "players published without it"))
        OUT_P.write_text(json.dumps(pdata, separators=(",", ":")))
        log(f"wrote {OUT_P.name}: {len(players)} players")
    except Exception as e:
        log(f"!! players not rebuilt ({e}) — keeping the previous players.json")
    print(f"wrote {OUT.name}: {len(data['teams'])} teams, "
          f"{data['matchesPlayed']} matches played, next GW{data['nextGw']}, "
          f"kAtk={data['fit']['kAtk']} kDef={data['fit']['kDef']} "
          f"home={data['fit']['home']} level={data['fit'].get('level', 1.0)}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"\nFAILED: {e}", file=sys.stderr)
        raise
