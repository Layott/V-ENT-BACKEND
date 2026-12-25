// Every word on every ready overlay can be given a size in the studio.
//
// Each library page is served the way an overlay is served (runtime first, the
// sample feed behind it), inside a frame as the editor shows it. The pieces the
// runtime offers are all given size 140, and any visible word that never took
// it is a word the organiser cannot size: a caption at 140 then sits over names
// stuck at 34.
//
//   node tools/check-overlay-library-sizes.mjs [key...]
//   node tools/check-overlay-library-sizes.mjs --self-test
//
// Needs Chrome and the frontend's puppeteer-core (VENT_FRONTEND, or the folder
// beside this one). Exit 0 clean, 1 words missed, 3 cannot run here.

import fs from 'node:fs';
import path from 'node:path';
import { BACKEND, open, show } from './overlay-browser.mjs';

const LIBRARY = path.join(BACKEND, 'vent_tournament', 'overlay_library');
const FORMATS = path.join(LIBRARY, 'formats');
const FEED = JSON.parse(fs.readFileSync(path.join(LIBRARY, 'sample_feed.json'), 'utf8'));
// The server takes this many sized pieces in one go.
const AT_ONCE = 190;

// The words on one page that no offered piece could size: [] when all can.
async function missed(browser, key, html) {
  const page = await browser.newPage();
  try {
    const data = { ...FEED[key.startsWith('event_') ? 'event' : 'tournament'], version: '1' };
    const shown = await show(page, html, data);
    const offered = (await shown.list()).flatMap((e) => [
      ...(e.kind === 'text' ? [e.selector] : []),
      ...(e.row_fields || []).filter((f) => f.piece && f.kind === 'text').map((f) => f.piece),
    ]);
    for (let i = 0; i === 0 || i < offered.length; i += AT_ONCE) {
      await shown.looks(Object.fromEntries(offered.slice(i, i + AT_ONCE).map((s) => [s, { size: 140 }])));
      await shown.frame.evaluate(() => {
        for (const el of document.body.querySelectorAll('*')) {
          if (parseFloat(getComputedStyle(el).fontSize) === 140) el.tookSize = true;
        }
      });
    }
    return await shown.frame.evaluate(() => Array.from(document.body.querySelectorAll('*'))
      .filter((el) => !['SCRIPT', 'STYLE'].includes(el.tagName) && !el.closest('[data-vent-own]') && !el.tookSize
        && Array.from(el.childNodes).some((n) => n.nodeType === 3 && n.textContent.trim())
        && getComputedStyle(el).visibility !== 'hidden' && el.getClientRects().length)
      .map((el) => `${el.tagName.toLowerCase()}.${(el.getAttribute('class') || '').trim().replace(/\s+/g, '.')} "${el.textContent.trim().slice(0, 40)}"`));
  } finally {
    await page.close();
  }
}

async function run(pages) {
  const browser = await open('overlay library sizes');
  const found = {};
  const waiting = [...pages];
  try {
    await Promise.all(Array.from({ length: 5 }, async () => {
      for (let next = waiting.shift(); next; next = waiting.shift()) {
        try {
          const words = await missed(browser, ...next);
          if (words.length) found[next[0]] = words;
        } catch (e) {
          found[next[0]] = [`not read: ${String(e.message || e).slice(0, 200)}`];
        }
      }
    }));
  } finally {
    await browser.close();
  }
  return found;
}

const read = (key) => fs.readFileSync(path.join(FORMATS, `${key}.html`), 'utf8');
const args = process.argv.slice(2);

if (args.includes('--self-test')) {
  // Three chips alike make the runtime read them as a list, and the words of
  // the second are then offered nowhere: the fault this check found.
  const good = read('score_top');
  const bad = good.replace(/class="chip c-[a-z]+"/g, 'class="chip"');
  const found = await run([['score_top', bad]]);
  const ok = bad !== good && (found.score_top || []).some((w) => w.includes('Match'));
  console.log(ok ? 'self-test: a word no piece can size is caught' : `self-test FAILED: ${JSON.stringify(found)}`);
  process.exit(ok ? 0 : 1);
}

const keys = args.length ? args
  : fs.readdirSync(FORMATS).filter((f) => f.endsWith('.html')).map((f) => f.slice(0, -5));
const found = await run(keys.map((k) => [k, read(k)]));
for (const [key, words] of Object.entries(found)) {
  console.log(`${key}: ${words.length} word(s) take no size`);
  for (const w of words.slice(0, 8)) console.log(`    ${w}`);
}
console.log(`overlay library sizes: ${keys.length} pages, ${Object.keys(found).length} with words that take no size`);
process.exit(Object.keys(found).length ? 1 : 0);
