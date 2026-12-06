/*
 * site.js — the small things every page needs, in one place.
 *
 * Crests, headshots, escaping, loading the data files, the "updated" stamp and
 * what to say when something fails. Each page had its own copy of most of
 * this; four copies of the club colours had already started to differ in
 * where they fell back.
 *
 * No model and no rules here: those are model.js and planner.js.
 */

export const CLUB = {ars:"#EF0107",avl:"#670E36",bou:"#DA291C",bre:"#E30613",bha:"#0057B8",
  che:"#034694",cov:"#6CACE4",cry:"#1B458F",eve:"#003399",ful:"#CC0000",hul:"#F18A01",
  ips:"#3A64A3",lee:"#FFCD00",liv:"#C8102E",mci:"#6CABDD",mun:"#DA291C",new:"#41B6E6",
  nfo:"#DD0000",tot:"#132257",sun:"#EB172B"};

export const esc = s => String(s ?? "").replace(/[&<>"']/g,
  c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

/** A club crest from /crests; if the image fails the span falls back to a club-colour bar. */
export const crest = (short, size) => `<span class="crest" style="--c:${CLUB[short]||"#888"};--cs:${size}px">`
  + `<img src="/crests/${esc(short)}.png" alt="" width="${size}" height="${size}" decoding="async" onerror="this.remove()"></span>`;

/* A player's headshot from the Premier League's image server, built from his
   FPL code (pc in players.json). The crest sits underneath, so a missing code
   or a photo that fails to load still shows something. */
const PHOTO = (code, size) => `https://resources.premierleague.com/premierleague25/photos/players/${size}/${code}.png`;
export const headshot = (p, short, size, big) => p.pc == null ? crest(short, size)
  : `<span class="hs${big ? " big" : ""}" style="--hs:${size}px">${crest(short, big ? 22 : size)}`
  + `<img src="${PHOTO(+p.pc, big ? "110x140" : "40x40")}" alt="" loading="lazy" decoding="async"`
  + ` referrerpolicy="no-referrer" onerror="this.remove()"></span>`;

/** Run a DOM update as a View Transition (a quick cross-fade) where the browser
    has them and the visitor has not asked for less motion; otherwise just run it. */
let arriving = null;   // the page-to-page transition, while it plays: starting another would cut it short
addEventListener("pagereveal", e => { if (e.viewTransition) { arriving = e.viewTransition; e.viewTransition.finished.finally(() => { arriving = null; }); } });
const canAnimate = () => !!document.startViewTransition && !arriving && performance.now() >= 600
  && !matchMedia("(prefers-reduced-motion: reduce)").matches;
// A transition cut short by a newer one rejects `ready`; that is expected, not an error.
const run = fn => { const vt = document.startViewTransition(fn); vt.ready.catch(() => {}); return vt; };
export const smooth = fn => { if (!canAnimate()) return fn(); run(fn); };

/** A pill control (.seg) changing option: the white pill slides to the new
    button and the view it controls cross-fades. `fn` makes the change.
    The pill is named only for the length of the transition, so several
    controls on one page never share a name. */
export const segSwap = (seg, fn) => {
  if (!canAnimate()) return fn();
  const pill = () => seg.querySelector('[aria-pressed="true"]');
  const tag = b => { if (b) b.style.viewTransitionName = "segpill"; };
  const untag = b => { if (b) b.style.viewTransitionName = ""; };
  const from = pill(); tag(from);
  run(() => { untag(from); fn(); tag(pill()); }).finished.then(() => untag(pill()), () => untag(pill()));
};

const MON = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
/** "29 Nov" from an ISO date or timestamp, without a time-zone shift for plain dates. */
export const dayMonth = iso => {
  if (!iso) return "";
  if (iso.length <= 10) { const [, m, d] = iso.split("-").map(Number); return d + " " + MON[m - 1]; }
  return new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short" });
};

/*
 * The data files change every couple of hours. They used to be fetched with
 * ?t=<now>, which made every visit download all of them again. "no-cache"
 * still asks the server every time, but a file that has not changed comes back
 * as a short "not modified" instead of half a megabyte.
 */
export async function getJSON(name, { optional = false } = {}) {
  try {
    const r = await fetch(name, { cache: "no-cache" });
    if (!r.ok) throw new Error(`${name}: ${r.status}`);
    return await r.json();
  } catch (e) {
    if (optional) return null;
    throw e;
  }
}

/*
 * How old the data is. A build is scheduled every two hours (hourly before
 * a deadline), but GitHub runs scheduled jobs late or skips them when it is
 * busy: in Nov 2026 the real gap was 8-9 hours. So the warning waits for
 * 18 hours, about two of those gaps, which means several runs have
 * failed in a row. That is said once, plainly, under the masthead; the numbers
 * still show, because yesterday's projections beat a blank page.
 */
export const STALE_HOURS = 18;
export function ageHours(iso, now = Date.now()) {
  const t = Date.parse(iso);
  return Number.isFinite(t) ? (now - t) / 3.6e6 : null;
}
const agoText = h => h < 48 ? `${Math.round(h)} hours ago` : `${Math.round(h / 24)} days ago`;

/** Fills the eyebrow stamp and, if the data is overdue, the amber line under the masthead. */
export function stamp(parts, generated) {
  const el = document.getElementById("stamp");
  const h = ageHours(generated);
  const when = generated ? `updated ${dayMonth(generated)} ${new Date(generated)
    .toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })}` : "";
  if (el) {
    el.textContent = [...parts, when].filter(Boolean).join(" · ");
    if (generated) el.title = "Data last rebuilt " + new Date(generated).toLocaleString("en-GB");
  }
  const bar = document.getElementById("stale");
  if (bar && h !== null && h > STALE_HOURS) {
    bar.hidden = false;
    bar.innerHTML = `<b>These figures may be out of date.</b> The data was last refreshed ${agoText(h)}, `
      + `so recent injuries, price changes and team news may be missing.`;
  }
}

/** A failure the reader can act on. Never a stack trace, never repository instructions. */
export function failHtml(what, { retry = true } = {}) {
  return `<div class="failbox" role="alert"><b>${esc(what)}</b>`
    + `This is usually a brief network problem, or the site updating its data. `
    + `Try again in a minute.`
    + (retry ? `<br><button type="button" class="btn" onclick="location.reload()">Reload the page</button>` : "")
    + `</div>`;
}

/* ---- remembered across pages -----------------------------------------------
 * The gameweek window you last set, so Fixtures and Compare open where you
 * left them. Kept for the session only: a window from last week would point
 * at gameweeks that have already been played.
 */
export function rememberWindow(from, to) {
  try { sessionStorage.setItem("fdb-window", JSON.stringify({ from, to })); } catch (e) {}
}
export function recallWindow(first) {
  try {
    const w = JSON.parse(sessionStorage.getItem("fdb-window") || "null");
    if (w && Number.isInteger(w.from) && Number.isInteger(w.to) && w.from >= first && w.to <= 38 && w.from <= w.to) return w;
  } catch (e) {}
  return null;
}

/* ---- the watchlist ---------------------------------------------------------
 * Player ids, saved in this browser only. Shared by Players, Compare and the
 * Planner, so a star set on one shows on the others.
 */
const WATCH_KEY = "fdb-watch-v1";
export function watchlist() {
  try {
    const a = JSON.parse(localStorage.getItem(WATCH_KEY) || "[]");
    return new Set(Array.isArray(a) ? a.filter(Number.isInteger) : []);
  } catch (e) { return new Set(); }
}
export const WATCH_MAX = 200;
export function toggleWatch(id) {
  const s = watchlist();
  if (s.has(id)) s.delete(id);
  else if (s.size < WATCH_MAX) s.add(id);
  try { localStorage.setItem(WATCH_KEY, JSON.stringify([...s])); } catch (e) {}
  return s.has(id);
}

/** Says something to a screen reader without moving focus or showing anything. */
export function announce(text) {
  let el = document.getElementById("sr-status");
  if (!el) {
    el = document.createElement("div");
    el.id = "sr-status"; el.className = "vh"; el.setAttribute("role", "status"); el.setAttribute("aria-live", "polite");
    document.body.appendChild(el);
  }
  el.textContent = ""; setTimeout(() => { el.textContent = text; }, 50);
}

/** Copies a link to the clipboard, falling back to the share sheet or a prompt. */
export async function shareLink(url, btn) {
  const say = t => {
    announce(t);
    if (!btn) return; const o = btn.dataset.label || btn.textContent;
    btn.dataset.label = o; btn.textContent = t; setTimeout(() => { btn.textContent = o; }, 1800); };
  try { await navigator.clipboard.writeText(url); say("Link copied"); return; } catch (e) {}
  try { if (navigator.share) { await navigator.share({ url }); return; } } catch (e) {}
  window.prompt("Copy this link:", url);
}
