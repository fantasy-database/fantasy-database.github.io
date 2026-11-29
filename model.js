/*
 * model.js — the fixture model, in one place.
 *
 * These are the same calculations that have been inline in index.html: the
 * season blend, the fixture assembly, the ease/projection values, the anchors
 * that map a raw value onto a colour, and the colour ramp itself.
 *
 * They live here so the ticker, the planner and the comparison page all rate a
 * fixture identically. planner.test / model.test check this file against the
 * copy still inside index.html and fail if the two ever disagree.
 *
 * No DOM, no fetch. shade() takes its five colours as an argument so the file
 * runs under node for the tests; rampFromCss() is the browser convenience.
 */

/* ---------------------------------------------------------------------------
 * Team strengths
 *
 * Each side's attack and defence is a blend of this season and a prior, with
 * w = n/(n+k). Attack and defence get different k because they are not equally
 * repeatable — defence needs about three times the evidence. Promoted sides use
 * their own k, because they have no top-flight record to regress toward.
 * ------------------------------------------------------------------------- */
export function strengths(rec, matchesPlayed, kA, kD, kp, km = 0, ke = 0) {
  const b = {}, n = matchesPlayed;
  for (const id in rec) {
    const r = rec[id];
    const wa = n / (n + (r.promoted ? kp : kA));
    const wd = n / (n + (r.promoted ? kp : kD));
    b[id] = [wa * r.a26 + (1 - wa) * r.pa, wd * r.d26 + (1 - wd) * r.pd];
  }
  const ids = Object.keys(b);
  const la = ids.reduce((s, i) => s + b[i][0], 0) / ids.length;
  const ld = ids.reduce((s, i) => s + b[i][1], 0) / ids.length;
  const ATK = {}, DEF = {};
  ids.forEach(i => { ATK[i] = b[i][0] / la; DEF[i] = b[i][1] / ld; });
  const w = x => matchesPlayed / (matchesPlayed + x);
  const m0 = marketBlend(rec, ATK, DEF, km);
  // then Elevenify's projections the same way (eA / eD from eN fixtures)
  const m = marketBlend(rec, m0.ATK, m0.DEF, ke, ["eA", "eD", "eN"]);
  return { ATK: m.ATK, DEF: m.DEF, base: (la + ld) / 2, wA: w(kA), wD: w(kD), wP: w(kp) };
}

/*
 * Lean each side toward the bookmakers' view of it. update.py keeps every
 * round the books have priced and solves a market attack and defence for each
 * team (mA / mD, from mN priced fixtures). The xG ratings cannot see a summer
 * of transfers; the market can. Weight mN/(mN+km), blended in logs and
 * renormalised to mean 1, so one odd week of prices moves nothing much.
 * km = 0, or no market ratings, leaves the ratings untouched. points.py
 * market_blend() is the same function. claude/backtest-market-blend.md.
 * Called a second time with ["eA","eD","eN"] and ke for Elevenify's
 * projections (update.py ELEVENIFY_K, elevenify.py).
 */
export function marketBlend(rec, ATK, DEF, km, [ka, kd, kn] = ["mA", "mD", "mN"]) {
  const ids = Object.keys(ATK);
  if (!km || !ids.some(i => rec[i] && rec[i][ka] != null)) return { ATK, DEF };
  const A2 = {}, D2 = {};
  for (const i of ids) {
    const r = rec[i];
    if (r && r[ka] != null && r[kn]) {
      const w = r[kn] / (r[kn] + km);
      A2[i] = Math.exp((1 - w) * Math.log(ATK[i]) + w * Math.log(r[ka]));
      D2[i] = Math.exp((1 - w) * Math.log(DEF[i]) + w * Math.log(r[kd]));
    } else { A2[i] = ATK[i]; D2[i] = DEF[i]; }
  }
  const ma = ids.reduce((s, i) => s + A2[i], 0) / ids.length;
  const md = ids.reduce((s, i) => s + D2[i], 0) / ids.length;
  const outA = {}, outD = {};
  ids.forEach(i => { outA[i] = A2[i] / ma; outD[i] = D2[i] / md; });
  return { ATK: outA, DEF: outD };
}

/** Every team's fixtures between two gameweeks, in order. */
export function collect(fixtures, teamIds, from, to) {
  const out = {};
  for (const id of teamIds) out[id] = [];
  for (const [gw, h, a, hd, ad] of fixtures) {
    if (gw < from || gw > to) continue;
    out[h].push({ gw, opp: a, home: true,  fdr: hd });
    out[a].push({ gw, opp: h, home: false, fdr: ad });
  }
  for (const id in out) out[id].sort((x, y) => x.gw - y.gw);
  return out;
}

/* ---------------------------------------------------------------------------
 * Rating one fixture
 *
 * side "atk" is what the team should score; "def" is how likely they are to
 * keep it out. Two modes:
 *   ease — an opponent-quality index, comparable across gameweeks
 *   proj — the actual quantity: expected goals for, or clean sheet percentage
 * ------------------------------------------------------------------------- */
export function rawVal(side, teamId, fixture, S, home, mode, pen = 1, market = null) {
  // "fix" is the fixture as a whole: expected goals for minus expected goals
  // against. The goals against are the opponent's expected goals, read back out
  // of the clean-sheet chance (CS = e^-xGA), so it is built from exactly the two
  // numbers the Attack and Defence views show -- odds included -- and cannot
  // disagree with them. It only exists as a projection: an opponent index has
  // no goals in it to take away.
  if (side === "fix") {
    const f = rawVal("atk", teamId, fixture, S, home, "proj", pen, market);
    const cs = rawVal("def", teamId, fixture, S, home, "proj", pen, market);
    return f + Math.log(cs / 100);
  }
  // Where the bookmakers have priced the round, their number wins: over one or
  // two gameweeks the market sees the team news and rotation the ratings cannot.
  // `market` is { gameweek: { teamId: expected goals } }; a clean sheet is the
  // Poisson complement of what the OPPONENT is expected to score, exactly as
  // below, so both sources stay on one scale.
  if (mode === "proj" && market) {
    const g = market[fixture.gw];
    if (g) {
      const v = side === "atk" ? g[teamId] : g[fixture.opp];
      if (v != null) return side === "atk" ? v : Math.exp(-v) * 100;
    }
  }
  const m = fixture.home ? home : 1 / home;
  if (side === "atk") {
    return mode === "ease"
      ? S.DEF[fixture.opp] * m
      : S.base * S.ATK[teamId] * S.DEF[fixture.opp] * m * pen;
  }
  return mode === "ease"
    ? m / S.ATK[fixture.opp]
    : Math.exp(-(S.base * S.ATK[fixture.opp] * S.DEF[teamId] / m * pen)) * 100;
}

/*
 * Anchors turn a raw value into 0..1 goodness. They are fixed rather than
 * derived from the current window, so a colour means the same thing whether you
 * are looking at three gameweeks or nine.
 */
export const ANCHOR = {
  atk_ease: [0.70, 1.32], atk_proj: [0.85, 2.45],
  def_ease: [0.72, 1.42], def_proj: [8, 50],
  fix_proj: [-1.5, 1.5],
};

/** 0 = hardest, 1 = easiest. */
export function good(side, v, mode) {
  const [lo, hi] = ANCHOR[side + "_" + mode];
  return (v - lo) / (hi - lo);
}

/** Clamped, for anything that feeds a colour. */
export const goodClamped = (side, v, mode) => Math.max(0, Math.min(1, good(side, v, mode)));

/* ---------------------------------------------------------------------------
 * Colour bands
 *
 * A projected number is coloured by the band it lands in rather than by where
 * it sits on a ramp. The same xG always draws the same green, and a cell is
 * one of five colours rather than one of a thousand, which is what makes a
 * column readable at a glance.
 *
 *   xG   <1.00 | 1.00-1.29 | 1.30-1.59 | 1.60-2.24 | 2.25+
 *   CS    <15% |   15-24%  |   25-34%  |   35-44%  |   45%+
 *
 * Nahom's own table, set 22 September 2026; the top xG band raised from 2.00
 * to 2.25 at his request on 24 October 2026. The expected-goals row began as FPL
 * Joe's; the clean sheet row is his, and is deliberately stingier than theirs
 * in the middle — their grey starts at 20%, his at 25%, so a fixture has to be
 * a genuinely good one before it stops reading as red.
 *
 * The two rows are independent. That is a choice, not an oversight: a clean
 * sheet is the Poisson complement of the opponent's expected goals, so a scale
 * derived from the xG row would colour the two sides of a fixture as exact
 * opposites, and one derived from these numbers does not — a 2.25 xG attack is
 * dark green while the defence facing that same number reads red rather than
 * dark red. An earlier build did derive them and was rejected: it put far more
 * green on the defensive column than the raw clean sheet numbers deserve.
 * Judged in absolute terms, a 28% clean sheet is not a good fixture, whatever
 * the attack at the other end is rated.
 *
 * The ease index is not banded: it is an opponent-quality score rather than a
 * quantity, and the same index means different things to different teams, so
 * it keeps the continuous ramp.
 * ------------------------------------------------------------------------- */
export const BAND = {
  atk_proj: [1.00, 1.30, 1.60, 2.25],
  def_proj: [15, 25, 35, 45],
  // Expected goal difference, symmetric about an even game: grey is within a
  // quarter of a goal either way, the deepest colours three quarters or more.
  // Across 2026/27's remaining fixtures that splits 16/20/28/20/16 per cent.
  fix_proj: [-0.75, -0.25, 0.25, 0.75],
};

/*
 * Which band a raw value falls in: 0 = hardest … 4 = easiest. null = unbanded.
 *
 * It bands the number as PRINTED, not as held. A fixture rating 1.5996 shows
 * as "1.60" and has to be coloured as 1.60, or the grid draws a grey cell next
 * to a green one that reads the same.
 */
export function bandOf(side, v, mode) {
  const edges = BAND[side + "_" + mode];
  if (!edges) return null;
  // Rounded away from zero at a half, so -0.745 and +0.745 land in mirror
  // bands (Math.round alone takes -0.745 up to -0.74).
  const r2 = x => Math.sign(x) * Math.round(Math.abs(x) * 100) / 100;
  const shown = side === "def" ? Math.round(v) : side === "fix" ? r2(v) : Math.round(v * 100) / 100;
  let i = 0;
  if (side === "fix") {
    // Symmetric: -0.75 is as red as +0.75 is green, so an edge belongs to the
    // band further from even on either side of zero.
    while (i < edges.length && (edges[i] < 0 ? shown > edges[i] : shown >= edges[i])) i++;
    return i;
  }
  while (i < edges.length && shown >= edges[i]) i++;
  return i;
}

/*
 * What to hand shade(): the centre of the band where there are bands, and the
 * position along the ramp where there are not. It takes the RAW value, never a
 * goodness — a goodness has already thrown away the band.
 */
export function colourT(side, v, mode) {
  const b = bandOf(side, v, mode);
  return b == null ? goodClamped(side, v, mode) : b / 4;
}

/** The bands written out for a key, hardest first. */
export function bandLabels(side, mode) {
  const edges = BAND[side + "_" + mode];
  if (!edges) return null;
  if (side === "fix") {
    const n = v => (v > 0 ? "+" : v < 0 ? "\u2212" : "") + Math.abs(v).toFixed(2);
    return [n(edges[0]) + " or worse", n(edges[0]) + " to " + n(edges[1]),
            n(edges[1]) + " to " + n(edges[2]), n(edges[2]) + " to " + n(edges[3]),
            n(edges[3]) + " or better"];
  }
  const pct = side === "def";
  const step = pct ? 1 : 0.01;
  const n = v => pct ? String(Math.round(v)) : v.toFixed(2);
  const unit = pct ? "%" : "";
  const out = edges.map((e, i) => i === 0
    ? "<" + n(e) + unit
    : n(edges[i - 1]) + "\u2013" + n(e - step) + unit);
  out.push(n(edges[edges.length - 1]) + unit + "+");
  return out;
}

/** How a number should read: "1.84 xG", "42% CS", or a bare index. */
export function formatVal(side, v, mode, withUnit) {
  if (side === "fix") {
    const n = (v > 0.004 ? "+" : v < -0.004 ? "\u2212" : "") + Math.abs(v).toFixed(2);
    return withUnit ? `${n} goal difference` : n;
  }
  const n = mode === "ease" ? v.toFixed(2)
          : side === "atk" ? v.toFixed(2)
          : Math.round(v) + "%";
  if (!withUnit || mode === "ease") return n;
  return side === "atk" ? `${n} xG` : `${n} CS`;
}

/* ---------------------------------------------------------------------------
 * Colour
 * ------------------------------------------------------------------------- */
const hex2rgb = h => { h = h.replace("#", ""); return [0, 2, 4].map(i => parseInt(h.slice(i, i + 2), 16)); };
const mix = (a, b, t) => a.map((v, i) => Math.round(v + (b[i] - v) * t));

/** The five stops, hardest first, as [r,g,b] triples. */
export const rampFrom = hexes => hexes.map(hex2rgb);

/** Reads the stops out of the page's CSS custom properties. Browser only. */
export function rampFromCss(el) {
  const cs = getComputedStyle(el || document.documentElement);
  return rampFrom(["--hard", "--hard2", "--midc", "--easy2", "--easy"]
    .map(n => cs.getPropertyValue(n).trim()));
}

/**
 * t: 0 = hardest (dark red) … 1 = easiest (dark green).
 * Returns a background and a foreground that stays readable on it.
 */
export function shade(t, ramp) {
  t = Math.max(0, Math.min(1, t));
  const x = t * 4, i = Math.min(3, Math.floor(x));
  const rgb = mix(ramp[i], ramp[i + 1], x - i);
  const lum = (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255;
  return { bg: `rgb(${rgb.join(",")})`, fg: lum > 0.55 ? "#1A1611" : "#FFFFFF" };
}

/* ---------------------------------------------------------------------------
 * Rotating two of anything
 *
 * The rule the ticker uses for two teams and the comparison page uses for two
 * players is the same rule, and it lived in two places until this was written:
 * play whichever of the two has the better week, every week.
 *
 * Both callers build their own array first — the ticker from a team's fixture
 * ratings, the comparison page from a player's, which has to cope with blanks
 * and double gameweeks — and hand in two arrays of the same length. A gameweek
 * a side does not play is `null`, never a sentinel and never a number: a
 * sentinel averaged in put a negative expected-goals figure on screen once, and
 * the null is also what lets a side that actually plays beat a side that does
 * not when both rate 0.
 *
 *   avg  — the mean across the window of whoever you would have started
 *   gain — what rotating adds over simply owning the better of the two
 *   pick — one entry per week: which side to start (0 = a, 1 = b), its value,
 *          and whether neither of them plays
 * ------------------------------------------------------------------------- */
export function rotate(a, b) {
  if (a.length !== b.length) throw new Error("rotate(): the two series differ in length");
  let sum = 0, sa = 0, sb = 0;
  const pick = [];
  for (let i = 0; i < a.length; i++) {
    const blankA = a[i] == null, blankB = b[i] == null;
    const va = blankA ? 0 : a[i], vb = blankB ? 0 : b[i];
    // A side that plays always beats a side that does not, even where the
    // fixture it plays rates 0 — otherwise a blank week wins on a tie and the
    // strip tells you to start nobody.
    const takeA = (blankA !== blankB) ? !blankA : va >= vb;
    sa += va; sb += vb; sum += Math.max(va, vb);
    pick.push({ i, take: takeA ? 0 : 1, v: takeA ? va : vb, blank: blankA && blankB });
  }
  const n = a.length || 1, avg = sum / n;
  return { avg, gain: avg - Math.max(sa / n, sb / n), pick };
}

/* ---------------------------------------------------------------------------
 * Convenience
 * ------------------------------------------------------------------------- */

/** Turn data.json's teams into the {pa,pd,a26,d26,promoted} records strengths() wants. */
export function recordsFrom(teams) {
  const rec = {};
  for (const id in teams) {
    const t = teams[id];
    rec[id] = { pa: t.pa, pd: t.pd, a26: t.a26, d26: t.d26 };
    if (t.promoted) rec[id].promoted = 1;
    if (t.mA != null) { rec[id].mA = t.mA; rec[id].mD = t.mD; rec[id].mN = t.mN; }
    if (t.eA != null) { rec[id].eA = t.eA; rec[id].eD = t.eD; rec[id].eN = t.eN; }
  }
  return rec;
}

/**
 * market.json is keyed by three-letter short code; everything else here works in
 * FPL team ids. Translates one into the other, and returns null when there is
 * nothing usable — which is the normal state for every gameweek beyond the next
 * round or two, and the state every caller has to handle anyway.
 */
export function marketByTeamId(gwMap, teams) {
  if (!gwMap) return null;
  const idOf = {};
  for (const id in teams) idOf[teams[id].short] = id;
  const out = {};
  for (const gw in gwMap) {
    const row = {};
    for (const short in gwMap[gw]) if (idOf[short]) row[idOf[short]] = gwMap[gw][short];
    if (Object.keys(row).length) out[gw] = row;
  }
  return Object.keys(out).length ? out : null;
}

/**
 * Everything a page needs from one data.json, with the fitted constants as
 * defaults. Pass different k values to override them.
 */
/**
 * The next gameweek you can still transfer into.
 *
 * data.json carries a `nextGw`, but a scheduled build is hours old at best --
 * and on 7 Sep 2026 it sat on GW3 for a full day after GW3 had been played,
 * because FPL had not yet flipped that round's `finished` flag. So take
 * whichever is later, the file or the deadline calendar. It can only ever move
 * the window forward, never back.
 */
export function nextGwFrom(d) {
  const list = (d.deadlineTimes && d.deadlineTimes.length === d.deadlines.length)
    ? d.deadlineTimes : d.deadlines;
  const now = Date.now();
  let cal = 38;
  for (let i = 0; i < list.length; i++) {
    // A date with no time of day cannot tell us the cut-off hour, so the
    // deadline day itself still counts as upcoming.
    const t = list[i].length > 10
      ? Date.parse(list[i]) : Date.parse(list[i] + "T23:59:59Z");
    if (t > now) { cal = i + 1; break; }
  }
  return Math.min(38, Math.max(d.nextGw || 1, cal));
}


/**
 * The bookmakers' prices hold one number per team per gameweek. A team with
 * two games that week (a double gameweek) cannot be described by one number:
 * read for both games, it would count the same price twice. So every fixture
 * involving a team that plays twice is left to the model that week -- the
 * team itself, and the side it plays, whose clean sheet would otherwise rest
 * on that ambiguous price. That is the rule the points model uses
 * (update.py expected_points), so the fixture colours and the projected
 * points always come from the same source. update.py also drops these when
 * it writes market.json; this keeps an older file from doing the damage.
 */
export function singleGameMarket(market, fixtures) {
  if (!market) return null;
  const games = {}, opps = {};
  for (const [gw, h, a] of fixtures || []) {
    for (const [t, o] of [[h, a], [a, h]]) {
      const k = gw + ":" + t;
      games[k] = (games[k] || 0) + 1;
      (opps[k] = opps[k] || []).push(o);
    }
  }
  const twice = (gw, t) => (games[gw + ":" + t] || 0) > 1;
  const out = {};
  for (const gw in market) {
    const row = {};
    for (const t in market[gw])
      if (!twice(gw, t) && !(opps[gw + ":" + t] || []).some(o => twice(gw, o))) row[t] = market[gw][t];
    if (Object.keys(row).length) out[gw] = row;
  }
  return Object.keys(out).length ? out : null;
}

export function fromData(d, { kAtk, kDef, kPromoted = 4, kMarket, kEleven, home, pen, market = null } = {}) {
  market = singleGameMarket(market, d.fixtures);
  const rec = recordsFrom(d.teams);
  const S = strengths(rec, d.matchesPlayed,
    kAtk ?? d.fit.kAtk, kDef ?? d.fit.kDef, kPromoted, kMarket ?? d.fit.kMarket ?? 0,
    kEleven ?? d.fit.kEleven ?? 0);
  // The fitted constants are not a user setting — update.py measures them and
  // writes them into data.json — but the ticker lets a query string override
  // them for testing, so they are overridable here rather than in the page.
  // `level` scales every projected goal; it is fitted against the bookmakers
  // (update.py, GOAL_LEVEL). A data.json from before it existed reads as 1.
  // A ?pen= override for testing is still scaled by it.
  const H = home ?? d.fit.home, P = (pen ?? d.fit.pen) * (d.fit.level ?? 1);
  return {
    S, rec,
    home: H,
    pen: P,
    nextGw: nextGwFrom(d),
    teamIds: Object.keys(d.teams),
    fixtures: (from, to) => collect(d.fixtures, Object.keys(d.teams), from, to),
    market,
    /**
     * True when this fixture's number came from the odds rather than the model.
     * With a side, it asks about the number that side's cell actually shows: an
     * attacking figure is the team's own price, a clean sheet is the opponent's.
     * Without one, whether either end of the fixture is priced.
     */
    priced: (teamId, fixture, side) => {
      if (!market) return false;
      const g = market[fixture.gw];
      if (!g) return false;
      if (side === "atk") return g[teamId] != null;
      if (side === "def") return g[fixture.opp] != null;
      return g[teamId] != null || g[fixture.opp] != null;
    },
    rate: (side, teamId, fixture, mode = "proj") =>
      rawVal(side, teamId, fixture, S, H, mode, P, market),
  };
}
