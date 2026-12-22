// Browser smoke test: opens the real pages in Chromium on frozen data and checks
// the things that have broken before in ways only a browser shows.
// Run:  node --test site/tests/smoke/smoke.browser.js   (needs the `playwright` package and Chromium)
// Data: site/tests/smoke/fixtures/data (refresh with refresh-fixtures.mjs). Not deployed.
"use strict";
const { test, before, after } = require("node:test");
const assert = require("node:assert/strict");
const http = require("node:http");
const fs = require("node:fs");
const path = require("node:path");
const { chromium, devices } = require("playwright");

const SITE = path.resolve(__dirname, "..", "..");
const DATA = path.join(__dirname, "fixtures", "data");
const TYPES = { ".html": "text/html", ".js": "text/javascript", ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png", ".css": "text/css" };

// The page's clock is pinned to when the fixtures were taken, so date-relative notes
// (e.g. "data is stale") behave the same whenever the test runs.
const FIXTURE_TIME = new Date(JSON.parse(fs.readFileSync(path.join(DATA, "outlook.json"), "utf8")).generated_at);

let server, base, browser;

before(async () => {
  server = http.createServer((req, res) => {
    const url = decodeURIComponent(new URL(req.url, "http://x").pathname);
    const file = url.startsWith("/data/") ? path.join(DATA, url.slice(6)) : path.join(SITE, url === "/" ? "index.html" : url);
    if (!file.startsWith(SITE) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) { res.writeHead(404); return res.end(); }
    res.writeHead(200, { "content-type": TYPES[path.extname(file)] || "application/octet-stream" });
    fs.createReadStream(file).pipe(res);
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  base = `http://127.0.0.1:${server.address().port}/`;
  browser = await chromium.launch();
});
after(async () => { await browser?.close(); server?.close(); });

// A page that records script errors, console errors and failed requests; the test fails on any.
async function open(t, url = "", opts = {}) {
  const ctx = await browser.newContext(opts);
  const page = await ctx.newPage();
  const problems = [];
  page.on("pageerror", (e) => problems.push(`page error: ${e.message}`));
  page.on("console", (m) => { if (m.type() === "error") problems.push(`console: ${m.text()}`); });
  page.on("response", (r) => { if (r.status() >= 400) problems.push(`HTTP ${r.status()} ${r.url().replace(base, "/")}`); });
  t.after(async () => { await ctx.close(); assert.deepEqual(problems, [], "no errors in the page"); });
  await page.clock.setFixedTime(FIXTURE_TIME);
  await page.goto(base + url);
  return page;
}
// The address can update a moment after an action (e.g. on the dialog's close event): wait for it.
const hashIs = (p, h) => p.waitForFunction((x) => location.hash === x, h, { timeout: 5000 })
  .catch(async () => assert.equal(await p.evaluate(() => location.hash), h));
const dialogOpen = (p) => p.evaluate(() => document.getElementById("hsa-dialog").open);
const panel = (p, name) => p.waitForFunction((n) => document.getElementById("p-name").textContent === n, name);
const ready = (p) => p.waitForFunction(() => document.querySelectorAll(".tile .pv").length > 40 && document.querySelector(".tile .pv").textContent !== "");

test("main page: map, panel, what changed, no calibration badge", async (t) => {
  const p = await open(t);
  await ready(p);
  assert.equal(await p.locator(".tile").count(), 51);
  assert.equal(await p.textContent("#p-name"), "United States");
  await p.waitForSelector("#changes:not([hidden])");
  assert.match(await p.innerText("#changes"), /Since the last update/);
  assert.ok(!(await p.content()).includes("Not yet calibrated"));
  assert.equal(await p.getAttribute('link[rel="icon"][type="image/svg+xml"]', "href"), "favicon.svg");
  assert.equal(await p.getAttribute('link[rel="alternate"][type="application/atom+xml"]', "href"), "data/feeds/all.xml");
  assert.equal(await p.getAttribute('#changes a[href="data/feeds/all.xml"]', "type"), "application/atom+xml");
  assert.equal(await p.getAttribute("#p-stats a.feed-link", "href"), "data/feeds/US.xml");
});

test("threshold and window drive the title and the what-changed box", async (t) => {
  const p = await open(t);
  await ready(p);
  await p.$eval("#thr", (e) => { e.value = "80"; e.dispatchEvent(new Event("input", { bubbles: true })); });
  await p.click('[data-win="3"]');
  assert.match(await p.textContent("#map-title"), /80% within 3 weeks/);
  assert.match(await p.innerText("#changes"), /80% within 3 weeks/);
});

test("experimental view hides the comparison and warns", async (t) => {
  const p = await open(t);
  await ready(p);
  await p.check("#exp");
  await p.waitForSelector("#exp-warn:not([hidden])");
  assert.equal(await p.$eval("#changes", (e) => e.hidden), true);
  await p.uncheck("#exp");
  assert.equal(await p.$eval("#changes", (e) => e.hidden), false);
});

test("click a state, click again for its area map; address follows", async (t) => {
  const p = await open(t);
  await ready(p);
  await p.click('.tile[data-geo="CT"]');
  await hashIs(p, "#CT");
  await panel(p, "Connecticut");
  assert.equal(await p.getAttribute("#p-stats a.feed-link", "href"), "data/feeds/CT.xml");
  await p.hover('.tile[data-geo="CT"]');
  assert.match(await p.textContent("#tip"), /Click again for local areas/);
  await p.click('.tile[data-geo="CT"]');
  await p.waitForSelector("#hsa-map .county");
  assert.equal(await dialogOpen(p), true);
  await hashIs(p, "#CT/areas/flu");
  await p.click('[data-hsa-virus="covid"]');
  await hashIs(p, "#CT/areas/covid");
  const week = await p.textContent("#hsa-week");
  await p.click("#hsa-prev");
  assert.notEqual(await p.textContent("#hsa-week"), week, "the week arrows step back");
  await p.keyboard.press("Escape");
  assert.equal(await dialogOpen(p), false);
  await hashIs(p, "#CT");
});

test("area map hover card is visible inside the dialog and fits its text", async (t) => {
  const p = await open(t, "#CT/areas/flu");
  await p.waitForSelector("#hsa-map .county");
  const box = await p.locator("#hsa-map .county").first().boundingBox();
  await p.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await p.waitForSelector("#hsa-tip:not([hidden])");
  assert.ok(await p.isVisible("#hsa-tip"), "card is in the top layer with the dialog");
  const overflow = await p.$eval("#hsa-tip", (e) => Math.max(0, ...[...e.querySelectorAll("*")].map((c) => c.getBoundingClientRect().right - e.getBoundingClientRect().right)));
  assert.ok(overflow <= 1, `card text overflows by ${overflow}px`);
});

test("deep links: open, switch state by address, tidy case, ignore unknown", async (t) => {
  const p = await open(t, "#NY/areas/rsv");
  await p.waitForSelector("#hsa-map .county");
  await panel(p, "New York");
  assert.match(await p.textContent("#hsa-title"), /New York/);
  assert.equal(await p.evaluate(() => document.querySelector('[data-hsa-virus][aria-pressed="true"]').dataset.hsaVirus), "rsv");
  await p.evaluate(() => { location.hash = "#tx"; });
  await p.waitForFunction(() => location.hash === "#TX");
  assert.equal(await dialogOpen(p), false, "changing the address closes the old area map");
  await panel(p, "Texas");
  await p.evaluate(() => { location.hash = "#ZZ"; });
  await p.waitForTimeout(200);
  assert.equal(await p.textContent("#p-name"), "Texas", "unknown codes are ignored");
});

test("state with no area data shows the statewide fallback", async (t) => {
  const p = await open(t, "#PA/areas/flu");
  await p.waitForSelector("#hsa-fallback:not([hidden])");
  assert.match(await p.innerText("#hsa-fallback"), /statewide/i);
});

test("state chart: last year line and its switch, remembered", async (t) => {
  const p = await open(t, "#MA");
  await p.waitForSelector("#chart polyline");
  assert.equal(await p.locator("#chart .last-year").count() > 0, true);
  await p.uncheck("#show-ly");
  assert.equal(await p.locator("#chart .last-year").count(), 0);
  await p.reload();
  await p.waitForSelector("#chart polyline");
  assert.equal(await p.isChecked("#show-ly"), false);
  assert.equal(await p.locator("#chart .last-year").count(), 0);
});

test("phone: tap twice opens the area map, page doesn't scroll sideways", async (t) => {
  const p = await open(t, "", { ...devices["iPhone 13"] });
  await ready(p);
  await p.tap('.tile[data-geo="CT"]');
  await p.tap('.tile[data-geo="CT"]');
  await p.waitForSelector("#hsa-map .county");
  await hashIs(p, "#CT/areas/flu");
  const wide = await p.evaluate(() => [document.documentElement.scrollWidth, innerWidth]);
  assert.ok(wide[0] <= wide[1] + 1, `page is ${wide[0]}px wide on a ${wide[1]}px screen`);
});

test("phone: every page fits the screen, tabs on one row at 390px", async (t) => {
  // Compare with the device's own width: a phone browser zooms out to fit wide content, so
  // innerWidth alone grows with the overflow and hides it.
  for (const w of [360, 390]) for (const pg of ["", "methods.html", "data.html", "trigger.html"]) {
    const p = await open(t, pg, { viewport: { width: w, height: 740 }, isMobile: true, hasTouch: true });
    await p.waitForSelector("header nav a");
    const r = await p.evaluate(() => {
      const as = [...document.querySelectorAll("header nav a")].filter((a) => a.offsetParent);
      return { page: document.documentElement.scrollWidth, right: Math.max(...as.map((a) => a.getBoundingClientRect().right)),
               rows: new Set(as.map((a) => Math.round(a.getBoundingClientRect().top))).size };
    });
    assert.ok(r.page <= w, `${pg || "index"} at ${w}px: page is ${r.page}px wide`);
    assert.ok(r.right <= w, `${pg || "index"} at ${w}px: tabs reach ${r.right}px`);
    // One row on a typical phone; narrower ones may wrap (fonts differ: CI's are wider than phones').
    if (w >= 390) assert.equal(r.rows, 1, `${pg || "index"} at ${w}px: tabs on ${r.rows} rows`);
  }
});

test("dark mode uses the navy theme", async (t) => {
  const p = await open(t, "", { colorScheme: "dark" });
  await ready(p);
  assert.equal(await p.evaluate(() => getComputedStyle(document.body).backgroundColor), "rgb(15, 23, 38)");
});

test("methods page loads with its anchors", async (t) => {
  const p = await open(t, "methods.html");
  for (const id of ["how-well", "track-record", "areas", "triggers"]) assert.ok(await p.$(`#${id}`), `#${id} exists`);
});

test("open data page: nav, sections, links to files that exist", async (t) => {
  const p = await open(t, "data.html");
  assert.equal(await p.$eval('nav a[aria-current="page"]', (a) => a.textContent), "Data");
  for (const id of ["csv", "json", "feeds", "archive", "sources", "cite", "licence"]) assert.ok(await p.$(`#${id}`), `#${id} exists`);
  const hrefs = await p.$$eval('a[href^="data/"]', (as) => as.map((a) => a.getAttribute("href")));
  assert.ok(hrefs.length >= 12, "links to the files");
  // Only some files are kept as fixtures; those the page names must be spelled right.
  for (const f of ["outlook.json", "outlook_experimental.json", "outlook_previous.json", "hsa_trends.json", "states/NY.json", "signals/US.json"])
    assert.ok(hrefs.includes(`data/${f}`) && fs.existsSync(path.join(DATA, f)), `links data/${f}`);
});

test("trigger designer replays a plan", async (t) => {
  const p = await open(t, "trigger.html");
  await p.waitForFunction(() => /\d+ of \d+/.test(document.body.innerText));
  assert.match(await p.innerText("body"), /surges caught/);
});
