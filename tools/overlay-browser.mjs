// An overlay page opened the way the studio's wiring screen opens it: the
// runtime first, a feed behind it, inside a frame that talks to it. Shared by
// the overlay checks that need a real browser. Needs Chrome and the frontend's
// puppeteer-core (VENT_FRONTEND, or the folder beside this one); `open` exits 3
// where either is missing.

import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const BACKEND = path.join(path.dirname(fileURLToPath(import.meta.url)), '..');
export const pause = (ms) => new Promise((r) => setTimeout(r, ms));
const inScript = (s) => s.replace(/<\/script/gi, '<\\/script');
export const RUNTIME = fs.readFileSync(path.join(BACKEND, 'static', 'overlay-runtime.js'), 'utf8');

function puppeteer() {
  const beside = path.basename(path.resolve(BACKEND)).replace('BACKEND', 'FRONTEND');
  for (const dir of [process.env.VENT_FRONTEND, path.join(BACKEND, '..', beside), path.join(BACKEND, '..', 'V-ENT-FRONTEND')]) {
    if (!dir) continue;
    try { return createRequire(path.resolve(dir, 'package.json'))('puppeteer-core'); } catch { /* the next one */ }
  }
  return null;
}

export async function open(what) {
  const chrome = [process.env.CHROME_PATH, 'C:/Program Files/Google/Chrome/Application/chrome.exe',
    '/usr/bin/google-chrome', '/usr/bin/chromium'].find((p) => p && fs.existsSync(p));
  const lib = puppeteer();
  if (!lib || !chrome) {
    console.log(`${what}: cannot run here (no Chrome or no puppeteer-core)`);
    process.exit(3);
  }
  return lib.launch({ executablePath: chrome, headless: 'new',
    args: ['--disable-background-timer-throttling', '--disable-renderer-backgrounding', '--disable-backgrounding-occluded-windows'] });
}

function served(html, data, { sits, runtime = RUNTIME } = {}) {
  const stub = '<script>window.fetch=function(){return Promise.resolve({ok:true,status:200,json:function(){'
    + `return Promise.resolve({status:'success',data:${inScript(JSON.stringify(data))}})}})};</script>`;
  const tag = `${stub}<script id="vent-overlay-runtime" data-feed="/x" data-every="4000"${sits ? ` data-sits='${JSON.stringify(sits)}'` : ''}>${inScript(runtime)}</script>`;
  const head = /<head[^>]*>/i.exec(html);
  const at = head ? head.index + head[0].length : 0;
  return html.slice(0, at) + tag + html.slice(at);
}

/** Show `html` in `page`, wired as `bindings` say, and wait for the first list
 *  of its pieces. Returns `{frame, list, looks}`: the overlay's frame, the
 *  latest list, and the way to give pieces their looks. `how.sits` is the
 *  position chosen for the overlay, `how.runtime` a spoiled runtime for a
 *  check's self-test. */
export async function show(page, html, data, bindings = [], how = {}) {
  await page.setViewport({ width: 1920, height: 1080 });
  await page.setContent('<iframe id="f" style="width:1920px;height:1080px;border:0"></iframe>');
  await page.evaluate((doc, wiring) => {
    const f = document.getElementById('f');
    const send = (x) => f.contentWindow.postMessage(x, '*');
    window.addEventListener('message', (ev) => {
      if (ev.source !== f.contentWindow) return;
      const d = ev.data || {};
      if (d.type === 'vent-bindings-ready') {
        send({ type: 'vent-looks', looks: {}, edit: true });
        send({ type: 'vent-bindings', bindings: wiring });
        send({ type: 'vent-pick', on: true });
      }
      if (d.type === 'vent-elements') window.got = d;
    });
    f.srcdoc = doc;
  }, served(html, data, how), bindings);
  // The list comes again as the page fills and takes turns: the first one,
  // then a moment for the rows.
  await page.waitForFunction(() => window.got, { timeout: 90000, polling: 200 });
  await pause(3000);
  return {
    frame: page.frames()[1],
    list: () => page.evaluate(() => window.got.elements),
    looks: async (pieces) => {
      await page.evaluate((looks) => document.getElementById('f').contentWindow
        .postMessage({ type: 'vent-looks', looks, edit: true }, '*'), { pieces });
      await pause(1500);
    },
  };
}
