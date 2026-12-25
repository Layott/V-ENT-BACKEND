// Every window cut in a ready overlay's background goes where its box goes.
//
// A page with a cut (an SVG mask or an even-odd path) is read in a browser:
// each window has a box the editor offers, and with everything but the
// background switched off the see-through part is where the boxes are, as
// designed, moved and made smaller, and gone when the boxes are hidden. A new
// library page with a cut is picked up by itself.
//
// Each page is read twice: as it stands, and with a position chosen, which
// moves everything drawn (the background too) inside a wrapper.
//
//   node tools/check-overlay-video-window.mjs [key...]
//   node tools/check-overlay-video-window.mjs --self-test
//
// Exit 0 it holds, 1 it does not, 3 cannot run here.

import fs from 'node:fs';
import path from 'node:path';
import { BACKEND, RUNTIME, open, show } from './overlay-browser.mjs';

const LIBRARY = path.join(BACKEND, 'vent_tournament', 'overlay_library');
const FORMATS = path.join(LIBRARY, 'formats');
const feed = JSON.parse(fs.readFileSync(path.join(LIBRARY, 'sample_feed.json'), 'utf8'));
const CUT = /<mask[\s>]|evenodd|clip-rule|data-vent-cut/;
const BOXES = '.hole, #video-window, [id^="window-"]';

const read = (key) => fs.readFileSync(path.join(FORMATS, `${key}.html`), 'utf8');
const SITS = { position: 'top-left', offset_x: 6, offset_y: 4 };
const args = process.argv.slice(2);
const selfTest = args.includes('--self-test');
const keys = args.length && !selfTest ? args
  : fs.readdirSync(FORMATS).filter((f) => f.endsWith('.html')).map((f) => f.slice(0, -5))
    .filter((k) => CUT.test(read(k).replace(/data:[^;]+;base64,[A-Za-z0-9+/=]+/g, '')));

async function faultsOf(browser, key, how = {}) {
  const faults = [];
  const page = await browser.newPage();
  try {
    const data = { ...feed[key.startsWith('event_') ? 'event' : 'tournament'], version: '1' };
    const shown = await show(page, read(key), data, [], how);
    const ids = await shown.frame.evaluate((q) => {
      const style = document.createElement('style');
      style.textContent = '.s>*:not(svg){opacity:0!important}.s>svg *{animation:none!important}';
      document.head.appendChild(style);
      return Array.from(document.querySelectorAll(q)).map((el) => el.id);
    }, BOXES);
    const offered = (await shown.list()).filter((e) => ids.includes(e.id));
    if (!ids.length || offered.length !== ids.length || ids.includes('')) {
      return [`${ids.length} window box(es) found, ${offered.length} offered by name`];
    }
    const boxes = () => shown.frame.evaluate((q) => Array.from(document.querySelectorAll(q), (el) => {
      const r = el.getBoundingClientRect();
      return [r.left, r.top, r.right, r.bottom];
    }), BOXES);
    // Where the background is drawn: all of the frame unless it has been moved.
    const drawn = () => shown.frame.evaluate(() => {
      const r = document.querySelector('[data-vent-cut], mask, [clip-rule], [fill-rule]').closest('svg').getBoundingClientRect();
      return [r.left, r.top, r.right, r.bottom];
    });
    if (how.sits && (await drawn()).slice(0, 2).every((n) => Math.abs(n) < 1)) {
      return ['a position was chosen and the background did not move'];
    }
    // Points every 40px whose see-through or not disagrees with `holes`.
    const wrong = async (holes) => {
      const shot = await (await page.$('#f')).screenshot({ omitBackground: true, encoding: 'base64' });
      return page.evaluate(async (png, rects, [bl, bt, br, bb]) => {
        const img = new Image();
        img.src = `data:image/png;base64,${png}`;
        await img.decode();
        const c = document.createElement('canvas');
        c.width = img.width;
        c.height = img.height;
        const g = c.getContext('2d');
        g.drawImage(img, 0, 0);
        const px = g.getImageData(0, 0, c.width, c.height).data;
        const off = [];
        for (let y = 20; y < 1080; y += 40) {
          for (let x = 20; x < 1920; x += 40) {
            // Rounded corners and frame edges: the band round an edge is not judged.
            const inside = rects.some(([l, t, r, b]) => x > l + 48 && x < r - 48 && y > t + 48 && y < b - 48);
            const near = !inside && rects.some(([l, t, r, b]) => x > l - 8 && x < r + 8 && y > t - 8 && y < b + 8);
            if (near) continue;
            // Outside the background nothing is drawn.
            const beyond = x < bl - 8 || x > br + 8 || y < bt - 8 || y > bb + 8;
            const onEdge = !beyond && (x < bl + 8 || x > br - 8 || y < bt + 8 || y > bb - 8);
            if (onEdge && !inside) continue;
            if ((px[(y * c.width + x) * 4 + 3] < 30) !== (inside || beyond)) off.push(`${x},${y}`);
          }
        }
        return off;
      }, shot, holes, await drawn());
    };
    const is = async (when, holes) => {
      const off = await wrong(holes);
      if (off.length) faults.push(`${when}: ${off.length} point(s) wrong, first ${off[0]}`);
    };
    const all = (look) => Object.fromEntries(offered.map((e) => [e.selector, look]));
    await is('as designed', await boxes());
    await shown.looks(all({ dx: -40, dy: 60, scale: 0.6 }));
    await is('moved and smaller', await boxes());
    await shown.looks(all({ hidden: true }));
    await is('hidden', []);
    await shown.looks({});
    await is('put back', await boxes());
    // A preview that is collapsed while the box is written to, then opened.
    await shown.frame.evaluate(async (q) => {
      const wait = () => new Promise((r) => setTimeout(r, 200));
      document.body.style.display = 'none';
      for (const el of document.querySelectorAll(q)) el.style.outlineOffset = '0px';
      await wait();
      document.body.style.display = '';
      await wait();
    }, BOXES);
    await is('after being laid out with no size', await boxes());
  } finally {
    await page.close();
  }
  return faults;
}

const browser = await open('overlay video window');

// The check against a runtime with the fault put back: it must say so.
async function prove() {
  const spoils = [
    ['a cut that stays where it was drawn', 'whenReady(followCuts);', '', {}, 'moved and smaller'],
    ['a cut measured from the window, on a moved page', 'now.left - s.left', 'now.left', { sits: SITS }, 'moved and smaller'],
  ];
  let caught = 0;
  for (const [what, from, to, how, where] of spoils) {
    const runtime = RUNTIME.replace(from, to);
    const faults = runtime === RUNTIME ? [] : await faultsOf(browser, 'results_rail', { ...how, runtime });
    const ok = faults.some((f) => f.startsWith(where));
    if (ok) caught += 1;
    console.log(`self-test: ${what} ${ok ? 'is caught' : `is NOT caught ${JSON.stringify(faults)}`}`);
  }
  return caught === spoils.length;
}

let bad = 0;
try {
  if (selfTest) {
    const ok = await prove();
    await browser.close();
    process.exit(ok ? 0 : 1);
  }
  // Four pages at a time: each read is mostly waiting for the page to settle.
  const found = Object.fromEntries(keys.map((key) => [key, []]));
  const jobs = keys.flatMap((key) => [[key, {}, ''], [key, { sits: SITS }, 'with a position: ']]);
  await Promise.all([1, 2, 3, 4].map(async () => {
    for (let job = jobs.shift(); job; job = jobs.shift()) {
      const [key, how, said] = job;
      found[key].push(...(await faultsOf(browser, key, how)).map((f) => said + f));
    }
  }));
  for (const key of keys.filter((k) => found[k].length)) {
    bad += 1;
    console.log(`${key}: ${found[key].join('; ')}`);
  }
} finally {
  await browser.close();
}
console.log(`overlay video window: ${keys.length} pages with a cut, ${bad} where it does not follow its box`);
process.exit(bad || !keys.length ? 1 : 0);
