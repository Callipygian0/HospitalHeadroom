// Refreshes the frozen data the browser smoke test runs on, from the live site.
// Run by hand when the data format changes:  node site/tests/smoke/refresh-fixtures.mjs
// Area files are trimmed to the states the test opens, to keep the fixtures small.
import { mkdirSync, writeFileSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const OUT = join(HERE, "fixtures", "data");
const LIVE = "https://hospitalheadroom.org/data/";
const STATES = ["US", "CT", "NY", "PA", "IA", "MA", "TX"];
const AREA_STATES = ["CT", "NY", "PA", "IA"];

const get = async (f) => { const r = await fetch(LIVE + f); if (!r.ok) throw new Error(`${f}: ${r.status}`); return r.json(); };
const put = (f, j) => { const p = join(OUT, f); mkdirSync(dirname(p), { recursive: true }); writeFileSync(p, JSON.stringify(j)); };

for (const f of ["outlook.json", "outlook_previous.json", "outlook_experimental.json"]) put(f, await get(f));
for (const g of STATES) put(`states/${g}.json`, await get(`states/${g}.json`));
put("signals/US.json", await get("signals/US.json"));
const idx = JSON.parse(readFileSync(join(HERE, "..", "..", "hsa", "index.json"), "utf8"));
const keep = new Set(AREA_STATES.flatMap((s) => idx.states[s] || []));
const trim = (areas) => Object.fromEntries(Object.entries(areas || {}).filter(([k]) => keep.has(k)));
const hsa = await get("hsa_trends.json");
hsa.areas = trim(hsa.areas);
if (hsa.ed) hsa.ed = { ...hsa.ed, areas: trim(hsa.ed.areas) };
put("hsa_trends.json", hsa);
console.log("fixtures written to", OUT);
