// A picture the organiser wired, drawn larger than its own pixels, is reported
// to the editor with its own size and how far it is stretched.
//
//   node tools/check-picture-stretch.mjs
//   node tools/check-picture-stretch.mjs --self-test
//
// Four places, each wired to a 100 by 100 picture drawn at 400 by 400: an
// <img>, one that arrives late, a box's background and a row of a list.
// Exit 0 all four reported, 1 one missed, 3 cannot run here.

import { RUNTIME, open, pause, show } from './overlay-browser.mjs';

// The self-test reads with a runtime that measures nothing: all four missed.
const selfTest = process.argv.includes('--self-test');
const runtime = selfTest ? RUNTIME.replace('function measureStretch(out, node, box) {', '$& return;') : RUNTIME;

const browser = await open('picture stretch');
let code = 1;
try {
  const page = await browser.newPage();
  await page.setContent('<p></p>');
  const png = await page.evaluate(() => {
    const c = document.createElement('canvas');
    c.width = 100; c.height = 100;
    c.getContext('2d').fillRect(0, 0, 100, 100);
    return c.toDataURL('image/png').split(',')[1];
  });
  await page.setRequestInterception(true);
  page.on('request', (req) => {
    if (!req.url().startsWith('http://pictures.test/')) { req.continue(); return; }
    // The last one comes long after the page was first listed.
    setTimeout(() => req.respond({ status: 200, contentType: 'image/png', body: Buffer.from(png, 'base64') }),
      req.url().includes('late') ? 2500 : 0);
  });
  const url = (name) => `http://pictures.test/${name}.png`;
  const feed = { version: '1', asset: { now: url('now'), late: url('late'), box: url('box') },
    teams: [1, 2, 3].map((n) => ({ name: `Team ${n}`, logo: url(`row${n}`) })) };
  const slot = 'style="display:block;width:400px;height:400px"';
  const html = `<!doctype html><html><head></head><body><img id="now" ${slot} alt=""><img id="late" ${slot} alt=""><div id="box" class="box" ${slot}></div>`
    + `<ul id="list"><li class="row"><img ${slot} alt=""><b>One</b></li><li class="row"><img ${slot} alt=""><b>Two</b></li><li class="row"><img ${slot} alt=""><b>Three</b></li></ul></body></html>`;
  const bindings = [
    { selector: 'img#now', kind: 'src', field: 'asset.now' },
    { selector: 'img#late', kind: 'src', field: 'asset.late' },
    { selector: 'div#box', kind: 'src', field: 'asset.box' },
    { selector: 'ul#list', kind: 'repeat', field: 'teams',
      row_fields: [{ selector: 'img:nth-of-type(1)', kind: 'src', field: 'logo' }] },
  ];
  const shown = await show(page, html, feed, bindings, { runtime });
  await pause(3000);
  const got = { elements: await shown.list() };
  const found = {};
  for (const e of got.elements) {
    for (const id of ['now', 'late', 'box']) if (e.id === id) found[id] = e.stretch;
    for (const f of e.row_fields || []) if (f.kind === 'src') found.row = f.stretch;
  }
  const missed = ['now', 'late', 'box', 'row'].filter((k) => found[k] !== 4);
  console.log(`picture stretch: ${JSON.stringify(found)}${missed.length ? ` missed: ${missed.join(', ')}` : ', all four reported'}`);
  code = missed.length ? 1 : 0;
  if (selfTest) {
    const caught = runtime !== RUNTIME && missed.length === 4;
    console.log(caught ? 'self-test: a runtime that measures no picture is caught' : 'self-test FAILED');
    code = caught ? 0 : 1;
  }
} finally {
  await browser.close();
}
process.exit(code);
