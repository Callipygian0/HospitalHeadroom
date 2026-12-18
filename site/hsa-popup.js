// "Local trends by area": a popup map of one state's health service areas (HSAs),
// coloured by CDC's Rt trend category. Context only, not hospital beds.
// Map files: hsa/<ST>.json (built by `surge hsa-geo`). Trends: data/hsa_trends.json.
(() => {
  const CAT = {  // label -> [css var, arrow, severity for sorting]
    "Declining": ["--t-dec", "↓", 0], "Likely declining": ["--t-ldec", "↘", 1], "Not changing": ["--t-flat", "→", 2],
    "Likely growing": ["--t-lgrow", "↗", 3], "Growing": ["--t-grow", "↑", 4],
  };
  const NONE = ["", "–", -1];
  const VIRUSES = [["flu", "Flu"], ["covid", "COVID-19"], ["rsv", "RSV"]];
  const STALE_DAYS = 21;  // as the state panel: older than this, CDC has stopped estimating
  const NS = "http://www.w3.org/2000/svg";
  const HATCH = "repeating-linear-gradient(45deg, var(--nodata) 0 3px, var(--t-hatch) 3px 4.5px)";
  const cache = { geo: {}, trends: null };
  const ui = { geo: null, virus: "flu", wi: 0, ctx: null };
  const $ = (id) => document.getElementById(id);
  const cat = (c) => CAT[c] || NONE;
  const lower = (c) => (CAT[c] ? c.toLowerCase() : "no estimate");
  const fmt = (iso) => new Date(iso + "T00:00:00Z").toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

  async function load(geo) {
    if (!cache.geo[geo]) cache.geo[geo] = fetch(`hsa/${geo}.json`).then((r) => (r.ok ? r.json() : null)).catch(() => null);
    if (!cache.trends) cache.trends = fetch("data/hsa_trends.json").then((r) => (r.ok ? r.json() : null)).catch(() => null);
    return Promise.all([cache.geo[geo], cache.trends]);
  }

  const series = (t, h) => (t && t.areas[h] && t.areas[h][ui.virus]) || [];
  const members = (g, h) => Object.values(g.counties).filter((c) => c.hsa === h).map((c) => c.name).sort();

  function draw(g, t) {
    const wk = t ? t.weeks[ui.wi] : null;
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
    const desc = el("desc", {}, `Map of ${g.geo}'s health service areas coloured by CDC's infection trend; the same information is in the table below.`);
    desc.id = "hsa-map-desc";
    el("defs", {}).innerHTML = `<pattern id="hsa-hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
      <rect width="6" height="6" fill="var(--nodata)"/><line x1="0" y1="0" x2="0" y2="6" stroke="var(--t-hatch)" stroke-width="1.5"/></pattern>`;
    for (const c of Object.values(g.counties)) {
      const k = series(t, c.hsa)[ui.wi];
      const p = el("path", { d: c.d, class: "county", "data-hsa": c.hsa, fill: CAT[k] ? `var(${cat(k)[0]})` : "url(#hsa-hatch)" });
      p.addEventListener("mousemove", (ev) => tip(ev, g, t, c.hsa));
      p.addEventListener("mouseleave", () => { $("hsa-tip").hidden = true; hl(null); });
    }
    g.hsaBorders.forEach((d) => el("path", { d, class: "hsa" }));
    g.stateEdge.forEach((d) => el("path", { d, class: "edge" }));
    const codes = Object.keys(g.names);
    // Keep labels a readable size on screen: scale them up when the map is drawn small,
    // and fall back to arrows when full names would no longer fit.
    const k = Math.max(1, g.w / (svg.getBoundingClientRect().width || g.w));
    svg.style.setProperty("--k", k.toFixed(2));
    const few = codes.length <= 6 && k < 1.3;
    for (const h of codes) {
      const [x, y] = (few ? g.labelsWide : g.labels)[h];
      const k = series(t, h)[ui.wi];
      if (few) {
        el("text", { x, y: y - 3, "text-anchor": "middle" }, `${cat(k)[1]} ${g.names[h]}`);
        el("text", { x, y: y + 12, "text-anchor": "middle", class: "small" }, lower(k));
      } else el("text", { x, y: y + 5, "text-anchor": "middle", class: "arrow" }, cat(k)[1]);
    }

    $("hsa-week").textContent = wk ? `Week of ${fmt(wk)}` : "No estimates yet";
    $("hsa-prev").disabled = !t || ui.wi === 0;
    $("hsa-next").disabled = !t || ui.wi === t.weeks.length - 1;
    const order = codes.slice().sort((a, b) => cat(series(t, b)[ui.wi])[2] - cat(series(t, a)[ui.wi])[2] || g.names[a].localeCompare(g.names[b]));
    $("hsa-rows").innerHTML = order.map((h) => {
      const s = series(t, h);
      const strip = (t ? t.weeks : []).map((w, i) => `<i class="${i === ui.wi ? "cur" : ""}" title="${fmt(w)}: ${lower(s[i])}" style="background:${CAT[s[i]] ? `var(${cat(s[i])[0]})` : HATCH}"></i>`).join("");
      return `<tr data-hsa="${h}"><td>${esc(g.names[h])}</td><td>${esc(members(g, h).join(", "))}</td><td class="nowrap">${cat(s[ui.wi])[1]} ${CAT[s[ui.wi]] ? s[ui.wi] : "No estimate"}</td><td><span class="strip">${strip}</span></td></tr>`;
    }).join("");
    $("hsa-count").textContent = `${codes.length} area${codes.length === 1 ? "" : "s"}`;
    const known = codes.filter((h) => CAT[series(t, h)[ui.wi]]).length;
    $("hsa-coverage").textContent = `${known} of ${codes.length} areas have an estimate for this virus and week.`;
    const stale = wk && (Date.now() - Date.parse(t.weeks[t.weeks.length - 1])) / 864e5 > STALE_DAYS;
    $("hsa-stale").hidden = !stale;
    if (stale) $("hsa-stale").textContent = `CDC has not published area estimates since ${fmt(t.weeks[t.weeks.length - 1])}; these are not current.`;
  }

  function hl(h) {
    document.querySelectorAll("#hsa-map .county").forEach((p) => p.classList.toggle("hl", p.dataset.hsa === h));
    document.querySelectorAll("#hsa-rows tr").forEach((r) => r.classList.toggle("hl", r.dataset.hsa === h));
  }

  function tip(ev, g, t, h) {
    hl(h);
    const m = members(g, h);
    const k = series(t, h)[ui.wi];
    const el = $("hsa-tip");
    el.hidden = false;
    el.innerHTML = `<strong>${esc(g.names[h])}</strong><br>${esc(m.join(", "))} ${m.length > 1 ? "counties" : "county"}<br>`
      + (t ? `${VIRUSES.find((v) => v[0] === ui.virus)[1]}, week of ${fmt(t.weeks[ui.wi])}: ${cat(k)[1]} ${lower(k)}` : "No estimates yet");
    el.style.left = Math.max(8, Math.min(ev.clientX + 14, innerWidth - el.offsetWidth - 8)) + "px";
    el.style.top = (ev.clientY + 14) + "px";
  }

  async function open(geo, ctx) {
    ui.geo = geo; ui.ctx = ctx;
    const dlg = $("hsa-dialog");
    $("hsa-title").textContent = `${ctx.name}: local infection trends`;
    $("hsa-context").innerHTML = ctx.context || "";
    $("hsa-map").replaceChildren();
    $("hsa-rows").innerHTML = "";
    $("hsa-week").textContent = "Loading…";
    if (!dlg.open) dlg.showModal();
    const [g, t] = await load(geo);
    if (ui.geo !== geo) return;
    if (!g) { $("hsa-week").textContent = "Map not available for this state."; return; }
    ui.wi = t ? t.weeks.length - 1 : 0;
    draw(g, t);
  }

  function redraw() { load(ui.geo).then(([g, t]) => g && draw(g, t)); }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("[data-hsa-virus]").forEach((b) => b.addEventListener("click", () => {
      ui.virus = b.dataset.hsaVirus;
      document.querySelectorAll("[data-hsa-virus]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      redraw();
    }));
    $("hsa-prev").addEventListener("click", () => { ui.wi = Math.max(0, ui.wi - 1); redraw(); });
    $("hsa-next").addEventListener("click", () => { ui.wi += 1; load(ui.geo).then(([g, t]) => { ui.wi = Math.min(ui.wi, t.weeks.length - 1); draw(g, t); }); });
    $("hsa-rows").addEventListener("mouseover", (e) => { const r = e.target.closest("tr"); hl(r && r.dataset.hsa); });
    $("hsa-rows").addEventListener("mouseleave", () => hl(null));
    $("hsa-close").addEventListener("click", () => $("hsa-dialog").close());
    // click on the backdrop closes; clicks inside the dialog's box do not
    $("hsa-dialog").addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.close(); });
    $("hsa-dialog").addEventListener("close", () => { $("hsa-tip").hidden = true; });
  });

  window.openAreaTrends = open;
})();
