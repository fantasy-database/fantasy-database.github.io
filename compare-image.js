import { downloadPng } from "./export.js";

export async function exportComparison(format, { players, projection, period, stats, fixtures }) {
  const landscape = format === "landscape";
  const canvas = document.createElement("canvas");
  const W = canvas.width = landscape ? 1600 : 1080;
  const H = canvas.height = landscape ? 900 : 1350;
  const ctx = canvas.getContext("2d");
  const theme = getComputedStyle(document.documentElement);
  const colour = name => theme.getPropertyValue("--" + name).trim();
  const ground = colour("ground"), surface = colour("surface"), border = colour("border");
  const ink = colour("ink"), muted = colour("muted"), accent = colour("accent");
  const pad = 48, gap = 24, width = W - 2 * pad, half = (width - gap) / 2;

  await Promise.allSettled(["800 44px Barlow", "600 27px Barlow", "600 24px 'Roboto Mono'"]
    .map(font => document.fonts.load(font)));

  function text(value, x, y, { size = 27, weight = 600, fill = ink, align = "left", max, mono = false } = {}) {
    ctx.font = `${weight} ${size}px ${mono ? "'Roboto Mono', monospace" : "Barlow, Arial, sans-serif"}`;
    ctx.fillStyle = fill;
    ctx.textAlign = align;
    ctx.fillText(value, x, y, max ?? W);
  }

  function box(x, y, w, h, fill) {
    ctx.beginPath();
    ctx.roundRect(x, y, w, h, 18);
    ctx.fillStyle = fill;
    ctx.fill();
  }

  function line(x, y, w, fill = border, height = 1) {
    ctx.fillStyle = fill;
    ctx.fillRect(x, y, w, height);
  }

  ctx.fillStyle = ground;
  ctx.fillRect(0, 0, W, H);
  text("Fantasy", pad, 66, { size: 33, weight: 800, fill: accent });
  const wordWidth = ctx.measureText("Fantasy ").width;
  text("DataBase", pad + wordWidth, 66, { size: 33, weight: 800 });
  line(pad, 88, width, accent, 3);
  text("FPL player comparison", pad, 144, { size: 46, weight: 800 });

  players.forEach((player, i) => {
    const x = pad + i * (half + gap);
    box(x, 177, half, 165, surface);
    line(x + 24, 199, 40, player.colour, 4);
    text(player.name, x + 24, 252, { size: 46, weight: 800, max: half * .53 });
    text(`${player.club}  ·  ${player.price}`, x + 24, 299, { size: 29, fill: muted, max: half * .53 });
    text(player.xp, x + half - 24, 248, { size: 50, weight: 800, align: "right", fill: player.best ? accent : ink, max: half * .30 });
    text(projection, x + half - 24, 299, { size: 23, align: "right", fill: muted, max: half * .42 });
  });

  function panel(x, y, w, title, subtitle, rows, rowHeight) {
    box(x, y, w, 104 + rows.length * rowHeight, surface);
    text(title, x + 24, y + 40, { size: 33, weight: 800 });
    text(subtitle, x + 24, y + 74, { size: 22, fill: muted });
    const sides = [x + w * .62, x + w * .85];
    sides.forEach((side, i) => line(side - 15, y + 77, 30, players[i].colour, 4));

    rows.forEach(({ label, values, best }, i) => {
      const top = y + 92 + i * rowHeight;
      line(x + 24, top, w - 48);
      const baseline = top + rowHeight / 2 + 9;
      text(label, x + 24, baseline, { max: w * .46 - 24 });
      values.forEach((value, j) => text(value, sides[j], baseline, {
        size: 24, align: "center", mono: true, fill: best?.[j] ? accent : ink, max: w * .215,
      }));
    });
  }

  const top = 369, rowHeight = landscape ? 62 : 70;
  panel(pad, top, landscape ? half : width, "Key stats", period, stats, rowHeight);
  if (fixtures.length) {
    panel(landscape ? pad + half + gap : pad,
      landscape ? top : top + 104 + stats.length * rowHeight + gap,
      landscape ? half : width, "Upcoming fixtures", "H = home  ·  A = away", fixtures, rowHeight);
  }

  line(pad, H - 72, width);
  text("Green marks the leading figure.", pad, H - 32, { size: 22, fill: muted });
  text("fantasydatabase.app", W - pad, H - 32, { size: 24, fill: accent, align: "right" });

  await downloadPng(canvas, `fdb-compare-${players.map(p => p.id).join("-")}-${format}.png`);
}
