// The part of `itm measure` that drives the browser (an existing Playwright).
// src/issue_to_merge/commands/measure.py runs it: it is not called by hand.
//
//   node measure.mjs <config.json>
//
// config.json: { playwright, url, widths: [[width, height, mobile]], rounds,
//                appears (selector or null), timeout (s), folder, proxy (port) }
//
// For each width and round: a new context (no cache) and two visits, the
// first and the second (with what the first one stored). It leaves raw.json in
// the folder and a screenshot per width and visit of the last round. Every
// request goes through the proxy on 127.0.0.1, which only connects to public
// addresses.
import { createRequire } from 'module';
import { readFileSync, writeFileSync } from 'fs';
import { join } from 'path';

const cfg = JSON.parse(readFileSync(process.argv[2], 'utf8'));
const require = createRequire(join(cfg.playwright, 'package.json'));
const { chromium } = require('playwright');

const withoutQuery = (u) => { try { const x = new URL(u); return x.origin + x.pathname; } catch (e) { return String(u).slice(0, 200); } };

// What runs in the page before it does: the first and the largest contentful
// paint and, with a selector, the first time that element is in view.
function observe(selector) {
  const m = (window.__itmMeasure = { fcp: null, lcp: null, appears: null, invalid: false });
  try {
    new PerformanceObserver((l) => { for (const e of l.getEntries()) if (e.name === 'first-contentful-paint') m.fcp = Math.round(e.startTime); })
      .observe({ type: 'paint', buffered: true });
    new PerformanceObserver((l) => { const es = l.getEntries(); if (es.length) m.lcp = Math.round(es[es.length - 1].startTime); })
      .observe({ type: 'largest-contentful-paint', buffered: true });
  } catch (e) {}
  if (!selector) return;
  try { document.querySelector(selector); } catch (e) { m.invalid = true; return; }
  const look = () => {
    const el = document.querySelector(selector);
    if (el) {
      const cs = getComputedStyle(el), r = el.getBoundingClientRect();
      if (cs.visibility !== 'hidden' && cs.display !== 'none' && Number(cs.opacity) > 0.99 && r.width > 0 && r.height > 0
          && r.top < innerHeight && r.bottom > 0) { m.appears = Math.round(performance.now()); return; }
    }
    requestAnimationFrame(look);
  };
  look();
}

async function visit(ctx, width, name, screenshot) {
  const page = await ctx.newPage();
  const requests = new Map();
  let base = null, inFlight = 0, lastChange = Date.now();
  const time = (ts) => (base === null ? 0 : Math.round((ts - base) * 1000));
  // Each CDP session: the page's and the one of each cross-site iframe, which
  // runs in another process (its requests do not reach the page's session).
  // CDP times come from the same clock in every process.
  const listen = (cdp) => {
    cdp.on('Network.requestWillBeSent', (e) => {
      if (base === null) base = e.timestamp;
      const previous = requests.get(e.requestId);
      if (previous && e.redirectResponse) { previous.url = withoutQuery(e.request.url); previous.redirects = (previous.redirects || 0) + 1; return; }
      if (!previous) { inFlight++; lastChange = Date.now(); }
      const r = previous || { url: withoutQuery(e.request.url), type: e.type || '', cache: false };
      r.start = time(e.timestamp);
      requests.set(e.requestId, r);
    });
    cdp.on('Network.requestServedFromCache', (e) => { const r = requests.get(e.requestId); if (r) r.cache = true; });
    cdp.on('Network.responseReceived', (e) => {
      const r = requests.get(e.requestId); if (!r) return;
      r.status = e.response.status;
      if (e.response.fromDiskCache || e.response.fromPrefetchCache || e.response.fromServiceWorker || e.response.fromMemoryCache) r.cache = true;
    });
    function finish(e, failed) {
      const r = requests.get(e.requestId); if (!r || r.end !== undefined) return;
      r.end = time(e.timestamp); r.bytes = e.encodedDataLength || 0;
      if (failed) r.failed = failed;
      inFlight--; lastChange = Date.now();
    }
    cdp.on('Network.loadingFinished', (e) => finish(e, null));
    cdp.on('Network.loadingFailed', (e) => finish(e, e.errorText || 'failed'));
  };
  const attach = async (target) => {
    try { const cdp = await ctx.newCDPSession(target); listen(cdp); await cdp.send('Network.enable'); return true; }
    catch (e) { return false; }  // a same-process iframe: the page's session sees it
  };
  await attach(page);
  page.on('frameattached', (f) => { attach(f); });

  const result = { width, visit: name };
  const t0 = Date.now();
  try {
    await page.goto(cfg.url, { waitUntil: 'load', timeout: cfg.timeout * 1000 });
    result.load = Date.now() - t0;
  } catch (e) {
    result.error = String(e.message || e).split('\n')[0].slice(0, 300);
  }
  // The network quiet for 1.5 s (and, with a selector, the element in view), with a limit.
  const limit = t0 + cfg.timeout * 1000;
  while (Date.now() < limit) {
    const m = await page.evaluate(() => window.__itmMeasure).catch(() => null);
    const ready = !cfg.appears || (m && (m.appears !== null || m.invalid));
    if (ready && inFlight <= 0 && Date.now() - lastChange > 1500) break;
    await page.waitForTimeout(250);
  }
  const m = (await page.evaluate(() => window.__itmMeasure).catch(() => null)) || {};
  Object.assign(result, { fcp: m.fcp ?? null, lcp: m.lcp ?? null, appears: m.appears ?? null });
  if (m.invalid && !result.error) result.error = `the selector ${cfg.appears} is not valid`;
  result.requests = [...requests.values()].map((r) => ({ ...r, end: r.end ?? null, bytes: r.bytes ?? 0 }));
  if (screenshot) await page.screenshot({ path: join(cfg.folder, `${width}-${name}.png`) }).catch(() => {});
  await page.close();
  return result;
}

const browser = await chromium.launch({
  proxy: { server: `http://127.0.0.1:${cfg.proxy}`, bypass: '<-loopback>' },
  args: ['--proxy-bypass-list=<-loopback>', '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
         '--webrtc-ip-handling-policy=disable_non_proxied_udp', '--disable-quic'],
});
const output = { url: withoutQuery(cfg.url), visits: [] };
try {
  for (const [width, height, mobile] of cfg.widths) {
    for (let k = 0; k < cfg.rounds; k++) {
      const ctx = await browser.newContext({
        viewport: { width, height }, isMobile: mobile, hasTouch: mobile, deviceScaleFactor: mobile ? 3 : 1,
      });
      await ctx.addInitScript(observe, cfg.appears || null);
      const last = k === cfg.rounds - 1;
      for (const name of ['first', 'second']) {
        const v = await visit(ctx, width, name, last);
        v.round = k + 1;
        output.visits.push(v);
        process.stdout.write(`${width} ${name} round ${k + 1}\n`);
      }
      await ctx.close();
    }
  }
} finally {
  await browser.close();
  writeFileSync(join(cfg.folder, 'raw.json'), JSON.stringify(output));
}
