// The part of `itm verify` that drives the browser (the repo's Playwright).
// src/issue_to_merge/commands/verify.py runs it: it is not called by hand.
//
//   node verify.mjs <config.json>
//
// config.json: { playwright, url, widths: [[name, width, height, mobile]],
//                themes: ["light"|"dark"], waitFor (selector or null),
//                steps: [...], accessibility (bool), timeout (s), folder }
//
// For each width and theme: a new context, the page, the steps in order, and
// an image per width and theme (and one per step that asks for it). It
// leaves summary.json in the folder: per run, the images, the console errors
// and warnings, the page errors, the failed requests, the step that could
// not be done and, with accessibility, the violations of WCAG 2.1 AA.
import { createRequire } from 'module';
import { readFileSync, writeFileSync } from 'fs';
import { join } from 'path';

const cfg = JSON.parse(readFileSync(process.argv[2], 'utf8'));
const require = createRequire(join(cfg.playwright, 'package.json'));
const { chromium } = require('playwright');
const timeout = cfg.timeout * 1000;

let AxeBuilder = null;
if (cfg.accessibility) {
  try {
    ({ default: AxeBuilder } = require('@axe-core/playwright'));
  } catch (e) {
    writeFileSync(join(cfg.folder, 'summary.json'), JSON.stringify({ error: 'accessibility needs @axe-core/playwright installed in the repo, next to playwright' }));
    process.exit(2);
  }
}

async function quiet(page) {
  try { await page.waitForLoadState('networkidle', { timeout }); } catch (e) {}
}

async function step(page, s) {
  if (s.click) await page.locator(s.click).first().click({ timeout });
  else if (s.type) await page.locator(s.type).first().fill(s.text, { timeout });
  else if (s.key) {
    if (s.on) await page.locator(s.on).first().press(s.key, { timeout });
    else await page.keyboard.press(s.key);
  } else if (s.wait) await page.locator(s.wait).first().waitFor({ state: 'visible', timeout });
  await quiet(page);
}

async function check(page, run, name) {
  if (!AxeBuilder) return;
  const result = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze();
  for (const v of result.violations) {
    run.violations.push({ image: name, rule: v.id, impact: v.impact, targets: v.nodes.slice(0, 5).map((n) => String(n.target)) });
  }
}

const browser = await chromium.launch();
const runs = [];
try {
  for (const [label, width, height, mobile] of cfg.widths) {
    for (const theme of cfg.themes) {
      const run = { width: label, theme, images: [], console: [], pageErrors: [], failedRequests: [], violations: [], failedStep: null, error: null };
      runs.push(run);
      const ctx = await browser.newContext({ viewport: { width, height }, isMobile: mobile, hasTouch: mobile, colorScheme: theme });
      const page = await ctx.newPage();
      page.on('console', (m) => { if (m.type() === 'error' || m.type() === 'warning') run.console.push({ type: m.type(), text: m.text().slice(0, 500) }); });
      page.on('pageerror', (e) => run.pageErrors.push(String(e.message || e).slice(0, 500)));
      page.on('requestfailed', (r) => run.failedRequests.push({ url: r.url().split('?')[0], why: (r.failure() || {}).errorText || 'failed' }));
      page.on('response', (r) => { if (r.status() >= 400) run.failedRequests.push({ url: r.url().split('?')[0], why: 'HTTP ' + r.status() }); });
      const base = `${label}-${theme}`;
      try {
        await page.goto(cfg.url, { waitUntil: 'load', timeout });
        await quiet(page);
        if (cfg.waitFor) await page.locator(cfg.waitFor).first().waitFor({ state: 'visible', timeout });
        for (let i = 0; i < cfg.steps.length; i++) {
          const s = cfg.steps[i];
          try {
            await step(page, s);
          } catch (e) {
            run.failedStep = { index: i + 1, step: s, why: String(e.message || e).split('\n')[0].slice(0, 300) };
            break;
          }
          if (s.capture) {
            const name = `${base}-${s.capture}.png`;
            await page.screenshot({ path: join(cfg.folder, name), fullPage: true });
            run.images.push(name);
            await check(page, run, name);
          }
        }
        if (!run.failedStep) {
          const name = `${base}.png`;
          await page.screenshot({ path: join(cfg.folder, name), fullPage: true });
          run.images.push(name);
          await check(page, run, name);
        }
      } catch (e) {
        run.error = String(e.message || e).split('\n')[0].slice(0, 300);
      }
      await ctx.close();
    }
  }
} finally {
  await browser.close();
}
writeFileSync(join(cfg.folder, 'summary.json'), JSON.stringify({ url: cfg.url, runs }, null, 1));
