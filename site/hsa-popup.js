// "Local infection activity by area": a popup map of one state's health service areas (HSAs).
// Colour: CDC's emergency department activity level (NSSP), or CDC's Rt trend category.
// Arrows: always the Rt trend. Context only, not hospital beds.
// Map files: hsa/<ST>.json (built by `surge hsa-geo`). Data: data/hsa_trends.json
//   {weeks, areas: {code: {virus: [trend label|null]}}, ed: {weeks, areas: {code: {virus: {level, pct}}}}}
(() => {
  const CAT = {  // trend label -> [css var, arrow, rank]
    "Declining": ["--t-dec", "↓", 0], "Likely declining": ["--t-ldec", "↘", 1], "Not changing": ["--t-flat", "→", 2],
    "Likely growing": ["--t-lgrow", "↗", 3], "Growing": ["--t-grow", "↑", 4],
  };
  const LEVELS = ["Very low", "Low", "Moderate", "High", "Very high"];  // CDC: Very Low .. Very High
  const VIRUSES = [["flu", "Flu"], ["covid", "COVID-19"], ["rsv", "RSV"]];
  const STALE_DAYS = 21;
  const DAY = 864e5;
  const NS = "http://www.w3.org/2000/svg";
  const HATCH = "repeating-linear-gradient(45deg, var(--nodata) 0 3px, var(--t-hatch) 3px 4.5px)";
  const cache = { geo: {}, data: null };
  const ui = { geo: null, virus: "flu", mode: "level", eff: "level", wi: 0, ctx: null };
  const $ = (id) => document.getElementById(id);
  const arrow = (c) => (CAT[c] ? CAT[c][1] : "–");
  const trendText = (c) => (CAT[c] ? c.toLowerCase() : "no trend estimate");
  const fmt = (iso, year = true) => new Date(iso + "T00:00:00Z").toLocaleDateString("en-US", { month: "short", day: "numeric", ...(year ? { year: "numeric" } : {}), timeZone: "UTC" });
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
  const pctText = (p) => (p == null ? "" : `${p < 10 ? p.toFixed(1) : Math.round(p)}% of ED visits`);
  const virusName = () => VIRUSES.find((v) => v[0] === ui.virus)[1];

  function load(geo) {
    if (!cache.geo[geo]) cache.geo[geo] = fetch(`hsa/${geo}.json`).then((r) => (r.ok ? r.json() : null)).catch(() => null);
    if (!cache.data) cache.data = fetch("data/hsa_trends.json").then((r) => (r.ok ? r.json() : null)).catch(() => null);
    return Promise.all([cache.geo[geo], cache.data]);
  }

  // One timeline: ED weeks (Sunday–Saturday, labelled by week end) when there are any, else Rt dates.
  // A week's trend is the Rt estimate dated within it.
  function timeline(d) {
    if (d && d.ed && d.ed.weeks.length) return { weeks: d.ed.weeks, ed: true };
    return { weeks: d && d.weeks ? d.weeks : [], ed: false };
  }
  function rtIndex(d, tl, i) {
    if (!d || !d.weeks || !tl.weeks.length) return -1;
    if (!tl.ed) return i;
    const end = Date.parse(tl.weeks[i]);
    for (let j = d.weeks.length - 1; j >= 0; j--) {
      const t = Date.parse(d.weeks[j]);
      if (t <= end && t > end - 7 * DAY) return j;
    }
    return -1;
  }
  const trendAt = (d, h, j) => (j < 0 ? null : ((d.areas[h] || {})[ui.virus] || [])[j] || null);
  const edAt = (d, h, i) => {
    const e = d && d.ed && d.ed.areas[h] && d.ed.areas[h][ui.virus];
    return { level: e && e.level ? e.level[i] : null, pct: e && e.pct ? e.pct[i] : null };
  };
  const levelFill = (l) => (l == null ? null : `var(--lv${l})`);
  const trendFill = (c) => (CAT[c] ? `var(${CAT[c][0]})` : null);
  const members = (g, h) => Object.values(g.counties).filter((c) => c.hsa === h).map((c) => c.name).sort();

  function cell(d, tl, h, i) {
    const j = rtIndex(d, tl, i);
    const e = tl.ed ? edAt(d, h, i) : { level: null, pct: null };
    const trend = trendAt(d, h, j);
    return { ...e, trend, fill: ui.eff === "level" ? levelFill(e.level) : trendFill(trend) };
  }

  // What CDC publishes for this state's areas, over all weeks and viruses shown.
  function coverage(g, d) {
    const codes = Object.keys(g.names);
    const anyTrend = codes.some((h) => Object.values((d && d.areas[h]) || {}).some((v) => v.some(Boolean)));
    const anyLevel = codes.some((h) => Object.values((d && d.ed && d.ed.areas[h]) || {}).some((v) => (v.level || []).some((x) => x != null)));
    return { anyTrend, anyLevel };
  }

  // Statewide fallback: CDC's state ED level (NSSP) and the state Rt trend from the outlook.
  function statewide(d, tl) {
    const st = d && d.ed && d.ed.states && d.ed.states[ui.geo];
    const parts = VIRUSES.map(([v, name]) => {
      const e = st && st[v];
      const lvl = e && e.level ? e.level[ui.wi] : null;
      const pct = e && e.pct ? e.pct[ui.wi] : null;
      const tr = ui.ctx.rt && ui.ctx.rt[v] && ui.ctx.rt[v].trend;
      const bits = [lvl != null ? LEVELS[lvl].toLowerCase() : null, pct != null ? `${pct.toFixed(1)}% of ED visits` : null].filter(Boolean);
      const trend = tr ? `${CAT[tr] ? CAT[tr][1] : ""} ${tr.toLowerCase()}` : "";
      return bits.length || trend ? `<strong>${name}</strong>: ${bits.join(", ") || "no level"}${trend ? `; latest trend ${trend}` : ""}` : null;
    }).filter(Boolean);
    if (!parts.length) return "";
    return `Statewide${tl.weeks[ui.wi] ? `, week ending ${fmt(tl.weeks[ui.wi], false)}` : ""}: ${parts.join(" · ")}.`;
  }

  function draw(g, d) {
    const tl = timeline(d);
    const cov = coverage(g, d);
    const levelOk = tl.ed && cov.anyLevel;
    const mode = levelOk ? ui.mode : "trend";
    document.querySelectorAll("[data-hsa-mode]").forEach((b) => {
      b.setAttribute("aria-pressed", String(b.dataset.hsaMode === mode));
      if (b.dataset.hsaMode === "level") b.disabled = !levelOk;
    });
    ui.eff = mode;
    const fb = $("hsa-fallback");
    const name = ui.ctx.name;
    fb.hidden = cov.anyLevel && cov.anyTrend;
    fb.innerHTML = !cov.anyLevel && !cov.anyTrend
      ? `<strong>CDC does not publish area-level data for ${esc(name)}</strong>, only figures for the whole state. ${statewide(d, tl)}`
      : !cov.anyLevel
        ? `CDC publishes no area-level emergency department levels for ${esc(name)}, so the map is coloured by trend. ${statewide(d, tl)}`
        : `CDC publishes no area-level trend estimates for ${esc(name)}, so there are no arrows. ${statewide(d, tl)}`;
    const svg = $("hsa-map");
    svg.replaceChildren();
    svg.setAttribute("viewBox", `0 0 ${g.w} ${g.h}`);
    const el = (tag, a, text) => {
      const e = document.createElementNS(NS, tag);
      for (const k in a) e.setAttribute(k, a[k]);
      if (text != null) e.textContent = text;
      svg.appendChild(e);
      return e;
    };
    el("desc", { id: "hsa-map-desc" }, `Map of ${g.geo}'s health service areas coloured by ${ui.eff === "level" ? "CDC's emergency department activity level" : "CDC's infection trend"}, with trend arrows; the same information is in the table below.`);
    el("defs", {}).innerHTML = `<pattern id="hsa-hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
      <rect width="6" height="6" fill="var(--nodata)"/><line x1="0" y1="0" x2="0" y2="6" stroke="var(--t-hatch)" stroke-width="1.5"/></pattern>`;
    const cells = {};
    for (const h of Object.keys(g.names)) cells[h] = cell(d, tl, h, ui.wi);
    for (const c of Object.values(g.counties)) {
      const p = el("path", { d: c.d, class: "county", "data-hsa": c.hsa, fill: cells[c.hsa].fill || "url(#hsa-hatch)" });
      // Mouse: follow the pointer. Touch: a tap opens the card and it stays until the next tap
      // (phones send a synthetic "mouse left" right after a tap, so only real mouse leaves hide it).
      p.addEventListener("pointermove", (ev) => { if (ev.pointerType === "mouse") tip(ev, g, d, tl, c.hsa); });
      p.addEventListener("pointerleave", (ev) => { if (ev.pointerType === "mouse") { $("hsa-tip").hidden = true; hl(null); } });
      p.addEventListener("click", (ev) => { ev.stopPropagation(); tip(ev, g, d, tl, c.hsa); });
    }
    g.hsaBorders.forEach((x) => el("path", { d: x, class: "hsa" }));
    g.stateEdge.forEach((x) => el("path", { d: x, class: "edge" }));

    // Labels stay a readable size on screen; full names only when few areas and room.
    const codes = Object.keys(g.names);
    const k = Math.max(1, g.w / (svg.getBoundingClientRect().width || g.w));
    svg.style.setProperty("--k", k.toFixed(2));
    const few = codes.length <= 6 && k < 1.3;
    for (const h of codes) {
      const [x, y] = (few ? g.labelsWide : g.labels)[h];
      const c = cells[h];
      if (few) {
        el("text", { x, y: y - 3, "text-anchor": "middle" }, g.names[h]);
        const trend = CAT[c.trend] ? `${arrow(c.trend)} ${c.trend.toLowerCase()}` : "no trend estimate";
        const sub = ui.eff === "level" ? `${c.level != null ? LEVELS[c.level].toLowerCase() : "no level"} · ${trend}` : trend;
        el("text", { x, y: y + 12, "text-anchor": "middle", class: "small" }, sub);
      } else el("text", { x, y: y + 5, "text-anchor": "middle", class: "arrow" }, arrow(c.trend));
    }

    const wk = tl.weeks[ui.wi];
    const j = rtIndex(d, tl, ui.wi);
    $("hsa-week").textContent = wk ? `${tl.ed ? "Week ending" : "Week of"} ${fmt(wk)}` : "No data yet";
    $("hsa-prev").disabled = !wk || ui.wi === 0;
    $("hsa-next").disabled = !wk || ui.wi === tl.weeks.length - 1;
    $("hsa-rt-note").textContent = !wk || !cov.anyTrend ? "" : j >= 0
      ? `Arrows: CDC's infection trend estimate for ${fmt(d.weeks[j], false)}.` : "No CDC trend estimate for this week, so no arrows.";
    legend();

    const rank = (c) => ui.eff === "level"
      ? [c.level ?? -1, CAT[c.trend] ? CAT[c.trend][2] : -1]
      : [CAT[c.trend] ? CAT[c.trend][2] : -1, c.level ?? -1];
    const order = codes.slice().sort((a, b) => {
      const ra = rank(cells[a]); const rb = rank(cells[b]);
      return rb[0] - ra[0] || rb[1] - ra[1] || g.names[a].localeCompare(g.names[b]);
    });
    $("hsa-rows").innerHTML = order.map((h) => {
      const c = cells[h];
      const strip = tl.weeks.map((w, i) => {
        const x = cell(d, tl, h, i);
        const label = ui.eff === "level" ? (x.level != null ? LEVELS[x.level] : "no level") : trendText(x.trend);
        return `<i class="${i === ui.wi ? "cur" : ""}" title="${fmt(w)}: ${label}" style="background:${x.fill || HATCH}"></i>`;
      }).join("");
      return `<tr data-hsa="${h}"><td>${esc(g.names[h])}</td><td>${esc(members(g, h).join(", "))}</td>`
        + `<td class="nowrap">${c.level != null ? LEVELS[c.level] : "–"}</td><td class="n">${c.pct != null ? c.pct.toFixed(1) + "%" : "–"}</td>`
        + `<td class="nowrap">${arrow(c.trend)} ${CAT[c.trend] ? c.trend : "No estimate"}</td><td><span class="strip">${strip}</span></td></tr>`;
    }).join("");
    $("hsa-count").textContent = `${codes.length} area${codes.length === 1 ? "" : "s"}`;
    $("hsa-sortnote").textContent = ui.eff === "level" ? "highest level first" : "growing first";
    $("hsa-th-strip").textContent = `Recent weeks, ${ui.eff === "level" ? "level" : "trend"} (outlined: week shown)`;
    const known = codes.filter((h) => cells[h].fill).length;
    $("hsa-coverage").textContent = `${known} of ${codes.length} areas have ${ui.eff === "level" ? "a CDC level" : "a CDC trend estimate"} for ${virusName()} this week.`;
    const last = tl.weeks[tl.weeks.length - 1];
    const stale = last && (Date.now() - Date.parse(last)) / DAY > STALE_DAYS;
    $("hsa-stale").hidden = !stale;
    if (stale) $("hsa-stale").textContent = `CDC has not published area data since ${fmt(last)}; this is not current.`;
  }

  function legend() {
    const sw = (bg) => `<span class="sw" style="background:${bg}"></span>`;
    $("hsa-legend").innerHTML = ui.eff === "level"
      ? `<span class="legend-title">ED activity (CDC level):</span>` + LEVELS.map((n, i) => `<span>${sw(`var(--lv${i})`)}${n}</span>`).join("")
        + `<span>${sw(HATCH)}No level</span><span class="legend-arrows">Arrows: trend ↓ ↘ → ↗ ↑</span>`
      : `<span class="legend-title">Infection trend:</span>` + Object.entries(CAT).map(([n, [v, a]]) => `<span>${sw(`var(${v})`)}${a} ${n}</span>`).join("")
        + `<span>${sw(HATCH)}No estimate</span>`;
  }

  function hl(h) {
    document.querySelectorAll("#hsa-map .county").forEach((p) => p.classList.toggle("hl", p.dataset.hsa === h));
    document.querySelectorAll("#hsa-rows tr").forEach((r) => r.classList.toggle("hl", r.dataset.hsa === h));
  }

  // Hover (or tap) card: the area, its counties and the raw figures for all three viruses that week.
  function tip(ev, g, d, tl, h) {
    hl(h);
    const m = members(g, h);
    const j = rtIndex(d, tl, ui.wi);
    const keep = ui.virus;
    const rows = VIRUSES.map(([v, name]) => {
      ui.virus = v;
      const c = cell(d, tl, h, ui.wi);
      ui.virus = keep;
      return `<tr${v === keep ? ' class="cur"' : ""}><th scope="row">${name}</th>`
        + (tl.ed ? `<td>${c.level != null ? LEVELS[c.level] : "–"}</td><td class="n">${c.pct != null ? c.pct.toFixed(2) + "%" : "–"}</td>` : "")
        + `<td>${CAT[c.trend] ? `${arrow(c.trend)} ${c.trend}` : "–"}</td></tr>`;
    }).join("");
    const el = $("hsa-tip");
    el.innerHTML = `<strong>${esc(g.names[h])}</strong><div class="sub">${esc(m.join(", "))} ${m.length > 1 ? "counties" : "county"}</div>`
      + `<div class="sub">${tl.weeks[ui.wi] ? `${tl.ed ? "Week ending" : "Week of"} ${fmt(tl.weeks[ui.wi])}` : ""}${j >= 0 && tl.ed ? `; trend estimate ${fmt(d.weeks[j], false)}` : ""}</div>`
      + `<table><thead><tr><th></th>${tl.ed ? '<th>ED level</th><th class="n">% of ED visits</th>' : ""}<th>Trend</th></tr></thead><tbody>${rows}</tbody></table>`;
    el.hidden = false;
    const x = ev.clientX + 14, y = ev.clientY + 14;
    el.style.left = Math.max(8, Math.min(x, innerWidth - el.offsetWidth - 8)) + "px";
    el.style.top = (y + el.offsetHeight > innerHeight - 8 ? Math.max(8, ev.clientY - el.offsetHeight - 10) : y) + "px";
  }

  // tells the page which area map is open, so it can keep the address (#NY/areas/flu) in step
  function announce(isOpen) {
    dispatchEvent(new CustomEvent("hsa-area-change", { detail: { open: isOpen, geo: ui.geo, virus: ui.virus } }));
  }
  function setVirus(v) {
    ui.virus = v;
    document.querySelectorAll("[data-hsa-virus]").forEach((x) => x.setAttribute("aria-pressed", String(x.dataset.hsaVirus === v)));
  }

  async function open(geo, ctx) {
    ui.geo = geo; ui.ctx = ctx;
    if (ctx.virus) setVirus(ctx.virus);
    announce(true);
    const dlg = $("hsa-dialog");
    $("hsa-title").textContent = `${ctx.name}: local infection activity`;
    $("hsa-context").innerHTML = ctx.context || "";
    $("hsa-map").replaceChildren();
    $("hsa-rows").innerHTML = "";
    $("hsa-week").textContent = "Loading…";
    if (!dlg.open) dlg.showModal();
    const [g, d] = await load(geo);
    if (ui.geo !== geo) return;
    if (!g) { $("hsa-week").textContent = "Map not available for this state."; return; }
    ui.wi = Math.max(0, timeline(d).weeks.length - 1);
    draw(g, d || { weeks: [], areas: {} });
  }

  function redraw() { load(ui.geo).then(([g, d]) => g && draw(g, d || { weeks: [], areas: {} })); }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("[data-hsa-virus]").forEach((b) => b.addEventListener("click", () => {
      setVirus(b.dataset.hsaVirus);
      announce(true);
      redraw();
    }));
    document.querySelectorAll("[data-hsa-mode]").forEach((b) => b.addEventListener("click", () => { ui.mode = b.dataset.hsaMode; redraw(); }));
    $("hsa-prev").addEventListener("click", () => { ui.wi = Math.max(0, ui.wi - 1); redraw(); });
    $("hsa-next").addEventListener("click", () => { ui.wi += 1; load(ui.geo).then(([g, d]) => { ui.wi = Math.min(ui.wi, timeline(d).weeks.length - 1); draw(g, d); }); });
    $("hsa-rows").addEventListener("mouseover", (e) => { const r = e.target.closest("tr"); hl(r && r.dataset.hsa); });
    $("hsa-rows").addEventListener("mouseleave", () => hl(null));
    $("hsa-close").addEventListener("click", () => $("hsa-dialog").close());
    $("hsa-dialog").addEventListener("click", (e) => {
      if (e.target === e.currentTarget) e.currentTarget.close();
      else if (!e.target.closest("#hsa-map .county")) { $("hsa-tip").hidden = true; hl(null); }
    });
    $("hsa-dialog").addEventListener("close", () => { $("hsa-tip").hidden = true; announce(false); });
  });

  window.openAreaTrends = open;
})();
