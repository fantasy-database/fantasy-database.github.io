import { downloadPng } from "./export.js";

// html2canvas serializes SVG separately from the surrounding document.
function inlineChartStyles(chart) {
  for (const node of chart.querySelectorAll(".gl,.ax,.lab,circle")) {
    const style = getComputedStyle(node);
    for (const property of ["fill", "stroke", "stroke-width", "font-family", "font-size", "font-weight"]) {
      node.style.setProperty(property, style.getPropertyValue(property));
    }
  }
}

// The renderer accepts rgba() stops, while browsers serialize color-mix() as color(srgb …).
function normalizeTileGradients(image) {
  const srgb = /color\(srgb ([\d.]+) ([\d.]+) ([\d.]+) \/ ([\d.]+)\)/g;
  for (const tile of image.querySelectorAll(".cell,.pcell")) {
    const gradient = getComputedStyle(tile).backgroundImage;
    tile.style.backgroundImage = gradient.replace(srgb, (_, red, green, blue, alpha) => {
      const channels = [red, green, blue].map(channel => Math.round(Number(channel) * 255));
      return `rgba(${channels.join(",")},${alpha})`;
    });
  }
}

export async function exportComparison(format, playerIds, drawChart) {
  const image = document.createElement("div");
  image.className = `compare-image ${format}`;
  image.setAttribute("aria-hidden", "true");
  image.inert = true;

  const copy = selector => document.querySelector(selector).cloneNode(true);
  const brand = copy(".mast .brand");
  const panel = copy(".compare-panel");
  const tradeoffs = copy("#sumCard");
  const fixtures = copy("#fxCard");
  const rotation = copy("#rotSec");
  image.append(brand);

  if (format === "landscape") {
    const columns = document.createElement("div");
    columns.className = "image-columns";
    const stats = document.createElement("div");
    stats.append(panel.querySelector("#histCard"), rotation);
    const fixturesAndTradeoffs = document.createElement("div");
    fixturesAndTradeoffs.append(fixtures, tradeoffs);
    columns.append(panel.querySelector("#xpCard"), stats, fixturesAndTradeoffs);
    image.append(panel, columns);
  } else {
    image.append(panel, fixtures, tradeoffs, rotation);
  }
  image.append(copy("#foot"));

  for (const node of image.querySelectorAll(".acts,.search,#swapPlayers")) node.remove();
  for (const node of image.querySelectorAll("[data-replacing]")) node.removeAttribute("data-replacing");
  for (const photo of image.querySelectorAll("img")) {
    photo.loading = "eager";
    if (new URL(photo.src).origin !== location.origin) photo.crossOrigin = "anonymous";
  }

  document.body.append(image);
  try {
    // Snapshot the chart before the user can change the comparison.
    const chart = image.querySelector("#xpChart");
    drawChart(chart);
    inlineChartStyles(chart);
    normalizeTileGradients(image);

    await import("./vendor/html2canvas-1.4.1.min.js");
    await document.fonts.ready;

    // Some photo hosts don't allow canvas access. Keep the card's crest in that case.
    await Promise.all([...image.querySelectorAll("img")].map(async photo => {
      try {
        await photo.decode();
      } catch {
        photo.remove();
      }
    }));
    // Give a full-season fixture list room without cropping or turning it into a portrait.
    if (format === "landscape" && image.offsetHeight >= image.offsetWidth) {
      image.style.width = `${image.offsetHeight + 64}px`;
    }
    const width = image.offsetWidth;
    const height = image.offsetHeight;
    const scale = Math.min(2, 4096 / Math.max(width, height));
    const canvas = await globalThis.html2canvas(image, {
      backgroundColor: getComputedStyle(image).backgroundColor,
      width: Math.ceil(width),
      height: Math.ceil(height),
      scale,
      useCORS: true,
      logging: false,
    });
    await downloadPng(canvas, `fdb-compare-${playerIds.join("-")}-${format}.png`);
  } finally {
    image.remove();
  }
}
