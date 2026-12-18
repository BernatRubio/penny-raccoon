// Price chart: per shop, each day's lowest price you could buy at (a gap: out of stock all day), the days no shop
// sold it shaded, the lowest price marked, a tooltip, and time range buttons. Data: data-chart (ProductHistory.chart in history.py).
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const euro = new Intl.NumberFormat("es-ES", { minimumFractionDigits: 0, maximumFractionDigits: 2 });
const day = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
const fullDay = new Intl.DateTimeFormat("en-GB", { weekday: "short", day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const FONT = '"Instrument Sans", system-ui, sans-serif';
const DAY = 86400;

function drawChart(el) {
  const data = JSON.parse(el.dataset.chart);
  // Draw the cheapest shop last, so where lines or dots overlap its colour is the one on top.
  // (The tooltip keeps data.series order, the same as the legend.)
  const drawn = data.series.map((s, i) => i).sort((a, b) => data.series[a].best - data.series[b].best);
  const xs = data.days, ys = data.series.map((s) => s.values);
  const all = ys.flat().filter((v) => v !== null);
  if (!all.length) return;
  const lo = Math.min(...all), hi = Math.max(...all), pad = (hi - lo || hi) * 0.15;
  const lowAt = xs[Math.min(...ys.map((v) => v.indexOf(lo)).filter((i) => i >= 0))];
  const colors = data.series.map((s) => css(`--s${s.color}`)); // the same colour as the shop's dot in the list
  const today = xs[xs.length - 1], start = xs[0];
  const axis = { stroke: css("--muted"), grid: { stroke: css("--line"), width: 1 }, ticks: { show: false }, font: `13px ${FONT}` };

  const tip = document.createElement("div");
  tip.className = "chart-tip";
  tip.hidden = true;

  const plot = new uPlot(
    {
      width: el.clientWidth,
      height: el.clientHeight, // the space app.css reserves for it, so the page doesn't move when it appears
      cursor: { y: false, points: { size: 9 }, drag: { x: false, y: false } },
      legend: { show: false },
      // Days only: half a day of margin on each side so the first and last day aren't cut in half.
      scales: { x: { time: true, auto: false, range: [start - DAY / 2, today + DAY / 2] }, y: { range: [Math.max(0, lo - pad), hi + pad] } },
      axes: [
        { ...axis, space: 60, incrs: [DAY, 2 * DAY, 7 * DAY, 14 * DAY, 30 * DAY, 91 * DAY, 182 * DAY, 365 * DAY],
          values: (u, vals) => vals.map((v) => day.format(new Date(v * 1000))) },
        { ...axis, size: 56, values: (u, vals) => vals.map((v) => euro.format(v)) },
      ],
      series: [{}, ...drawn.map((i) => ({
        label: data.series[i].label, stroke: colors[i], width: 2.5, spanGaps: false,
        paths: uPlot.paths.stepped({ align: 1 }),
        points: { size: 6, fill: colors[i] }, // shown while days are far enough apart to tell them apart
      }))],
      hooks: {
        drawClear: [(u) => { // whole days when no shop had it in stock
          const { ctx, bbox } = u;
          ctx.save();
          ctx.fillStyle = css("--gap");
          for (const d of data.gaps) {
            const x0 = u.valToPos(d - DAY / 2, "x", true), x1 = u.valToPos(d + DAY / 2, "x", true);
            ctx.fillRect(x0, bbox.top, Math.max(1, x1 - x0), bbox.height);
          }
          ctx.restore();
        }],
        draw: [(u) => { // the lowest daily price: a dot and its value (once there's been another price to compare)
          if (hi === lo) return;
          const x = u.valToPos(lowAt, "x", true), y = u.valToPos(lo, "y", true), r = devicePixelRatio;
          if (x < u.bbox.left || x > u.bbox.left + u.bbox.width) return; // outside the chosen range
          const { ctx } = u;
          ctx.save();
          ctx.fillStyle = css("--down");
          ctx.beginPath(); ctx.arc(x, y, 4.5 * r, 0, 2 * Math.PI); ctx.fill();
          ctx.font = `600 ${12 * r}px ${FONT}`;
          const label = `Lowest ${money(lo, data.series[0].currency)}`;
          const w = ctx.measureText(label).width;
          const right = x + 8 * r + w < u.bbox.left + u.bbox.width;
          ctx.textAlign = right ? "left" : "right";
          ctx.fillText(label, right ? x + 8 * r : x - 8 * r, y + 16 * r);
          ctx.restore();
        }],
        setCursor: [(u) => { // tooltip: the day and every shop's lowest price that day
          const i = u.cursor.idx;
          if (i == null) { tip.hidden = true; return; }
          const rows = data.series.map((s, k) => {
            const v = ys[k][i];
            return `<span><i style="background:${colors[k]}"></i>${s.label}</span><b>${v === null ? "—" : money(v, s.currency)}</b>`;
          });
          tip.innerHTML = `<strong>${fullDay.format(new Date(xs[i] * 1000))}${xs[i] === today ? " (today)" : ""}</strong>${rows.join("")}`;
          tip.hidden = false;
          const left = u.cursor.left + u.bbox.left / devicePixelRatio;
          tip.style.left = `${Math.min(left + 12, el.clientWidth - tip.offsetWidth - 4)}px`;
        }],
      },
    },
    [xs, ...drawn.map((i) => ys[i])],
    el,
  );
  el.appendChild(tip);
  new ResizeObserver(() => plot.setSize({ width: el.clientWidth, height: plot.height })).observe(el);
  document.fonts.ready.then(() => plot.redraw(false, true)); // canvas text drawn before the web font loaded

  // time range buttons (siblings in .history)
  el.closest(".history")?.querySelectorAll("[data-range]").forEach((btn) => btn.addEventListener("click", () => {
    const days = Number(btn.dataset.range);
    const min = days ? Math.max(start, today - (days - 1) * DAY) : start;
    plot.setScale("x", { min: min - DAY / 2, max: today + DAY / 2 });
    btn.parentElement.querySelectorAll("[data-range]").forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
  }));
}

// Same formats as the server's money filter: 1.234,50 € for euros, £/$ prefixed otherwise.
const LOCALES = { EUR: "es-ES", GBP: "en-GB", USD: "en-US" };
function money(amount, currency) {
  if (!LOCALES[currency]) return `${amount.toFixed(2)} ${currency}`.trim();
  return new Intl.NumberFormat(LOCALES[currency], { style: "currency", currency, useGrouping: "always" }).format(amount);
}

// "Tell me when it drops by [10] %": show the price that means, from the current price, as you type.
function showDropTarget(input) {
  const out = document.querySelector(`output[for="${input.id}"]`);
  if (!out) return;
  const pct = Number(input.value.trim());
  const ok = /^\d+$/.test(input.value.trim()) && pct >= 1 && pct <= 99; // same rule as saving: whole 1–99
  out.textContent = ok ? `(to ${money(Number(out.dataset.price) * (1 - pct / 100), out.dataset.currency)})` : "";
}
document.addEventListener("input", (e) => e.target.id === "drop" && showDropTarget(e.target));

htmx.onLoad((root) => {
  for (const el of root.querySelectorAll("[data-chart]:not([data-drawn])")) {
    el.dataset.drawn = "1";
    drawChart(el);
  }
  for (const el of root.querySelectorAll("#drop")) showDropTarget(el); // an alert that's already set
});

// A rejected form comes back with the bad field marked. htmx scrolls swapped pages to the top, which on a
// phone hides the error below the fold: bring the field (and its message, just above it) into view.
function showInvalid() {
  const bad = document.querySelector('[aria-invalid="true"]');
  if (!bad) return;
  bad.scrollIntoView({ block: "center" });
  bad.focus({ preventScroll: true });
}
document.addEventListener("htmx:afterSettle", () => setTimeout(showInvalid));
document.addEventListener("DOMContentLoaded", showInvalid);

// Settings: a side panel (<dialog>) over the current page. Its content comes from /settings.
// Links that open it carry hx-boost="false": otherwise htmx navigates to /settings before this handler runs.
let settingsChanged = false;
function openSettings() {
  const dialog = document.getElementById("settings");
  if (!dialog || dialog.open) return;
  settingsChanged = false;
  dialog.showModal();
  htmx.ajax("GET", "/settings", { source: "#settings-body", target: "#settings-body", swap: "innerHTML" });
}
document.addEventListener("click", (e) => {
  if (e.target.closest("[data-open-settings]")) {
    e.preventDefault();
    openSettings();
  } else if (e.target.closest("[data-close-settings]") || e.target.id === "settings") {
    document.getElementById("settings").close(); // the × button, or a click on the dimmed page behind
  }
});
// Adding or removing an address can change the page behind (the "alerts have nowhere to go" notice).
document.addEventListener("htmx:afterRequest", (e) => {
  if (e.detail.requestConfig?.verb === "post" && e.target.closest?.("#settings-body")) settingsChanged = true;
});
document.addEventListener("close", (e) => {
  if (e.target.id !== "settings" || !settingsChanged) return; // unchanged: the browser puts focus back on the gear
  htmx.ajax("GET", location.pathname + location.search, { target: "body" })
    .then(() => document.querySelector(".settings-btn")?.focus()); // the refresh replaced the gear, so do it here
}, true);
document.addEventListener("DOMContentLoaded", () => {
  const url = new URL(location.href);
  if (url.searchParams.get("settings") !== "open") return;
  url.searchParams.delete("settings"); // so a reload doesn't reopen it
  history.replaceState(null, "", url);
  openSettings();
});

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");

// "Find a product" (lists of more than 10): hide the rows whose name and shops don't match what's typed.
document.addEventListener("input", (e) => {
  if (e.target.id !== "find") return;
  const q = e.target.value.trim().toLowerCase();
  for (const row of document.querySelectorAll(".products tbody tr"))
    row.hidden = !!q && !row.querySelector(".c-name").textContent.toLowerCase().includes(q);
});
