/*
 * export.js — a page's table as a branded image, for posting.
 *
 * Draws straight onto a canvas: no library, no screenshot service, nothing
 * leaves the browser. The caller hands over exactly what is on screen (the
 * same rows, the same numbers, the same bands), so an image can never show a
 * figure the page does not.
 *
 *   exportImage({
 *     format:  "portrait" (1080x1350, TikTok / Instagram) | "landscape" (1600x900, X),
 *     title, subtitle,              // two lines at the top
 *     columns: [{label, sub}],      // the value columns, left to right
 *     rows:    [{label, sub, crest, cells:[{text, sub, band, dim, best} | null]}],
 *     tables:  [{heading, corner, columns, rows}]   // instead of one table: two,
 *                                                   // stacked or side by side
 *     corner:  "Team",              // heading over the label column
 *     note,                         // one line above the footer: source and key
 *     filename
 *   })
 *
 * band is 0 (hardest) to 4 (easiest), the five colours every page uses; leave
 * it out for a plain number. Rows that do not fit are cut, and the image says
 * how many were left out rather than squeezing them illegible.
 */

const SIZE = { portrait: [1080, 1350], landscape: [1600, 900] };
export const MAXCOLS = { portrait: 7, landscape: 12 };

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function loadImage(src) {
  return new Promise(res => {
    const im = new Image();
    im.onload = () => res(im); im.onerror = () => res(null);
    im.src = src;
  });
}

// The logo, as on the masthead.
const MARK = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 68 54" fill="none"><rect x="8" y="3" width="52" height="35" rx="4.5" stroke="#00FF87" stroke-width="4.5"/><g fill="#00FF87"><rect x="17" y="26" width="5.5" height="7" rx="1.2"/><rect x="25.5" y="22" width="5.5" height="11" rx="1.2"/><rect x="34" y="17.5" width="5.5" height="15.5" rx="1.2"/><rect x="42.5" y="12" width="5.5" height="21" rx="1.2"/></g><path d="M8 42h52l4 4.5H4L8 42Z" fill="#00FF87"/><path d="M3 47.5h62a2.5 2.5 0 0 1-2.5 2.5H5.5A2.5 2.5 0 0 1 3 47.5Z" fill="#00FF87"/><path d="M28 43.5h12l-1.5 1.8h-9L28 43.5Z" fill="#1E0021"/></svg>`;

function fit(ctx, text, max) {
  text = String(text ?? "");
  if (ctx.measureText(text).width <= max) return text;
  while (text.length > 1 && ctx.measureText(text + "…").width > max) text = text.slice(0, -1);
  return text + "…";
}

export async function renderImage(o) {
  const format = SIZE[o.format] ? o.format : "landscape";
  const [W, H] = SIZE[format];
  const S = format === "portrait" ? 1 : 1.04;
  const c = document.createElement("canvas");
  c.width = W; c.height = H;
  const ctx = c.getContext("2d");
  try {
    await Promise.all(["800 40px Barlow", "700 20px Barlow", "500 20px Barlow",
      "700 20px 'Roboto Mono'", "500 16px 'Roboto Mono'"].map(f => document.fonts.load(f)));
  } catch (e) { /* the fallback fonts still draw */ }

  const C = {
    ground: cssVar("--ground") || "#1E0021", surface: cssVar("--surface") || "#2E0634",
    surface2: cssVar("--surface-2") || "#3D0F44", border: cssVar("--border") || "#4B1A52",
    ink: "#FFFFFF", muted: cssVar("--muted") || "#B9A3BE", accent: cssVar("--accent") || "#00FF87",
    bp: [0, 1, 2, 3, 4].map(i => cssVar(`--b${i}p`)), bt: [0, 1, 2, 3, 4].map(i => cssVar(`--b${i}t`)),
  };
  const BAR = "Barlow, Arial, sans-serif", MONO = "'Roboto Mono', ui-monospace, monospace";

  ctx.fillStyle = C.ground; ctx.fillRect(0, 0, W, H);

  // ---- masthead: logo, wordmark, then the title and what it covers ----
  // Landscape has less height to give, so its masthead is tighter.
  const L = format === "landscape";
  const pad = 48, y0 = L ? 28 : 40;
  const mark = await loadImage("data:image/svg+xml;charset=utf-8," + encodeURIComponent(MARK));
  if (mark) ctx.drawImage(mark, pad, y0, 54, 43);
  ctx.textBaseline = "alphabetic";
  ctx.font = `800 ${34 * S}px ${BAR}`;
  ctx.fillStyle = C.accent; ctx.fillText("Fantasy", pad + 68, y0 + 36);
  const fw = ctx.measureText("Fantasy ").width;
  ctx.fillStyle = C.ink; ctx.fillText("DataBase", pad + 68 + fw, y0 + 36);
  ctx.fillStyle = C.accent; ctx.fillRect(pad, L ? 86 : 104, W - 2 * pad, L ? 3 : 4);

  ctx.font = `800 ${L ? 32 : 40}px ${BAR}`;
  ctx.fillStyle = C.ink; ctx.fillText(fit(ctx, o.title, W - 2 * pad), pad, L ? 128 : 162);
  ctx.font = `500 ${L ? 19 : 21}px ${BAR}`;
  ctx.fillStyle = C.muted; ctx.fillText(fit(ctx, o.subtitle || "", W - 2 * pad), pad, L ? 156 : 196);

  // ---- the tables ----
  // One table fills the space. Two (o.tables) stack in portrait and sit side
  // by side in landscape, each with its own small heading.
  const top = L ? 172 : 226, footH = L ? 64 : (o.note ? 96 : 70);
  const tableW = W - 2 * pad;
  const tables = o.tables || [{ corner: o.corner, columns: o.columns, rows: o.rows }];
  const crests = {};
  await Promise.all([...new Set(tables.flatMap(t => t.rows.map(r => r.crest)).filter(Boolean))]
    .map(async s => { crests[s] = await loadImage(`/crests/${s}.png`); }));

  const boxes = [];
  const areaH = H - top - footH, gap = 26;
  if (tables.length === 1) boxes.push([pad, top, tableW, areaH]);
  else if (L) {
    const w = (tableW - gap) / 2;
    tables.forEach((t, i) => boxes.push([pad + i * (w + gap), top, w, areaH]));
  } else {
    // stacked: height shared in proportion to rows, so neither table is cramped
    const n = tables.map(t => t.rows.length + 2), sum = n.reduce((x, y) => x + y, 0);
    let y = top;
    tables.forEach((t, i) => { const h = Math.floor((areaH - gap * (tables.length - 1)) * n[i] / sum);
      boxes.push([pad, y, tableW, h]); y += h + gap; });
  }

  let cut = 0, colsCut = false;
  tables.forEach((t, k) => {
    const [X, Y0, TW, TH] = boxes[k];
    let Y = Y0;
    if (t.heading) {
      ctx.font = `600 ${14}px ${MONO}`; ctx.fillStyle = C.accent;
      ctx.fillText(t.heading.toUpperCase(), X, Y + 14); Y += 26;
    }
    const maxC = MAXCOLS[format];
    const cols = t.columns.slice(0, maxC);
    if (t.columns.length > cols.length) colsCut = true;
    const labelW = t.labelW || (tables.length > 1 && L ? 210 : format === "portrait" ? 250 : 300);
    // side-by-side tables share the width between few columns, so let them grow
    const colW = Math.min(tables.length > 1 ? 260 : format === "portrait" ? 150 : 220, (TW - labelW) / Math.max(1, cols.length));
    const headH = L ? 42 : 46;
    const avail = TH - (Y - Y0) - headH;
    // two tables keep one row height between them, so neither looks oversized
    const rowH = Math.max(28, Math.min(tables.length > 1 ? 46 : 64, Math.floor(avail / Math.max(1, t.rows.length))));
    const fits = Math.max(1, Math.floor(avail / rowH));
    const rows = t.rows.slice(0, fits);
    cut += t.rows.length - rows.length;

    ctx.font = `600 ${15}px ${MONO}`;
    ctx.fillStyle = C.muted;
    ctx.fillText((t.corner || "").toUpperCase(), X + 10, Y + 28);
    cols.forEach((col, j) => {
      const x = X + labelW + j * colW;
      if (col.colour) { ctx.fillStyle = col.colour; ctx.fillRect(x + 8, Y + 2, 22, 3); }
      ctx.fillStyle = C.ink; ctx.font = `700 ${16}px ${MONO}`;
      ctx.fillText(fit(ctx, col.label, colW - 10), x + 8, Y + 20);
      if (col.sub) {
        ctx.fillStyle = C.muted; ctx.font = `500 ${13}px ${MONO}`;
        ctx.fillText(fit(ctx, col.sub, colW - 10), x + 8, Y + 38);
      }
    });
    ctx.fillStyle = C.border; ctx.fillRect(X, Y + headH - 2, TW, 1);

    const big = Math.min(26, Math.max(15, rowH * 0.42));
    rows.forEach((r, i) => {
      const y = Y + headH + i * rowH;
      if (i % 2) { ctx.fillStyle = "rgba(255,255,255,.025)"; ctx.fillRect(X, y, TW, rowH); }
      let lx = X + 10;
      if (r.crest && crests[r.crest]) {
        const cs = Math.min(30, rowH - 10);
        ctx.drawImage(crests[r.crest], lx, y + (rowH - cs) / 2, cs, cs); lx += cs + 12;
      }
      ctx.fillStyle = C.ink; ctx.font = `700 ${Math.min(24, big)}px ${BAR}`;
      const ly = r.sub && rowH >= 44 ? y + rowH / 2 - 2 : y + rowH / 2 + big * 0.36;
      ctx.fillText(fit(ctx, r.label, labelW - (lx - X) - 8), lx, ly);
      if (r.sub && rowH >= 44) {
        ctx.fillStyle = C.muted; ctx.font = `500 ${14}px ${MONO}`;
        ctx.fillText(fit(ctx, r.sub, labelW - (lx - X) - 8), lx, ly + 19);
      }
      cols.forEach((_, j) => {
        const cell = r.cells[j];
        const x = X + labelW + j * colW;
        const cx = x + 3, cy = y + 3, cw = colW - 6, ch = rowH - 6;
        if (!cell) return;
        const b = Number.isInteger(cell.band) ? cell.band : null;
        ctx.fillStyle = "rgba(255,255,255,.04)"; ctx.fillRect(cx, cy, cw, ch);
        if (b !== null) {
          const g = ctx.createLinearGradient(cx, 0, cx + cw, 0);
          g.addColorStop(0, C.bp[b] + "33"); g.addColorStop(.72, C.bp[b] + "00");
          ctx.fillStyle = g; ctx.fillRect(cx, cy, cw, ch);
          ctx.fillStyle = C.bp[b]; ctx.fillRect(cx, cy, 4, ch);
        }
        // Tall rows put the opponent under the number; short ones put it beside it.
        // `best` is the green the site uses for the better figure.
        const two = cell.sub && ch >= 38;
        ctx.fillStyle = cell.dim ? C.muted : cell.best ? C.accent : b !== null ? C.bt[b] : C.ink;
        ctx.font = `700 ${Math.min(22, big * .9)}px ${MONO}`;
        const base = two ? cy + ch / 2 + 1 : cy + ch / 2 + Math.min(22, big * .9) * .36;
        const tx = fit(ctx, cell.text, cw - 14);
        ctx.fillText(tx, cx + 11, base);
        if (two) {
          ctx.fillStyle = C.muted; ctx.font = `500 ${13}px ${MONO}`;
          ctx.fillText(fit(ctx, cell.sub, cw - 14), cx + 11, cy + ch / 2 + 17);
        } else if (cell.sub) {
          const tw = ctx.measureText(tx + "  ").width;
          ctx.fillStyle = C.muted; ctx.font = `500 ${13}px ${MONO}`;
          if (cw - 14 - tw > 40) ctx.fillText(fit(ctx, cell.sub, cw - 14 - tw), cx + 11 + tw, base);
        }
      });
    });
  });

  // ---- footer: the address, the source, anything cut ----
  const fy = H - footH;
  ctx.fillStyle = C.border; ctx.fillRect(pad, fy + 6, tableW, 1);
  ctx.font = `500 ${15}px ${BAR}`; ctx.fillStyle = C.muted;
  let note = o.note || "";
  if (cut > 0) note = `${cut} more not shown. ` + note;
  if (colsCut) note = `Some columns not shown. ` + note;
  if (note) ctx.fillText(fit(ctx, note, L ? tableW - 260 : tableW), pad, L ? H - 40 : fy + 34);
  ctx.font = `700 ${20}px ${BAR}`; ctx.fillStyle = C.accent;
  const site = "fantasydatabase.app";
  ctx.fillText(site, W - pad - ctx.measureText(site).width, H - 26);
  ctx.font = `500 ${L ? 13 : 14}px ${BAR}`; ctx.fillStyle = C.muted;
  ctx.fillText("Estimates, not advice. Not affiliated with the Premier League or FPL.", pad, L ? H - 18 : H - 28);
  return c;
}

export async function exportImage(o) {
  const canvas = await renderImage(o);
  await downloadPng(canvas, (o.filename || "fantasydatabase") + `-${o.format}.png`);
}

export async function downloadPng(canvas, filename) {
  const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/png"));
  if (!blob) throw new Error("Could not encode PNG");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 4000);
}

/*
 * The two buttons every exporting page shows. `build(format)` returns the
 * options above, built from whatever the page is showing at that moment.
 */
export function exportButtons(el, build) {
  el.innerHTML = `<span class="vh">Download as an image:</span>`
    + `<button type="button" class="btn sm" data-fmt="landscape" title="1600 × 900, for X">Image · landscape</button>`
    + `<button type="button" class="btn sm" data-fmt="portrait" title="1080 × 1350, for TikTok and Instagram">Image · portrait</button>`;
  el.addEventListener("click", async e => {
    const b = e.target.closest("button[data-fmt]"); if (!b) return;
    const o = build(b.dataset.fmt); if (!o) return;
    b.disabled = true;
    try { await exportImage({ ...o, format: b.dataset.fmt }); }
    finally { b.disabled = false; }
  });
}
