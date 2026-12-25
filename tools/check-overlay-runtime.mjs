// Does the overlay runtime actually fill what it says it fills.
//
// The runtime is the one piece of this system with no test, and it is also the
// piece that fails silently: a name it cannot resolve becomes '' and the
// overlay goes on air looking finished with an empty box in it. That fault has
// now happened twice, so per the catcher rule it gets a checker.
//
// There is no DOM library on this machine and the pnpm store here has a history
// of breaking, so this ships its own DOM: only the handful of calls the runtime
// makes, and element trees built in JavaScript rather than parsed from HTML.
// That is enough to exercise read(), fill() and repeat() against real feed
// shapes, which is where the faults are.
//
//   node tools/check-overlay-runtime.mjs
//   node tools/check-overlay-runtime.mjs --self-test
//
// The self-test breaks the runtime on purpose and fails if the checker still
// passes. A checker that cannot fail reports "clean" when it is broken, which
// is how check-signed-out reached 0 three times with the bug still there.

import { spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const RUNTIME = path.join(HERE, '..', 'static', 'overlay-runtime.js');

/* ------------------------------------------------------------------ the DOM */

/* What is watching the page. One page at a time. */
let watchers = [];
function mutated(record) {
  watchers.forEach((w) => {
    let node = record.target;
    while (node && !w.roots.includes(node)) node = node.parentElement;
    if (!node) return;
    w.records.push(record);
    if (w.queued) return;
    w.queued = true;
    queueMicrotask(() => {
      w.queued = false;
      const records = w.records.splice(0);
      if (records.length) w.callback(records);
    });
  });
}
class Observer {
  constructor(callback) { this.callback = callback; this.records = []; }
  observe(root) {
    if (!this.roots) { this.roots = []; watchers.push(this); }
    this.roots.push(root);
  }
  takeRecords() { return this.records.splice(0); }
}

// Selectors: compounds of tag, #id, .class and :nth-*(n), joined by ` > `,
// optionally from `:scope`. What a wiring path can be, and no more.
function compoundMatches(node, part) {
  const bits = part.match(/^[a-z0-9-]+|#[^#.:[]+|\.[^#.:[]+|:nth-(?:of-type|child)\(\d+\)|\[[a-z-]+(?:="[^"]*")?\]/gi);
  if (!bits || bits.join('') !== part) throw new Error('not a selector: ' + part);
  return bits.every((bit) => {
    if (bit[0] === '#') return node.attrs.id === bit.slice(1);
    if (bit[0] === '.') return node.classes().includes(bit.slice(1));
    if (bit[0] === '[') {
      const [, name, value] = /^\[([a-z-]+)(?:="([^"]*)")?\]$/.exec(bit);
      return value === undefined ? node.attrs[name] !== undefined : node.attrs[name] === value;
    }
    if (bit[0] === ':') {
      const n = Number(/\d+/.exec(bit)[0]);
      const all = node.parentElement ? node.parentElement.children : [node];
      const list = bit.includes('of-type') ? all.filter((c) => c.tagName === node.tagName) : all;
      return list[n - 1] === node;
    }
    return node.tagName === bit.toUpperCase();
  });
}
function chainMatches(node, parts, scope) {
  if (!node) return false;
  const part = parts[parts.length - 1];
  if (part === ':scope') return node === scope;
  if (!compoundMatches(node, part)) return false;
  return parts.length === 1 || chainMatches(node.parentElement, parts.slice(0, -1), scope);
}

/* A CSSStyleDeclaration, as far as the runtime uses one: camel case and dashed
   access, `cssText`, priorities, and a `style` attribute that stays in step. */
function declarationsOf(text) {
  const out = [];
  let depth = 0;
  let quote = '';
  let from = 0;
  const add = (to) => {
    const piece = text.slice(from, to).trim();
    const at = piece.indexOf(':');
    if (at > 0) {
      let value = piece.slice(at + 1).trim();
      const important = /\s*!important$/i.test(value);
      if (important) value = value.replace(/\s*!important$/i, '');
      out.push([piece.slice(0, at).trim(), value, important ? 'important' : '']);
    }
    from = to + 1;
  };
  for (let i = 0; i < text.length; i += 1) {
    const c = text[i];
    if (quote) { if (c === quote) quote = ''; } else if (c === '"' || c === "'") quote = c;
    else if (c === '(') depth += 1;
    else if (c === ')') depth -= 1;
    else if (c === ';' && !depth) add(i);
  }
  add(text.length);
  return out;
}
/* As a browser: a shorthand holding var() cannot be read longhand by
   longhand. Writing or removing one longhand leaves the rest empty, and the
   shorthand text is gone. */
const SHORTHANDS = { background: ['background-color', 'background-image', 'background-repeat'],
  font: ['font-family', 'font-size', 'font-weight', 'line-height'] };
const dashed = (key) => (key.startsWith('--') ? key : key.replace(/[A-Z]/g, (c) => '-' + c.toLowerCase()));
function declaration(text, changed) {
  const map = new Map();
  const serial = () => [...map].map(([k, [v, p]]) => `${k}: ${v}${p ? ' !important' : ''};`).join(' ');
  const load = (value) => {
    map.clear();
    declarationsOf(String(value)).forEach(([k, v, p]) => { if (v !== '' || k.startsWith('--')) map.set(k, [v, p]); });
  };
  const split = (name) => {
    Object.keys(SHORTHANDS).forEach((short) => {
      if (!SHORTHANDS[short].includes(name) || !map.has(short) || !map.get(short)[0].includes('var(')) return;
      const all = [...map];
      map.clear();
      all.forEach(([k, v]) => {
        if (k === short) SHORTHANDS[short].forEach((long) => map.set(long, ['', v[1]]));
        else map.set(k, v);
      });
    });
  };
  load(text || '');
  const own = {};
  const api = {
    setProperty(name, value, priority) {
      if (value === '' || value === null) { api.removeProperty(name); return; }
      split(name);
      const old = map.get(name);
      const next = [String(value), priority || ''];
      if (old && old[0] === next[0] && old[1] === next[1]) return;
      map.set(name, next);
      changed(serial());
    },
    removeProperty(name) { split(name); if (map.delete(name)) changed(serial()); },
    getPropertyValue(name) { return map.has(name) ? map.get(name)[0] : ''; },
    getPropertyPriority(name) { return map.has(name) ? map.get(name)[1] : ''; },
    reload(value) { load(value); },
  };
  return new Proxy(api, {
    get: (target, key) => {
      if (key === 'cssText') return serial();
      if (typeof key !== 'string' || key.startsWith('__')) return own[key];
      return key in target ? target[key] : target.getPropertyValue(dashed(key));
    },
    set: (target, key, value) => {
      if (key === 'cssText') {
        if (serial() !== String(value)) { load(value); changed(serial()); }
      } else if (typeof key !== 'string' || key.startsWith('__')) own[key] = value;
      else target.setProperty(dashed(key), value);
      return true;
    },
  });
}

class Text {
  constructor(value) { this.value = String(value); this.parentElement = null; }

  get nodeType() { return 3; }
  get nodeValue() { return this.value; }
  set nodeValue(value) {
    this.value = String(value);
    mutated({ type: 'characterData', target: this, addedNodes: [], removedNodes: [] });
  }
  get textContent() { return this.value; }
  get parentNode() { return this.parentElement; }
  cloneNode() { return new Text(this.value); }
  contains(node) { return node === this; }
}

class El {
  get childNodesType() { return Text; }

  constructor(tag, attrs = {}, children = []) {
    this.tagName = String(tag).toUpperCase();
    this.attrs = { ...attrs };
    this.nodes = [];
    this.parentElement = null;
    this.listeners = {};
    this.style = this.watched(this.attrs.style);
    children.forEach((c) => this.appendChild(c));
  }

  // As a browser: writing the style a node already has is no mutation.
  watched(text) {
    return declaration(text, (serial) => {
      if (serial) this.attrs.style = serial; else delete this.attrs.style;
      this.note('style');
    });
  }

  get nodeType() { return 1; }
  get localName() { return this.tagName.toLowerCase(); }
  get id() { return this.attrs.id || ''; }
  set id(value) { this.attrs.id = value; }
  classes() { return String(this.attrs.class || '').split(/\s+/).filter(Boolean); }
  get className() { return this.attrs.class || ''; }
  get childNodes() { return this.nodes.slice(); }
  get children() { return this.nodes.filter((n) => n.nodeType === 1); }
  get parentNode() { return this.parentElement; }
  // The words a fixture gives an element, with nobody told.
  set _text(value) {
    const words = value ? [new Text(value)] : [];
    words.forEach((n) => { n.parentElement = this; });
    this.nodes = words.concat(this.children);
  }
  get ownerSVGElement() {
    for (let up = this.parentElement; up; up = up.parentElement) if (up.tagName === 'SVG') return up;
    return null;
  }
  getAnimations() { return this.anims || []; }
  animate(keys, timing) {
    const twin = { keys, timing, currentTime: null, cancelled: false,
      cancel() { this.cancelled = true; }, pause() { this.paused = true; } };
    (this.played = this.played || []).push(twin);
    return twin;
  }

  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
  }

  note(name) {
    mutated({ type: 'attributes', attributeName: name, target: this, addedNodes: [], removedNodes: [] });
  }

  setAttribute(name, value) {
    this.attrs[name] = String(value);
    if (name === 'style') this.style.reload(value);
    this.note(name);
  }

  removeAttribute(name) {
    delete this.attrs[name];
    if (name === 'style') this.style.reload('');
    this.note(name);
  }

  moved(added, removed) {
    mutated({ type: 'childList', target: this, addedNodes: added, removedNodes: removed });
  }

  appendChild(child) { return this.insertBefore(child, null); }

  insertBefore(child, before) {
    if (child.parentElement) child.parentElement.removeChild(child);
    child.parentElement = this;
    const at = before ? this.nodes.indexOf(before) : -1;
    if (at === -1) this.nodes.push(child); else this.nodes.splice(at, 0, child);
    this.moved([child], []);
    return child;
  }

  removeChild(child) {
    this.nodes.splice(this.nodes.indexOf(child), 1);
    child.parentElement = null;
    this.moved([], [child]);
    return child;
  }

  get firstElementChild() { return this.children[0] || null; }
  get firstChild() { return this.nodes[0] || null; }

  get innerHTML() { return ''; }

  set innerHTML(value) {
    if (value !== '') throw new Error('the shim only supports innerHTML = ""');
    const gone = this.nodes.splice(0);
    gone.forEach((c) => { c.parentElement = null; });
    this.moved([], gone);
  }

  get textContent() { return this.nodes.map((c) => c.textContent).join(''); }

  set textContent(value) {
    const gone = this.nodes.splice(0);
    gone.forEach((c) => { c.parentElement = null; });
    this._text = String(value);
    this.moved(this.nodes.slice(), gone);
  }

  cloneNode() {
    const copy = new El(this.tagName, this.attrs);
    copy.rect = this.rect;
    copy.style = copy.watched(this.style.cssText);
    copy.look = this.look;
    this.nodes.forEach((c) => {
      const twin = c.cloneNode(true);
      twin.parentElement = copy;
      copy.nodes.push(twin);
    });
    return copy;
  }

  descendants() {
    return this.children.reduce((out, c) => out.concat([c], c.descendants()), []);
  }

  contains(node) {
    while (node) {
      if (node === this) return true;
      node = node.parentElement;
    }
    return false;
  }

  querySelector(selector) {
    const parts = selector.trim().split(' > ');
    return this.descendants().find((n) => chainMatches(n, parts, this)) || null;
  }

  // `[attribute]`, or what a stylesheet rule of a fixture says.
  matches(selector) {
    const m = /^\[([a-z-]+)\]$/.exec(selector);
    if (m) return Object.prototype.hasOwnProperty.call(this.attrs, m[1]);
    if (selector === ':root') return !this.parentElement;
    return selector.split(',').some((s) => chainMatches(this, s.trim().split(' > '), null));
  }

  querySelectorAll(selector) {
    if (selector === '*') return this.descendants();
    return this.descendants().filter((n) => n.matches(selector));
  }

  closest(selector) {
    let node = this;
    while (node) {
      if (node.matches && node.matches(selector)) return node;
      node = node.parentElement;
    }
    return null;
  }

  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }

  getBoundingClientRect() {
    const [left, top, width, height] = this.rect || [0, 0, 100, 40];
    return { left, top, width, height };
  }

  find(id) {
    if (this.attrs.id === id) return this;
    for (const child of this.children) {
      const hit = child.find(id);
      if (hit) return hit;
    }
    return null;
  }
}

const el = (tag, attrs, children) => new El(tag, attrs, children);

/* -------------------------------------------------------------- the fixture */

// A feed shaped exactly like the one views_overlay_feed publishes.
const side = (name, score) => ({ name, tag: name.slice(0, 3).toUpperCase(), logo: '/media/' + name + '.png', score });

const FEED = {
  version: 'v1',
  match: { home: side('Pinned Home', 3), away: side('Pinned Away', 1), round_label: 'Third place',
    is_third_place: true, is_final: false },
  next: { home: side('Next Home', 0), away: side('Next Away', 0), round_label: 'Final' },
  on_air: { match: { home: side('Old On Air', 9), away: side('Old Away', 9) }, next: null },
  groups: [{ group_number: 1, name: 'Group A', rows: [
    { place: 1, name: 'Group One', points: 6 }, { place: 2, name: 'Group Two', points: 3 }] }],
  knockout: { rounds: [{ round: 1, label: 'Final', matches: [
    { home: side('Round Home', 2), away: side('Round Away', 0), round_label: 'Final' }] }] },
  tournament: { title: 'Slot Cup', game: 'EA FC 26', logo: '/media/cup.png' },
  asset: {
    hero: '/media/studio/hero.png',
    bug: '/media/studio/bug.png',
  },
  assets: [
    { name: 'Hero shot', kind: 'image', url: '/media/studio/hero.png', slot: 'hero' },
  ],
  teams: [
    {
      tag: 'ALPHA',
      name: 'Test Alpha',
      logo: '/media/alpha.png',
      place: 1,
      won: 1,
      qualified: true,
      players: [
        {
          ign: 'zainab',
          img: '/media/studio/zainab-1.png',
          pictures: ['/media/studio/zainab-1.png', '/media/studio/zainab-2.png'],
        },
        { ign: 'musa', img: null, pictures: [] },
      ],
    },
    { tag: 'BRAVO', name: 'Test Bravo', logo: '/media/bravo.png', place: 2, won: 0, qualified: false, players: [] },
  ],
};

function buildPage(extra = {}) {
  const runtimeTag = el('script', { id: 'vent-overlay-runtime', 'data-feed': '/feed/', 'data-every': '0',
    ...(extra.attrs || {}) });

  // A hero picture at the top level, plus one inside a repeat over teams.
  const hero = el('img', { id: 'hero', 'data-vent-src': 'asset.hero' });
  const title = el('h1', { id: 'title', 'data-vent': 'tournament.title' });

  const standings = el('tbody', { id: 'standings', 'data-vent-repeat': 'standings' }, [
    el('tr', {}, [
      el('td', { 'data-vent': 'place' }),
      el('td', { 'data-vent': 'name' }),
      // The regression: a studio picture addressed from inside a repeat.
      el('img', { 'data-vent-src': 'asset.bug' }),
      el('span', { 'data-vent-show': 'won' }, [el('i', {})]),
    ]),
  ]);

  // A repeat inside a repeat: every picture the studio holds of each player.
  const players = el('div', { id: 'players', 'data-vent-repeat': 'players' }, [
    el('div', {}, [
      el('span', { 'data-vent': 'ign' }),
      el('div', { 'data-vent-repeat': 'pictures' }, [
        el('img', { 'data-vent-src': 'url' }),
      ]),
    ]),
  ]);

  const unknown = el('span', { id: 'unknown', 'data-vent': 'nothing.at.all' });

  const marked = [
    el('span', { id: 'm-name', 'data-vent': 'match.home.name' }),
    el('span', { id: 'm-legacy', 'data-vent': 'on_air.match.away.name' }),
    el('span', { id: 'm-next', 'data-vent': 'on_air.next.home.name' }),
    el('ul', { id: 'in-row', 'data-vent-repeat': 'standings' }, [
      el('li', {}, [el('b', { 'data-vent': 'match.home.name' })])]),
    el('ol', { id: 'group-rows', 'data-vent-repeat': 'groups.0.rows' }, [
      el('li', {}, [el('b', { 'data-vent': 'name' })])]),
    el('ol', { id: 'round-rows', 'data-vent-repeat': 'knockout.rounds.0.matches' }, [
      el('li', {}, [el('b', { 'data-vent': 'home.name' })])]),
  ];
  const wired = [
    el('div', { id: 'w-table' }, [el('p', {}, [el('b', {})])]),
    el('div', { id: 'w-group' }, [el('p', {}, [el('b', {})])]),
    el('h2', { id: 'w-name' }),
  ];
  const body = el('body', {}, [runtimeTag, title, hero, standings, players, unknown, ...marked, ...wired]);
  const html = el('html', { ...(extra.html || {}) }, [body]);
  const names = new Set();
  html.classList = { add: (n) => names.add(n), remove: (n) => names.delete(n), contains: (n) => names.has(n) };
  return { html, body };
}

/* ------------------------------------------------------------- running it */

const settle = async () => {
  for (let i = 0; i < 20; i += 1) await Promise.resolve();
  await new Promise((r) => setTimeout(r, 10));
};

function visibilityOf(node) {
  for (let up = node; up; up = up.parentElement) {
    const own = up.style.visibility || (up.look || {}).visibility;
    if (own) return own;
  }
  return 'visible';
}

/* The one second clock, n times. */
const runSeconds = (page, n) => {
  for (let i = 0; i < n; i += 1) page.seen.timers.filter((t) => t.every === 1000).forEach((t) => t.fn());
};
/* The unseen pictures that asked for an address, from now on. */
const probesOf = (page, url) => {
  const made = [];
  const doc = page.sandbox.document;
  const real = doc.createElement;
  doc.createElement = (tag) => { const el = real.call(doc, tag); made.push(el); return el; };
  return () => made.filter((el) => el.getAttribute('src') === url && !el.parentElement);
};

async function run(source, extra = {}) {
  watchers = [];
  const { html, body } = extra.page ? extra.page() : buildPage(extra);
  const seen = { urls: [], reloads: 0, timers: [], sent: [] };
  const listeners = [];
  const feed = extra.feed || FEED;
  const store = extra.store || {};

  const document = {
    readyState: extra.loading ? 'loading' : 'complete',
    addEventListener: (type, fn) => { listeners.push({ type, fn }); },
    documentElement: html,
    body,
    head: html.children.find((c) => c.tagName === 'HEAD') || null,
    getElementById: (id) => html.find(id),
    createElement: (tag) => new El(tag),
    createElementNS: (space, tag) => new El(tag),
    createTextNode: (words) => new Text(words),
    querySelector: (sel) => {
      const parts = sel.trim().split(' > ');
      return [html].concat(html.descendants()).find((n) => chainMatches(n, parts, null)) || null;
    },
    querySelectorAll: (sel) => html.querySelectorAll(sel),
    contains: (node) => html.contains(node),
    styleSheets: extra.sheets || [],
    getAnimations: () => [{ cancel: () => { seen.replays += 1; }, play() {} }],
  };
  seen.replays = 0;
  seen.state = extra.state || null;

  const window = {};
  const sandbox = {
    document,
    window,
    location: { search: extra.search || '', pathname: '/overlay/x/', reload: () => { seen.reloads += 1; } },
    sessionStorage: {
      getItem: (k) => (k in store ? store[k] : null),
      setItem: (k, v) => { store[k] = String(v); },
    },
    URLSearchParams,
    Date,
    Math,
    Number,
    String,
    Array,
    console: { warn() {} },
    MutationObserver: Observer,
    // Visibility is inherited, as in a browser.
    // As a browser: a node outside the document has no computed style. The
    // class `css-pic` stands for a picture given by the design's stylesheet.
    getComputedStyle: (node) => (!html.contains(node) ? { backgroundImage: '', backgroundSize: '',
      display: '', visibility: '', opacity: '' } : {
      backgroundImage: node.style.backgroundImage
        || (/background(-image)?:[^;]*url\(/.test(node.attrs.style || '')
          || node.classes().includes('css-pic') ? 'url("x")' : (node.look || {}).backgroundImage || 'none'),
      backgroundSize: node.style.backgroundSize || 'auto',
      display: node.style.display || (node.look || {}).display || 'block',
      visibility: visibilityOf(node),
      opacity: node.style.opacity || (node.look || {}).opacity || '1',
      color: node.style.color || (node.look || {}).color || 'rgb(0, 0, 0)',
      backgroundColor: node.style.backgroundColor || (node.look || {}).backgroundColor || 'rgba(0, 0, 0, 0)',
      fontFamily: node.style.fontFamily || (node.look || {}).fontFamily || 'serif',
      fontSize: node.style.fontSize || (node.look || {}).fontSize || '16px',
      fontWeight: node.style.fontWeight || (node.look || {}).fontWeight || '400',
      textAlign: node.style.textAlign || (node.look || {}).textAlign || 'start',
      translate: node.style.translate || (node.look || {}).translate || 'none',
      scale: node.style.scale || (node.look || {}).scale || 'none',
    }),
    addEventListener: (type, fn, opts) => {
      listeners.push({ type, fn, capture: opts === true || Boolean(opts && opts.capture) });
    },
    innerWidth: 1920,
    innerHeight: 1080,
    setInterval: (fn, every) => { seen.timers.push({ fn, every }); return 0; },
    setTimeout,
    clearTimeout,
    fetch: (url) => {
      seen.urls.push(String(url));
      if (extra.noAnswer && String(url).indexOf('/state/') === -1) return Promise.reject(new Error('the line dropped'));
      if (String(url).indexOf('/state/') !== -1) {
        if (extra.stateFails) return Promise.reject(new Error('the line dropped'));
        const body_ = { data: { animation: extra.animation || { play: 0 }, stamp: extra.stamp || '',
          ...(seen.state || {}) } };
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body_) });
      }
      return Promise.resolve({
        status: 200,
        json: () => Promise.resolve({ status: 'success', data: JSON.parse(JSON.stringify(feed)) }),
      });
    },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  const parent = { postMessage: (msg) => seen.sent.push(JSON.parse(JSON.stringify(msg))) };
  sandbox.parent = extra.framed ? parent : sandbox;
  if (extra.build) sandbox.build = (data) => extra.build(body, data);

  // A message from the framing screen, or from somebody else.
  const post = async (data, source = parent) => {
    listeners.filter((l) => l.type === 'message').forEach((l) => l.fn({ data, source }));
    await settle();
  };
  // A press, the way a browser delivers it: window capture first, then the
  // page's own handlers from the target upwards.
  const press = async (target, type = 'click', at = null) => {
    const event = { type, target, ...(at ? { clientX: at[0], clientY: at[1] } : {}), prevented: false, stopped: false,
      preventDefault() { this.prevented = true; },
      stopPropagation() { this.stopped = true; },
      stopImmediatePropagation() { this.stopped = true; } };
    listeners.filter((l) => l.type === type && l.capture).forEach((l) => l.fn(event));
    for (let node = target; node && !event.stopped; node = node.parentElement) {
      (node.listeners[type] || []).forEach((fn) => fn(event));
    }
    await settle();
    return event;
  };

  const fire = async (type, props = {}) => {
    const event = { type, prevented: false, stopped: false, ...props,
      preventDefault() { this.prevented = true; },
      stopPropagation() { this.stopped = true; },
      stopImmediatePropagation() { this.stopped = true; } };
    listeners.filter((l) => l.type === type).forEach((l) => l.fn(event));
    await settle();
    return event;
  };

  vm.createContext(sandbox);
  vm.runInContext(source, sandbox, { filename: 'overlay-runtime.js' });

  // The first poll() is already in flight; let its promise chain settle.
  await settle();

  // The parser finishing a document the feed answered in the middle of.
  const parsed = async () => {
    document.readyState = 'interactive';
    listeners.filter((l) => l.type === 'DOMContentLoaded').forEach((l) => l.fn({}));
    await settle();
  };

  return { html, body, document, sandbox, seen, store, post, press, parsed, fire };
}

/* --------------------------------------------------------------- the claims */

function check(page) {
  const { body } = page;
  const failures = [];
  const want = (label, actual, expected) => {
    if (actual !== expected) {
      failures.push(`${label}\n      wanted ${JSON.stringify(expected)}\n      got    ${JSON.stringify(actual)}`);
    }
  };

  want('the title is filled', body.find('title').textContent, 'Slot Cup');

  want('a studio picture fills asset.hero at the top level',
    body.find('hero').getAttribute('src'), '/media/studio/hero.png');

  const rows = body.find('standings').children;
  want('a repeat draws one row per team', rows.length, 2);

  if (rows.length === 2) {
    want('a bare name in a row reads that row',
      rows[0].children[1].textContent, 'Test Alpha');
    // This is the one that was silently blank: `asset.bug` inside a repeat
    // fell through to the row and resolved to ''.
    want('a studio picture fills asset.<name> inside a repeat',
      rows[0].children[2].getAttribute('src'), '/media/studio/bug.png');
    want('data-vent-show draws a team that has won',
      rows[0].children[3].style.display, '');
    want('data-vent-show hides a team on zero',
      rows[1].children[3].style.display, 'none');
  }

  const players = body.find('players').children;
  want('a players repeat draws one row per player', players.length, 2);

  if (players.length === 2) {
    want('a player row reads its own field', players[0].children[0].textContent, 'zainab');
    const shots = players[0].children[1].children;
    want('a repeat inside a repeat draws that row own list', shots.length, 2);
    if (shots.length === 2) {
      // The repeat's template is the <img> itself, so each row is one image.
      want('a string row is addressable as url',
        shots[0].getAttribute('src'), '/media/studio/zainab-1.png');
      want('the second picture is the second picture',
        shots[1].getAttribute('src'), '/media/studio/zainab-2.png');
    }
    want('a player with no pictures draws none',
      players[1].children[1].children.length, 0);
  }

  want('a name nobody publishes fills empty rather than throwing',
    body.find('unknown').textContent, '');

  return failures;
}

/* The match a link shows, one list function for both routes, the link options
   and a page that keeps itself current (package P1). */
const BINDINGS = JSON.stringify([
  { selector: '#w-table', kind: 'repeat', field: 'standings', limit: 8,
    row_fields: [{ selector: 'b', kind: 'text', field: 'name' }] },
  { selector: '#w-group', kind: 'repeat', field: 'groups.0.rows', limit: 8,
    row_fields: [{ selector: 'b', kind: 'text', field: 'name' }] },
  { selector: '#w-name', kind: 'text', field: 'on_air.match.home.name' },
]);
const STATE = { 'data-state': '/overlay/x/state/' };
const names = (host) => (host ? host.children.map((c) => c.textContent).join(',') : null);

async function checkMatch(source) {
  const failures = [];
  const want = (label, actual, expected) => {
    if (actual !== expected) {
      failures.push(`${label}\n      wanted ${JSON.stringify(expected)}\n      got    ${JSON.stringify(actual)}`);
    }
  };
  const page = await run(source, { attrs: { 'data-bindings': BINDINGS } });
  const get = (id) => page.body.find(id);
  want('match.* reads the feed root', get('m-name').textContent, 'Pinned Home');
  want('on_air.match.* means match.*', get('m-legacy').textContent, 'Pinned Away');
  want('on_air.next.* means next.*', get('m-next').textContent, 'Next Home');
  want('match.* reads the root inside a repeat', get('in-row').children[0]?.textContent, 'Pinned Home');
  want('a marked repeat reads a group table', names(get('group-rows')), 'Group One,Group Two');
  want('a marked repeat reads a knockout round', names(get('round-rows')), 'Round Home');
  want('a wired standings list fills from the table', names(get('w-table')), 'Test Alpha,Test Bravo');
  want('a wired group list fills', names(get('w-group')), 'Group One,Group Two');
  want('a wired on_air.match name means match', get('w-name').textContent, 'Pinned Home');
  want('window.VENT.match is there for scripts', page.sandbox.VENT?.match?.home?.name, 'Pinned Home');
  want('the raw on_air object is left as sent', page.sandbox.VENT?.on_air?.match?.home?.name, 'Old On Air');

  /* A picture is the right one, the design's own, or nothing (B8). */
  const withHero = (hero) => ({ ...FEED, asset: { ...FEED.asset, hero } });
  const pictured = async (hero, own) => {
    const p = await run(source, { feed: withHero(hero), page: () => {
      const made = buildPage(); if (own) made.body.find('hero').attrs.src = own; return made; } });
    return { page: p, hero: p.body.find('hero'), fail: () => p.body.find('hero').listeners.error.forEach((fn) => fn()) };
  };
  want('no picture shows the one the file came with', (await pictured('', 'data:own')).hero.getAttribute('src'), 'data:own');
  const unowned = await pictured('/media/gone.png', '');
  want('a marked picture that loads is on screen', unowned.hero.style.visibility || '', '');
  unowned.fail();
  want('one that is gone, with none in the file, is hidden and not an empty box', unowned.hero.style.visibility, 'hidden');
  want('so is one the feed has nothing for', (await pictured('', '')).hero.style.visibility, 'hidden');
  want('the file\'s own picture is never hidden', (await pictured('', 'data:own')).hero.style.visibility || '', '');
  const lost = await pictured('/media/gone.png', 'data:own');
  want('a picture replaces the one in the file', lost.hero.getAttribute('src'), '/media/gone.png');
  lost.fail();
  want('a picture that does not load goes back to the one in the file', lost.hero.getAttribute('src'), 'data:own');
  /* Ten seconds later, with the data unmoved, it is asked for again, out of sight. */
  const asks = probesOf(lost.page, '/media/gone.png');
  runSeconds(lost.page, 9);
  want('not before ten seconds', asks().length, 0);
  runSeconds(lost.page, 1);
  want('a picture that failed is tried again after ten seconds', asks().length, 1);
  want('and nothing on screen blinks while it is', lost.hero.getAttribute('src'), 'data:own');
  runSeconds(lost.page, 10);
  want('one that fails again is asked for again', asks().length, 2);
  asks()[1].listeners.load.forEach((fn) => fn());
  want('it is drawn when it arrives', lost.hero.getAttribute('src'), '/media/gone.png');
  runSeconds(lost.page, 20);
  want('and is left alone from then on', asks().length, 2);
  const bare = await pictured('/media/gone.png', '');
  bare.fail();
  want('with none in the file nothing is drawn', bare.hero.getAttribute('src') || '', '');
  /* The old address goes before the new one arrives, or the last face stays up. */
  const turn = { hero: '/media/one.png' };
  const step = async (page, hero) => { turn.hero = hero; page.seen.timers.forEach((t) => t.fn()); await settle(); await settle(); };
  const turning = async (tag) => {
    turn.hero = '/media/one.png';
    const page = await run(source, { attrs: { 'data-every': '4000' },
      feed: { ...FEED, get asset() { return { ...FEED.asset, hero: turn.hero }; }, get version() { return `t${turn.hero}`; } },
      page: () => { const made = buildPage({ attrs: { 'data-every': '4000' } }); const h = made.body.find('hero');
        if (tag) { h.tagName = tag.toUpperCase(); h.load = () => { h.unloaded = (h.unloaded || 0) + 1; }; }
        return made; } });
    const el = page.body.find('hero');
    const said = [];
    const [set, drop] = [el.setAttribute, el.removeAttribute];
    el.setAttribute = (n, v) => { if (n === 'src') said.push(v); return set.call(el, n, v); };
    el.removeAttribute = (n) => { if (n === 'src') said.push('off'); return drop.call(el, n); };
    return { page, el, said };
  };
  const face = await turning();
  await step(face.page, '/media/two.png');
  want('the last picture is taken off before the next is asked for', face.said.join(), 'off,/media/two.png');
  await step(face.page, '/media/two.png');
  want('and one that did not change is not written again', face.said.length, 2);
  /* A probe for an address the piece no longer wants, landing late. */
  face.el.listeners.error.forEach((fn) => fn());
  const late = probesOf(face.page, '/media/two.png');
  runSeconds(face.page, 10);
  await step(face.page, '/media/three.png');
  late().forEach((el) => el.listeners.load.forEach((fn) => fn()));
  want('a late arrival never draws an address that has moved on', face.el.getAttribute('src'), '/media/three.png');
  const film = await turning('video');
  await step(film.page, '');
  want('a video with nothing to show lets go of the last one', [film.el.getAttribute('src'), film.el.unloaded].join(), ',1');
  const wiredHero = await run(source, { feed: withHero('/media/gone.png'), attrs: { 'data-bindings': JSON.stringify([
    { selector: '#hero', kind: 'src', field: 'asset.hero' }]) }, page: () => {
    const made = buildPage({ attrs: { 'data-bindings': JSON.stringify([{ selector: '#hero', kind: 'src', field: 'asset.hero' }]) } });
    delete made.body.find('hero').attrs['data-vent-src']; return made; } });
  const wiredPicture = wiredHero.body.find('hero');
  want('a wired picture shows', wiredPicture.style.visibility, '');
  wiredPicture.listeners.error.forEach((fn) => fn());
  want('a wired picture that does not load is hidden', wiredPicture.style.visibility, 'hidden');
  const wiredAsks = probesOf(wiredHero, '/media/gone.png');
  runSeconds(wiredHero, 10);
  wiredAsks().forEach((el) => el.listeners.load.forEach((fn) => fn()));
  want('and is seen once it arrives', [wiredPicture.style.visibility, wiredPicture.getAttribute('src')].join(), ',/media/gone.png');
  const nextMatch = { hero: '/media/one.png' };
  const moving = await run(source, { attrs: { 'data-every': '4000' }, feed: { ...FEED, get asset() { return { ...FEED.asset, hero: nextMatch.hero }; },
    get version() { return `v${nextMatch.hero}`; } } });
  nextMatch.hero = '';
  moving.seen.timers.forEach((t) => t.fn()); await settle(); await settle();
  want('the last player is not left under the next name', moving.body.find('hero').getAttribute('src') || '', '');

  const linked = await run(source, { search: '?M=223&Station=Stage%201&T=bravo&s=abc',
    attrs: { ...STATE }, animation: { play: 0, hidden: true } });
  const feedUrl = linked.seen.urls.find((u) => u.indexOf('/feed/') === 0) || '';
  const asked = new URLSearchParams(feedUrl.split('?')[1] || '');
  want('?M= reaches the feed as m', asked.get('m'), '223');
  want('?Station= reaches the feed as station', asked.get('station'), 'Stage 1');
  want('?T=bravo points at that team', linked.sandbox.VENT?.__team?.name, 'Test Bravo');
  want('a hidden design hides', linked.html.style.visibility, 'hidden');

  /* A list written into words, and a clock nobody has. */
  const spoken = async (feed) => {
    const p = await run(source, { attrs: { 'data-bindings': JSON.stringify([
      { selector: '#title', kind: 'text', field: 'live.0.score' }, { selector: '#w-name', kind: 'text', field: 'clock.text' }]) },
    feed: { ...FEED, ...feed } });
    return [p.body.find('title').textContent, p.body.find('w-name').textContent].join('|');
  };
  want('a score in a row reads as a score, and no clock reads as nothing', await spoken({ live: [{ score: [2, 1] }] }), '2 : 1|');
  want('a clock at nought is still a clock', await spoken({ live: [{ score: ['a', 'b'] }], clock: { seconds: 0, running: false } }), 'a, b|00:00');

  /* A design that says how it leaves is given that long, once. */
  const onAir = { play: 0, hidden: false };
  const leaves = await run(source, { attrs: { ...STATE }, html: { 'data-vent-exit': '30' }, animation: onAir });
  const tick = async () => { leaves.seen.timers.filter((t) => t.every === 2000).forEach((t) => t.fn()); await settle(); };
  const shows = () => [leaves.html.style.visibility || '', leaves.html.classList.contains('vent-out')].join();
  await tick();
  onAir.hidden = true;
  await tick(); await tick();
  want('a design with an exit plays it before it hides', shows(), ',true');
  onAir.hidden = false;
  await tick(); await later(60);
  want('one brought back while leaving stays', shows(), ',false');
  onAir.hidden = true;
  await tick(); await later(60);
  want('and it is gone when its exit is over', shows(), 'hidden,true');
  onAir.hidden = false;
  await tick();
  want('and back whole when it is wanted again', shows(), ',false');
  const opensOff = await run(source, { attrs: { ...STATE }, html: { 'data-vent-exit': '30' }, animation: { play: 0, hidden: true } });
  want('one opened while off air never shows', opensOff.html.style.visibility, 'hidden');

  /* Rows a page asked to keep are filled where they are; the rest are new. */
  for (const [how, same] of [['keep', true], ['', false]]) {
    const list = new El('div', { id: 'kept', 'data-vent-repeat': 'live', ...(how ? { 'data-vent-rows': how } : {}) },
      [new El('p', {}, [new El('b', { 'data-vent': 'home' }), new El('i', { 'data-vent-repeat': 'cards' }, [new El('u', { 'data-vent': 'n' })])])]);
    const rows = [{ home: 'Ada', cards: [{ n: 'x' }] }, { home: 'Bola', cards: [] }];
    const feed = { ...FEED, live: rows, version: 'k1' };
    const p = await run(source, { attrs: { ...STATE }, feed, page: () => {
      const made = buildPage({ attrs: { ...STATE } }); made.body.appendChild(list); return made; } });
    const was = list.children.slice();
    rows[0] = { home: 'Chidi', cards: [{ n: 'y' }] }; feed.version = 'k2';
    await p.sandbox.VENTOverlay.refresh(); await settle();
    want(`rows ${how || 'not kept'}: drawn, and ${same ? 'the same' : 'new'} ones`,
      `${list.textContent} ${list.children[0] === was[0]}`, `ChidiyBola ${same}`);
  }

  /* Words that read on any kit, from the page's own three colours. */
  const reading = async (kit) => {
    const p = await run(source, { page: () => {
      const made = looksPage({ 'data-kit': JSON.stringify(kitOf(kit)) })();
      made.html.setAttribute('data-vent-colours', '#ED1C24 #17181C #F4F2EE'); return made; } });
    return ['--vent-on-primary', '--vent-on-primary-large', '--vent-on-secondary', '--vent-accent'].map((n) => rootVar(p, n)).join();
  };
  want('a white main colour gets dark words on it', await reading({ primary: '#FFFFFF' }), '#111215,#111215,#F4F2EE,#FFFFFF');
  want('a strong red keeps off white for large words only', await reading({ primary: '#ED1C24' }), '#111215,#F4F2EE,#F4F2EE,#ED1C24');
  want('a dark main colour is not used for words on a dark ground', await reading({ primary: '#0B1F6B' }), '#F4F2EE,#F4F2EE,#F4F2EE,#F4F2EE');

  const always = await run(source, { search: '?Always', attrs: { ...STATE },
    animation: { play: 0, hidden: true } });
  want('?always never hides', always.html.style.visibility, '');

  /* "Take off" must leave the screen at once, on a design with no wiring too:
     a slower poll for those left a graphic on air for up to 20 seconds. */
  const stateEvery = (p) => p.seen.timers.filter((t) => t.every === 2000).length;
  const quiet = await run(source, { attrs: { ...STATE } });
  want('an unwired page asks for its state every 2 seconds', stateEvery(quiet), 1);
  const wiredPage = await run(source, { attrs: { ...STATE, 'data-bindings': BINDINGS } });
  want('a wired page asks for its state every 2 seconds', stateEvery(wiredPage), 1);

  const poke = async (p) => {
    p.seen.timers.filter((t) => t.every === 2000).forEach((t) => t.fn());
    await settle();
  };
  const same = await run(source, { attrs: { ...STATE, 'data-stamp': 'a' }, stamp: 'a' });
  await poke(same);
  want('the same stamp does not reload', same.seen.reloads, 0);
  const moved = await run(source, { attrs: { ...STATE, 'data-stamp': 'a' }, stamp: 'b' });
  await poke(moved);
  want('a moved stamp reloads once', moved.seen.reloads, 1);
  const again = await run(source, { attrs: { ...STATE, 'data-stamp': 'a' }, stamp: 'b', store: moved.store });
  await poke(again);
  want('two answers that keep differing never loop', again.seen.reloads, 0);
  const soon = await run(source, { attrs: { ...STATE, 'data-stamp': 'b' }, stamp: 'c', store: moved.store });
  want('at most one reload a minute', soon.seen.reloads, 0);
  const down = await run(source, { attrs: { ...STATE, 'data-stamp': 'a' }, stamp: 'b', stateFails: true });
  await poke(down);
  want('no reload when the server cannot be reached', down.seen.reloads, 0);
  return failures;
}

/* The wiring picker (inbox 719): the drawn page lists what it holds, a press
   picks, a wired value holds, and only the framing screen is listened to. */
const later = (ms) => new Promise((r) => setTimeout(r, ms));
const lastOf = (page, type) => page.seen.sent.filter((m) => m.type === type).pop();

// A scripted scorebug: names empty in the file, filled by its own build().
function scripted() {
  const runtimeTag = el('script', { id: 'vent-overlay-runtime', 'data-feed': '/feed/', 'data-every': '0' });
  const hn = el('i', { id: 'hn' });
  const word = el('b');
  word._text = 'word';
  const bar = el('div', { class: 'bar' }, [
    el('div', { id: 'hp', class: 'pic circle' }),
    el('span', { class: 'nm' }, [hn]),
    el('div', { id: 'score' }, [el('span', { id: 'hs' })]),
    el('div', { class: 'box' }, [word]),
  ]);
  const table = el('div', { id: 'tbl' }, [
    el('div', { class: 'colh' }),
    ...[1, 2, 3].map(() => el('div', { class: 'rw' }, [el('b', { class: 'nm' })])),
  ]);
  const own = el('div', { id: 'vent-layers' }, [el('b', { class: 'x' })]);
  const body = el('body', {}, [el('script'), el('style'), bar, table, own]);
  return { html: el('html', {}, [el('head', {}, [runtimeTag]), body]), body };
}
const scriptPage = (runtimeAttrs) => () => {
  const page = scripted();
  Object.assign(page.html.find('vent-overlay-runtime').attrs, runtimeAttrs || {});
  return page;
};
const designerBuild = (body) => {
  body.find('hn').textContent = 'Designer name';
  body.find('hs').textContent = '7';
};

async function checkWiring(source) {
  const failures = [];
  const want = (label, actual, expected) => {
    const a = JSON.stringify(actual);
    const b = JSON.stringify(expected);
    if (a !== b) failures.push(`${label}\n      wanted ${b}\n      got    ${a}`);
  };

  /* 1. The drawn page reports what it holds. */
  const page = await run(source, { page: scriptPage(), framed: true, build: designerBuild });
  await later(30);
  const report = lastOf(page, 'vent-elements');
  const bySel = {};
  (report?.elements || []).forEach((e) => { bySel[e.selector] = e; });
  want('a name the script filled is listed with what it says', bySel['#hn']?.sample, 'Designer name');
  want('an empty picture box with an id is listed as empty', bySel['#hp']?.empty, true);
  want('its id and classes are told', [bySel['#hp']?.id, bySel['#hp']?.classes], ['hp', ['pic', 'circle']]);
  want('a repeat under a header row is listed with its rows', bySel['#tbl']?.rows, 3);
  want('its row fields are relative to one row',
    (bySel['#tbl']?.row_fields || []).map((f) => f.selector), ['b']);
  want('the runtime never lists its own nodes',
    Object.keys(bySel).filter((k) => /vent-/.test(k)), []);
  want('each entry has a rectangle in page pixels', bySel['#hn']?.rect?.length, 4);
  const count = page.seen.sent.filter((m) => m.type === 'vent-elements').length;
  page.body.find('hn').textContent = 'Changed';
  await later(380);
  want('the list is sent again when the page redraws',
    lastOf(page, 'vent-elements')?.elements.find((e) => e.selector === '#hn')?.sample, 'Changed');
  want('and not for nothing', page.seen.sent.filter((m) => m.type === 'vent-elements').length, count + 1);

  /* 2. A press chooses, and the page's own handler does not run. */
  let ran = 0;
  const box = (p) => p.body.children[2].children[3];
  const word = box(page).children[0];
  box(page).addEventListener('click', () => { ran += 1; });
  await page.press(word);
  want('before picking, the page handles its own presses', [ran, Boolean(lastOf(page, 'vent-picked'))], [1, false]);
  await page.post({ type: 'vent-pick', on: true });
  const event = await page.press(word);
  want('a press picks the nearest listed element', lastOf(page, 'vent-picked')?.selector,
    'html > body > div:nth-of-type(1) > div:nth-of-type(3) > b');
  want('the page handler does not run', [ran, event.prevented, event.stopped], [1, true, true]);
  await page.press(page.body.find('hn'));
  want('a press on an empty-file element picks it', lastOf(page, 'vent-picked')?.selector, '#hn');
  /* A design with pointer events off: the browser says the bare page was
     pressed, so the piece is found by position (24 December, the Cup pages). */
  page.body.find('hp').rect = [500, 500, 60, 60];
  page.body.find('hn').rect = [480, 480, 200, 100];
  await page.press(page.html, 'click', [520, 520]);
  want('pressed by position, the smallest piece there is picked', lastOf(page, 'vent-picked')?.selector, '#hp');
  await page.press(page.html, 'click', [660, 570]);
  want('and the piece round it where the small one is not', lastOf(page, 'vent-picked')?.selector, '#hn');
  const boxes = () => page.html.children.filter((c) => c.getAttribute('data-vent-own') !== null
    && c.style.display !== 'none');
  await page.post({ type: 'vent-outline', selector: '#hp' });
  want('the chosen element is boxed, and the box never takes a press',
    boxes().some((c) => /pointer-events:\s*none/.test(c.style.cssText || '')
      && /position:\s*fixed/.test(c.style.cssText || '')), true);
  await page.post({ type: 'vent-pick', on: false });
  await page.post({ type: 'vent-outline', selector: null });
  want('clearing the outline removes the boxes', boxes().length, 0);
  await page.press(word);
  want('after picking, the page handles its presses again', ran, 2);

  /* Sample words nobody answered: off air, faded in the studio, back when typed. */
  const yours = (bindings) => () => {
    const doc = parse('<html><body><div id="plate" data-vent-yours-group="1"><b id="guest" data-vent-yours="1">Name of your guest</b>'
      + '<i id="job" data-vent-yours="1">What they do</i></div><p id="title">Interview</p></body></html>');
    if (bindings) doc.body.find('vent-overlay-runtime').setAttribute('data-bindings', JSON.stringify(bindings));
    return doc;
  };
  const isWaiting = (p, id) => p.body.find(id).getAttribute('data-vent-waiting') !== null;
  const air = await run(source, { page: yours() });
  want('sample words nobody answered are off air, with their plate',
    ['plate', 'guest', 'job', 'title'].map((id) => isWaiting(air, id)), [true, true, true, false]);
  const typed = await run(source, {
    page: yours([{ selector: '#guest', field: 'own.words', words: 'Ada Obi', kind: 'text' }]) });
  want('a typed one is on air and keeps the plate',
    [...['plate', 'guest', 'job'].map((id) => isWaiting(typed, id)), typed.body.find('guest').textContent],
    [false, false, true, 'Ada Obi']);
  const studio = await run(source, { page: yours(), framed: true });
  want('the studio still draws the plate to press', [isWaiting(studio, 'plate'), isWaiting(studio, 'guest')], [false, true]);

  /* Before there is a match the studio's preview borrows one. A stream never does. */
  {
    const early = JSON.parse(JSON.stringify(FEED));
    early.match = null;
    const named = () => parse('<html><body><b id="who" data-vent="match.home.name">Home</b></body></html>');
    const made = { type: 'vent-sample', data: { match: { home: { name: 'Sample Home' } } } };
    const borrower = await run(source, { page: named, framed: true, feed: early });
    await borrower.post(made);
    want('the editor borrows a match while there is none', borrower.body.find('who').textContent, 'Sample Home');
    early.version = 'v2';
    early.match = { home: { name: 'Real Home' } };
    borrower.sandbox.VENTOverlay.refresh();
    await settle();
    want('and lets go of it when the real one comes', borrower.body.find('who').textContent, 'Real Home');
    const onAir = await run(source, { page: named, feed: { ...FEED, match: null } });
    await onAir.post(made);
    want('a page on stream takes no made up match', onAir.body.find('who').textContent, '');
  }

  /* 3. Live values. */
  await page.post({ type: 'vent-fields', keys: ['match.home.name', 'standings', 'groups.0.rows', 'nothing'] });
  want('each field is answered with what it reads now', lastOf(page, 'vent-values')?.values,
    { 'match.home.name': 'Pinned Home', standings: '2', 'groups.0.rows': '2', nothing: '' });
  await page.post({ type: 'vent-fields', keys: ['standings.0.name', 'players.0.ign'] });
  want('a part of a list row is answered for its first row', lastOf(page, 'vent-values')?.values,
    { 'standings.0.name': 'Test Alpha', 'players.0.ign': 'zainab' });
  const feed = JSON.parse(JSON.stringify(FEED));
  const live = await run(source, { page: scriptPage(), framed: true, feed });
  await live.post({ type: 'vent-fields', keys: ['match.home.name'] });
  feed.version = 'v2';
  feed.match.home.name = 'New Home';
  live.sandbox.VENTOverlay.refresh();
  await settle();
  want('and again when the data moves', lastOf(live, 'vent-values')?.values, { 'match.home.name': 'New Home' });

  /* 7. Only the framing screen is listened to; a page in OBS says nothing. */
  await later(350);
  const n = page.seen.sent.length;
  await page.post({ type: 'vent-pick', on: true }, {});
  await page.post({ type: 'vent-fields', keys: ['clock.text'] }, {});
  await page.press(word);
  want('messages from anything but the parent are ignored', [page.seen.sent.length, ran], [n, 3]);
  const obs = await run(source, { page: scriptPage() });
  await obs.post({ type: 'vent-pick', on: true });
  const free = await obs.press(obs.body.find('hn'));
  want('an unframed page sends nothing and takes no press', [obs.seen.sent.length, free.prevented], [0, false]);

  /* 4. A wired value holds against the page's own script, without looping. */
  const WIRED = JSON.stringify([
    { selector: '#hn', kind: 'text', field: 'match.home.name' },
    { selector: '#tbl', kind: 'repeat', field: 'standings', limit: 3,
      row_fields: [{ selector: 'b', kind: 'text', field: 'name' }] },
    { selector: '#hp', kind: 'src', field: 'match.home.logo' },
    { selector: 'html > body > div:nth-of-type(1) > div:nth-of-type(3) > b', kind: 'text', field: 'match.away.name' },
  ]);
  const held = await run(source, { page: scriptPage({ 'data-bindings': WIRED }), build: designerBuild });
  await later(20);
  const hn = held.body.find('hn');
  want('a wired value survives a build() that rewrites it', hn.textContent, 'Pinned Home');
  want('a wired picture is set as the background of a box', held.body.find('hp').style.backgroundImage,
    'url("/media/Pinned Home.png")');
  want('and fills the box', held.body.find('hp').style.backgroundSize, 'cover');
  const rows = () => held.body.find('tbl').children.filter((c) => c.attrs.class === 'rw');
  want('a wired list keeps the header above its rows',
    held.body.find('tbl').children.map((c) => c.attrs.class), ['colh', 'rw', 'rw']);
  const firstRow = rows()[0];
  hn.textContent = 'Rewritten later';
  if (rows()[0]) rows()[0].children[0].textContent = 'Scribbled';
  await settle();
  want('a wired value holds when the script rewrites it later', hn.textContent, 'Pinned Home');
  want('a wired row holds too', rows()[0]?.children[0].textContent, 'Test Alpha');
  want('and its rows are not rebuilt for that', rows()[0] === firstRow, true);
  // A page that answers every write with its own: it must not freeze.
  let writes = 0;
  const fight = new Observer(() => {
    if (writes >= 2000 || hn.textContent === 'mine') return;
    writes += 1;
    hn.textContent = 'mine';
  });
  fight.observe(hn);
  writes += 1;
  hn.textContent = 'mine';
  await later(40);
  want('two sides rewriting each other are slowed, never a loop', writes < 100, true);

  /* A file moved by its position control keeps its wiring. */
  const moved = await run(source, { page: scriptPage({ 'data-sits': '{"position":"top_left"}',
    'data-bindings': JSON.stringify([{ selector: 'html > body > div:nth-of-type(1) > div:nth-of-type(3) > b',
      kind: 'text', field: 'match.away.name' }]) }) });
  want('a wiring by path survives the position wrapper',
    moved.document.querySelector('html > body > div > div > div:nth-of-type(3) > b')?.textContent, 'Pinned Away');

  /* An unsaved wiring from the screen, then taken off again. */
  const preview = await run(source, { page: scriptPage(), framed: true });
  await preview.post({ type: 'vent-bindings', bindings: [{ selector: '#hn', kind: 'text', field: 'match.home.name' }] });
  want('the screen can wire an element the file left empty', preview.body.find('hn').textContent, 'Pinned Home');
  const listed = (key) => ({ selector: '#tbl', kind: 'repeat', field: 'standings', limit: 3,
    row_fields: [{ selector: 'b', kind: 'text', field: key }] });
  await preview.post({ type: 'vent-bindings', bindings: [listed('name')] });
  const header = preview.body.find('tbl').children[0];
  await preview.post({ type: 'vent-bindings', bindings: [listed('tag')] });
  want('another row field redraws the rows', preview.body.find('tbl').children[1]?.children[0].textContent, 'ALPHA');
  want('and leaves the header the design\'s script holds', preview.body.find('tbl').children[0] === header, true);

  /* A header in the file, the rows drawn by build(): the header is never taken
     for the row. */
  const headed = () => {
    const tag_ = el('script', { id: 'vent-overlay-runtime', 'data-feed': '/feed/', 'data-every': '0',
      'data-bindings': JSON.stringify([listed('tag')]) });
    const body = el('body', {}, [tag_, el('div', { id: 'tbl' }, [el('div', { class: 'colh' })])]);
    return { html: el('html', {}, [body]), body };
  };
  const drawRows = (body) => {
    const tbl = body.find('tbl');
    tbl.children.filter((c) => c.attrs.class === 'rw').forEach((c) => tbl.removeChild(c));
    ['x', 'y', 'z'].forEach((v) => {
      const nm = el('b', { class: 'nm' });
      nm._text = v;
      tbl.appendChild(el('div', { class: 'rw' }, [nm]));
    });
  };
  const built = await run(source, { page: headed, build: drawRows });
  await later(20);
  const kids = built.body.find('tbl').children;
  want('a header in the file stays one header over rows that build() draws',
    kids.map((c) => c.attrs.class), ['colh', 'rw', 'rw']);
  want('and the drawn rows are filled',
    kids.slice(1).map((c) => c.children[0]?.textContent), ['ALPHA', 'BRAVO']);

  /* The feed can answer while a heavy file is still being read: the head of
     a table is not its rows, whether or not build() is defined yet. */
  const early = await run(source, { page: headed, loading: true });
  want('nothing is copied while the file is still being read',
    early.body.find('tbl').children.map((c) => c.attrs.class), ['colh']);
  drawRows(early.body);
  await early.parsed();
  want('and the rows are filled once it has been',
    early.body.find('tbl').children.map((c) => c.children[0]?.textContent), [undefined, 'ALPHA', 'BRAVO']);

  /* Only rows are ever taken out of a wired list, whatever their classes
     say later. `kids` is [tag, class, text] per child, as the file has them. */
  const listOf = async (kids, then) => {
    const page = () => {
      const tag_ = el('script', { id: 'vent-overlay-runtime', 'data-feed': '/feed/', 'data-every': '0',
        'data-bindings': JSON.stringify([listed('name')]) });
      const nodes = kids.map(([tag, cls, text]) => {
        const b = el('b', { class: 'nm' });
        b._text = text;
        return el(tag, cls ? { class: cls } : {}, [b]);
      });
      const body = el('body', {}, [tag_, el('div', { id: 'tbl' }, nodes)]);
      return { html: el('html', {}, [body]), body };
    };
    const feed = JSON.parse(JSON.stringify(FEED));
    const run_ = await run(source, { page, feed });
    await later(20);
    const tbl = run_.body.find('tbl');
    if (then) {
      then(tbl);
      feed.version = 'v2';
      run_.sandbox.VENTOverlay.refresh();
      await settle();
    }
    return tbl.children.map((c) => `${c.attrs.class || '-'}:${c.textContent}`);
  };
  const T = ['Test Alpha', 'Test Bravo'];
  const plain = ['div', 'rw', 'sample'];
  const head = ['div', 'colh', 'NAME'];
  want('a header that gets a class after wiring stays',
    await listOf([head, plain, plain, plain], (tbl) => tbl.children[0].setAttribute('class', 'colh in')),
    ['colh in:NAME', `rw:${T[0]}`, `rw:${T[1]}`]);
  want('a header given the class the rows have stays',
    await listOf([head, plain, plain, plain], (tbl) => tbl.children[0].setAttribute('class', 'colh rw')),
    ['colh rw:NAME', `rw:${T[0]}`, `rw:${T[1]}`]);
  want('a footer that gets a class after wiring stays',
    await listOf([plain, plain, ['div', 'ft', 'TOTAL']], (tbl) => tbl.children[2].setAttribute('class', 'ft in')),
    [`rw:${T[0]}`, `rw:${T[1]}`, 'ft in:TOTAL']);
  want('a highlighted sample row is replaced like the others',
    await listOf([plain, plain, ['div', 'rw me', 'SAMPLE-ME'], plain]), [`rw:${T[0]}`, `rw:${T[1]}`]);
  want('and when it is the first one',
    await listOf([['div', 'rw gold', 'SAMPLE-ME'], plain, plain, plain]), [`rw:${T[0]}`, `rw:${T[1]}`]);
  want('a header that shares the row class and says it is a header stays',
    await listOf([['div', 'rw head', 'NAME'], plain, plain, plain]),
    ['rw head:NAME', `rw:${T[0]}`, `rw:${T[1]}`]);
  const item = ['li', '', 'sample'];
  want('a highlighted item among bare items is replaced',
    await listOf([item, item, ['li', 'me', 'SAMPLE-ME'], item]), [`-:${T[0]}`, `-:${T[1]}`]);
  want('a heading above bare blocks stays',
    await listOf([['div', 'cap', 'NAME'], ['div', '', 's'], ['div', '', 's'], ['div', '', 's']]),
    ['cap:NAME', `-:${T[0]}`, `-:${T[1]}`]);

  /* A wired list still knows which part of a row is a picture. */
  const faces = () => {
    const tag_ = el('script', { id: 'vent-overlay-runtime', 'data-feed': '/feed/', 'data-every': '0' });
    const row = () => el('div', { class: 'rw' }, [el('div', { class: 'css-pic' })]);
    const body = el('body', {}, [tag_, el('div', { id: 'list' }, [row(), row(), row()])]);
    return { html: el('html', {}, [body]), body };
  };
  const face = await run(source, { page: faces, framed: true });
  await later(30);
  const parts = () => (lastOf(face, 'vent-elements')?.elements.find((e) => e.selector === '#list')
    ?.row_fields || []).map((f) => f.kind);
  want('a picture from the stylesheet is a picture part', parts(), ['src']);
  await face.post({ type: 'vent-bindings', bindings: [{ selector: '#list', kind: 'repeat',
    field: 'standings', limit: 3, row_fields: [] }] });
  await later(380);
  want('and still is once the list is wired', parts(), ['src']);

  /* A yes or no field: the designer's own word when it is yes, nothing when it
     is no. "TRUE" and "FALSE" were on air in a group table (24 December). */
  let drawnRow = null;
  const yesNo = await run(source, { page: () => {
    const tag_ = el('script', { id: 'vent-overlay-runtime', 'data-feed': '/feed/', 'data-every': '0',
      'data-bindings': JSON.stringify([
        { selector: '#list', kind: 'repeat', field: 'standings', limit: 3, row_fields: [
          { selector: 'b', kind: 'text', field: 'name' }, { selector: 'i', kind: 'text', field: 'qualified' }] },
        { selector: '#third', kind: 'text', field: 'match.is_third_place' },
        { selector: '#not', kind: 'text', field: 'match.is_final' }]) });
    const says = (tag, attrs, words) => { const node = el(tag, attrs, []); node.textContent = words; return node; };
    const row = () => el('div', { class: 'rw' }, [says('b', {}, 'Sample'), says('i', {}, 'QUALIFIED'), says('u', {}, '0')]);
    const list = [row(), row(), row()];
    drawnRow = list[0];
    const body = el('body', {}, [tag_, el('div', { id: 'list' }, list),
      says('p', { id: 'third' }, 'BRONZE MATCH'), says('p', { id: 'not' }, 'GRAND FINAL')]);
    return { html: el('html', {}, [body]), body };
  } });
  const cells = (n) => yesNo.body.find('list').children.map((r) => r.children[n].textContent);
  want('a yes or no in a row is the design\'s word or nothing', cells(1), ['QUALIFIED', '']);
  want('and outside a list too', [yesNo.body.find('third').textContent, yesNo.body.find('not').textContent],
    ['BRONZE MATCH', '']);

  /* The design's script counts its numbers up from 0 on the row it drew. A part
     nobody connected ends where the design ends, not where the copy was made. */
  drawnRow.children[2].textContent = '3';
  await later(900);
  want('a part left alone follows the design to its last number', cells(2), ['3', '3']);
  /* And its word may only be written once the page has its data. */
  drawnRow.children[1].textContent = 'THROUGH';
  await later(1900);
  want('the word is the one the design ends with', cells(1), ['THROUGH', '']);

  /* Unrelated writes on the page cost the wiring nothing. */
  const ticking = await run(source, { page: () => {
    const p = scripted();
    p.html.find('vent-overlay-runtime').attrs['data-bindings'] = WIRED;
    p.body.appendChild(el('span', { id: 'tick' }));
    return p;
  } });
  for (let i = 0; i < 100; i += 1) {
    ticking.body.find('tick').textContent = String(i);
    await Promise.resolve();
    await Promise.resolve();
  }
  ticking.body.find('hn').textContent = 'designer';
  await settle();
  want('a ticker elsewhere does not delay a wired value', ticking.body.find('hn').textContent, 'Pinned Home');
  for (let i = 0; i < 100; i += 1) {
    ticking.body.find('hn').textContent = 'Pinned Home';
    await Promise.resolve();
    await Promise.resolve();
  }
  ticking.body.find('hn').textContent = 'designer';
  await settle();
  want('nor does a script writing what the wiring already says',
    ticking.body.find('hn').textContent, 'Pinned Home');

  /* 6. The same selector as the static read, on one shared document. */
  const expected = JSON.parse(fs.readFileSync(path.join(HERE, 'fixtures', 'overlay-selectors.json'), 'utf8'));
  const markup = fs.readFileSync(path.join(HERE, 'fixtures', 'overlay-selectors.html'), 'utf8');
  const same = await run(source, { page: () => parse(markup), framed: true });
  await later(30);
  const shape = (e) => [e.selector, e.kind, Boolean(e.empty)].concat(e.kind === 'repeat'
    ? [e.rows, (e.row_fields || []).map((f) => [f.selector, f.kind, Boolean(f.empty)])] : []);
  want('the drawn page names elements as the static read does',
    (lastOf(same, 'vent-elements')?.elements || []).map(shape), expected.map(shape));

  const theirs = await run(source, { framed: true, page: () => {
    const p = scripted();
    p.body.appendChild(el('img', { id: 'vent-logo' }));
    return p;
  } });
  await later(30);
  want("a design's own id that starts `vent-` is still listed",
    Boolean(lastOf(theirs, 'vent-elements')?.elements.some((e) => e.selector === '#vent-logo')), true);

  return failures;
}

// A parser for the well formed fixture only: every tag closed, or void.
function parse(markup) {
  const VOID = ['meta', 'img', 'br', 'input', 'link', 'hr'];
  const root = el('#root');
  let at = root;
  const tokens = markup.replace(/<!doctype[^>]*>/i, '').match(/<[^>]+>|[^<]+/g);
  tokens.forEach((token) => {
    if (token[0] !== '<') {
      if (token.trim()) at._text += (at._text ? ' ' : '') + token.trim();
      return;
    }
    if (token[1] === '/') {
      if (token === '</table>' && at.tagName === 'TBODY') at = at.parentElement;
      at = at.parentElement;
      return;
    }
    const tag = /^<([a-z0-9]+)/i.exec(token)[1];
    const attrs = {};
    token.slice(tag.length + 1).replace(/([a-z-]+)="([^"]*)"/gi, (m, k, v) => { attrs[k] = v; return m; });
    // As a browser does: a row straight inside a table gets its tbody.
    if (tag === 'tr' && at.tagName === 'TABLE') at = at.appendChild(el('tbody'));
    const node = at.appendChild(el(tag, attrs));
    if (!VOID.includes(tag)) at = node;
  });
  const html = root.children[0];
  html.parentElement = null;
  const body = html.children.find((c) => c.tagName === 'BODY');
  body.appendChild(el('script', { id: 'vent-overlay-runtime', 'data-feed': '/feed/', 'data-every': '0' }));
  return { html, body };
}

/* What heads each part of a list's row, found by where things are drawn, and
   an organiser's own words in a box. */
async function checkColumns(source) {
  const failures = [];
  const want = (label, actual, expected) => {
    if (JSON.stringify(actual) !== JSON.stringify(expected)) {
      failures.push(`${label}\n      wanted ${JSON.stringify(expected)}\n      got    ${JSON.stringify(actual)}`);
    }
  };
  const at = (node, left, top, width, height = 20) => { node.rect = [left, top, width, height]; return node; };
  const says = (tag, attrs, words, box) => {
    const node = at(el(tag, attrs), ...box);
    node._text = words;
    return node;
  };
  // Columns: place, picture, name, P, W.
  const COLS = [[0, 40], [40, 40], [80, 200], [280, 40], [320, 40]];
  const cells = (y) => [
    says('b', { class: 'pos' }, '1', [COLS[0][0], y, 40]),
    at(el('img', { class: 'face' }), 40, y, 40),
    says('span', { class: 'nm' }, 'SAMPLE', [80, y, 200]),
    says('i', { class: 'x' }, '3', [280, y, 40]),
    says('u', { class: 'y' }, '3', [320, y, 40]),
  ];
  const rows = (top) => [0, 1, 2].map((i) => at(el('div', { class: 'rw' }, cells(top + 30 * i)),
    0, top + 30 * i, 360));
  const head = (y, words) => at(el('div', { class: 'colh' }, words.map(([text, x, w]) =>
    says('span', {}, text, [x, y, w]))), 0, y, 360);
  const HEADS = [['#', 10, 20], ['TEAM', 90, 60], ['P', 290, 20], ['W', 330, 20]];
  const build = (kids, wiring) => () => {
    const attrs = { id: 'vent-overlay-runtime', 'data-feed': '/feed/', 'data-every': '0' };
    if (wiring) attrs['data-bindings'] = JSON.stringify(wiring);
    const body = el('body', {}, [el('script', attrs), ...kids()]);
    return { html: el('html', {}, [body]), body };
  };
  const headingsOf = async (page, extra = {}) => {
    const run_ = await run(source, { page, framed: true, ...extra });
    await later(400);
    const list = (lastOf(run_, 'vent-elements')?.elements || []).find((e) => e.selector === '#tbl');
    return (list?.row_fields || []).map((f) => f.heading);
  };
  const EXPECTED = ['#', '', 'TEAM', 'P', 'W'];
  const inside = () => [at(el('div', { id: 'tbl' }, [head(100, HEADS), ...rows(130)]), 0, 100, 360, 120)];
  want('a head row inside the list heads each part', await headingsOf(build(inside)), EXPECTED);
  const outside = () => [at(el('div', { id: 'card' }, [
    says('h2', {}, 'GROUP A', [80, 40, 100]), head(100, HEADS),
    at(el('div', { id: 'tbl' }, rows(130)), 0, 130, 360, 90)]), 0, 40, 360, 200)];
  want('a head row beside the list heads each part, and the title above it does not',
    await headingsOf(build(outside)), EXPECTED);
  want('a list with no head row says nothing',
    await headingsOf(build(() => [at(el('div', { id: 'tbl' }, rows(130)), 0, 130, 360, 90)])),
    ['', '', '', '', '']);
  const two = () => [at(el('div', { id: 'tbl' }, [
    head(100, [['A', 270, 20], ['B', 310, 20], ['#', 10, 20]]), ...rows(130)]), 0, 100, 360, 120)];
  want('two heads equally near a part head nothing', (await headingsOf(build(two)))[3], '');
  // A highlight drawn across the whole row lies under every head and owns none of them.
  const swept = () => [at(el('div', { id: 'tbl' }, [head(100, HEADS), ...[0, 1, 2].map((i) =>
    at(el('div', { class: 'rw' }, [...cells(130 + 30 * i), says('s', { class: 'hl' }, 'x', [0, 130 + 30 * i, 360])]),
      0, 130 + 30 * i, 360))]), 0, 100, 360, 120)];
  want('a band across the row takes no head', await headingsOf(build(swept)), [...EXPECTED, '']);
  const stacked = () => [at(el('div', { id: 'both' }, [
    at(el('div', { class: 'grp' }, [at(el('div', { id: 'up' }, rows(30)), 0, 30, 360, 90)]), 0, 30, 360, 90),
    at(el('div', { class: 'grp' }, [at(el('div', { id: 'tbl' }, rows(150)), 0, 150, 360, 90)]), 0, 150, 360, 90),
  ]), 0, 30, 360, 210)];
  want("another table's rows are no head", await headingsOf(build(stacked)), ['', '', '', '', '']);
  const wired = [{ selector: '#tbl', kind: 'repeat', field: 'standings', limit: 3,
    row_fields: [{ selector: 'span', kind: 'text', field: 'name' }] }];
  want('a wired list still reports them', await headingsOf(build(inside, wired)), EXPECTED);
  want('and one with its head beside it', await headingsOf(build(outside, wired)), EXPECTED);
  const table = () => {
    const th = (text, x) => says('th', {}, text, [x, 100, 40]);
    const td = (text, x, y) => says('td', {}, text, [x, y, 40]);
    const tr = (i) => at(el('tr', {}, [td('x', 0, 130 + 30 * i), td('3', 200, 130 + 30 * i),
      td('1', 240, 130 + 30 * i)]), 0, 130 + 30 * i, 280);
    // The heads are drawn nowhere near their columns: the column index wins.
    return [at(el('table', {}, [
      at(el('thead', {}, [el('tr', {}, [th('TEAM', 400), th('P', 440), th('W', 480)])]), 0, 100, 280),
      at(el('tbody', { id: 'tbl' }, [tr(0), tr(1), tr(2)]), 0, 130, 280, 90)]), 0, 100, 280, 120)];
  };
  want('a th in the same column wins', await headingsOf(build(table)), ['TEAM', 'P', 'W']);
  const plain = await run(source, { page: build(inside), framed: true });
  await later(400);
  const part = (lastOf(plain, 'vent-elements')?.elements.find((e) => e.selector === '#tbl')?.row_fields || [])[0];
  want('a part carries its classes for the suggestion', part?.classes, ['pos']);

  /* Own words: typed by the organiser, drawn as characters, held, previewed. */
  const own = (words) => [{ selector: '#hn', kind: 'text', field: 'own.words', words }];
  const spoken = await run(source, { page: () => {
    const p = scripted();
    p.html.find('vent-overlay-runtime').attrs['data-bindings'] = JSON.stringify(own('<b>Ada</b> & Co'));
    return p;
  }, framed: true });
  await later(20);
  want('own words are drawn as the characters typed', spoken.body.find('hn').textContent, '<b>Ada</b> & Co');
  want('and never as markup', spoken.body.find('hn').children.length, 0);
  spoken.body.find('hn').textContent = 'designer';
  await settle();
  want('and hold against the page', spoken.body.find('hn').textContent, '<b>Ada</b> & Co');
  await spoken.post({ type: 'vent-bindings', bindings: own('Bola') });
  want('and follow the typing in the preview', spoken.body.find('hn').textContent, 'Bola');
  return failures;
}

/* Looks and kit (inbox 725, package L2): what an organiser changed on an
   overlay and what the whole show wears, applied beside the file, and what a
   design looks like, told to the looks screen. */
const RED = 'rgb(237, 28, 36)';
const GREEN = '#00AA00';
const BLUE = '#0000FF';
const FONTS_FROM_STATE = [{ key: 'asset:12', family: 'Show Head', url: '/media/studio/head.woff2' },
  { key: 'monument', family: 'Vent Monument', url: '/fonts/m.otf' }];
const kitOf = (colours = {}, fonts = {}) => ({
  colours: Object.entries(colours).map(([key, value]) => ({ key, name: key, value })),
  fonts: Object.entries(fonts).map(([key, value]) => ({ key, name: key, value })),
  logos: {},
});

const rule = (selectorText, text) => ({ type: 1, selectorText, style: declaration(text, () => {}) });
function sheets() {
  const face = { type: 5, style: declaration('font-family: "Anton"; src: url("data:font/woff2;base64,QQ==")', () => {}) };
  const frames = { type: 7, cssRules: [{ type: 8, keyText: 'from',
    style: declaration('background-color: #ed1c24', () => {}) }] };
  const main = { cssRules: [
    rule('.bar', `color: ${RED}; box-shadow: 0 2px 4px rgba(237, 28, 36, 0.5); outline-color: #ED1C2480`),
    rule('.short', 'color: #fff; border-top-color: #000a'),
    rule('.kit', 'color: var(--kit-primary, #ED1C24); font-family: var(--kit-font-primary, "Anton"), sans-serif'),
    rule('.nm', 'font-family: Anton, sans-serif; font: 700 40px "Anton", serif; color: #111111'),
    rule('.odd', 'content: "#ED1C24"; background-image: url("a.svg#ed1c24"); --accent: #ed1c24'),
    rule('.hid', 'color: #123456'),
    face, frames,
    { type: 4, cssRules: [rule('.wide', 'color: #ed1c24')] },
  ] };
  const foreign = {};
  Object.defineProperty(foreign, 'cssRules', { get() { throw new Error('SecurityError'); } });
  return [foreign, main];
}
const ruleText = (list) => {
  const out = [];
  const walk = (rules) => rules.forEach((r) => {
    if (r.cssRules) walk(r.cssRules); else out.push(r.style.cssText);
  });
  walk(list[1].cssRules);
  return out.join('\n');
};

function looksPage(attrs = {}) {
  return () => {
    const runtime = el('script', { id: 'vent-overlay-runtime', 'data-feed': '/feed/', 'data-every': '0',
      'data-state': '/overlay/x/state/', ...attrs });
    const words = (tag, a, text, box) => {
      const node = el(tag, a);
      node._text = text;
      node.rect = box || [0, 0, 100, 40];
      return node;
    };
    const rows = ['a', 'b', 'c'].map((v) => el('div', { class: 'rw' }, [
      words('b', { class: 'nm' }, v, [0, 0, 80, 20]), words('i', { class: 'pts' }, '1', [90, 0, 20, 20])]));
    const sides = ['home', 'away'].map((v) => el('div', { class: 'side' }, [words('b', { class: 'snm' }, v)]));
    const head = words('h1', { id: 'head', class: 'kit' }, 'Cup', [800, 100, 300, 60]);
    const body = el('body', {}, [runtime,
      el('div', { id: 'bar', class: 'bar', style: 'background: #ED1C24; width: 100px; border-color: rgba(237,28,36,.25)' }),
      head,
      words('span', { id: 'name', class: 'nm' }, 'Name', [100, 200, 120, 40]),
      el('svg', { id: 'art' }, [el('path', { fill: '#ED1C24', stroke: '#fff' }), el('path', { fill: 'none' })]),
      el('div', { id: 'list' }, rows),
      el('div', { id: 'sides' }, sides),
      el('img', { id: 'pic', src: 'own.png' }),
      words('p', { id: 'ghost', class: 'hid', style: 'display: none' }, 'gone'),
      words('em', { id: 'root-var' }, 'x'),
    ]);
    head.look = { color: RED, fontFamily: '"Anton", sans-serif', fontSize: '64px', fontWeight: '800', textAlign: 'center' };
    return { html: el('html', {}, [el('head'), body]), body };
  };
}
const FEED_PICS = { ...FEED, assets: [{ id: 7, name: 'face', kind: 'image', url: '/media/studio/seven.png' }] };

const rootVar = (p, name) => p.html.style.getPropertyValue(name);
const styleOf = (p, id, prop) => p.body.find(id).style.getPropertyValue(prop);
const byClass = (p, cls) => p.body.descendants().filter((n) => n.classes().includes(cls));
/* Every style and painted attribute on the page, for "nothing was touched". */
const snapshot = (p) => [p.html].concat(p.html.descendants())
  .filter((n) => n.id !== 'vent-overlay-fonts') /* the one font writer's own */
  .map((n) => `${n.localName}|${String(n.getAttribute('style')).replace(/;$/, '')}|${n.getAttribute('fill')}|${n.getAttribute('stroke')}|${n.getAttribute('src')}`)
  .join('\n');
const pollState = async (p) => {
  p.seen.timers.filter((t) => t.every === 2000).forEach((t) => t.fn());
  await settle();
};
const send = async (p, looks, kit = null, extra = {}) => p.post({ type: 'vent-looks', looks, ...(kit ? { kit } : {}), ...extra });

async function checkLooks(source) {
  const failures = [];
  const want = (label, actual, expected) => {
    const a = JSON.stringify(actual);
    const b = JSON.stringify(expected);
    if (a !== b) failures.push(`${label}\n      wanted ${b}\n      got    ${a}`);
  };

  /* 1. The kit is on the root before the first paint; state updates it live. */
  const attrs = {
    'data-kit': JSON.stringify(kitOf({ primary: '#111111', secondary: '#222222', colour_4: '#444444' },
      { font_primary: 'clash' })),
    'data-looks': JSON.stringify({ pieces: {}, swap: { colours: {} }, kit: { secondary: GREEN } }),
  };
  const early = await run(source, { page: looksPage(attrs), loading: true });
  want('kit colours are set on the root while the file is still being read',
    [rootVar(early, '--kit-primary'), rootVar(early, '--kit-colour-4')], ['#111111', '#444444']);
  want('the overlay\'s own kit value beats the kit\'s', rootVar(early, '--kit-secondary'), GREEN);
  want('a built in font is named', /Vent Clash/.test(rootVar(early, '--kit-font-primary')), true);

  const live = await run(source, { page: looksPage(attrs), sheets: sheets(), state: { looks_stamp: 's1',
    looks: { pieces: {}, swap: {}, kit: {} }, kit: kitOf({ primary: '#111111' }, { font_primary: 'asset:12' }),
    fonts: FONTS_FROM_STATE } });
  await later(20);
  want('the state is asked for with the stamp held',
    live.seen.urls.filter((u) => u.includes('/state/')).map((u) => u.split('?')[1]), ['looks=-']);
  want('an asset font names its family', rootVar(live, '--kit-font-primary'), '"Show Head"');
  const faces = () => (live.html.find('vent-overlay-fonts') || { textContent: '' }).textContent;
  want('and is declared through the one font writer',
    /font-family:'Show Head';src:url\('\/media\/studio\/head.woff2'\) format\('woff2'\)/.test(faces()), true);
  want('a face in one file answers every weight, so bold is never faked',
    /font-family:'Show Head';[^}]*font-weight:100 900;/.test(faces()), true);
  const weighed = await run(source, { page: looksPage(attrs), state: { looks_stamp: 'w',
    looks: { pieces: {}, swap: {}, kit: {} }, kit: kitOf(), fonts: [
      { key: 'asset:13', family: 'Given', url: '/g.woff2', weight: '700' },
      { key: 'asset:14', family: 'Twice', url: '/r.woff2' }, { key: 'asset:15', family: 'Twice', url: '/b.woff2' }] } });
  await later(20);
  const written_ = weighed.html.find('vent-overlay-fonts').textContent.split('\n');
  want('a weight that is given stays, and a family in two files is left alone',
    written_.map((line) => (/font-weight:([^;]+);/.exec(line) || [0, ''])[1]), ['700', '', '']);
  const studio = { ...FEED, fonts: [{ slot: 'hero', url: '/h.woff2', format: 'woff2' }] };
  const asBefore = "@font-face{font-family:'hero';src:url('/h.woff2') format('woff2');font-display:swap;}";
  const studioOnly = await run(source, { feed: studio, page: wordsPage() });
  want('no looks and no kit: a studio font is declared byte for byte as it always was',
    studioOnly.html.find('vent-overlay-fonts')?.textContent, asBefore);
  const beside = await run(source, { feed: studio, page: looksPage(attrs), state: { looks_stamp: 'b',
    looks: { pieces: {}, swap: {}, kit: {} }, kit: kitOf(), fonts: FONTS_FROM_STATE } });
  await later(20);
  const both_ = beside.html.find('vent-overlay-fonts').textContent.split('\n');
  want('beside the kit\'s fonts the studio\'s is still as before, and theirs answer every weight',
    [both_[0], both_.slice(1).map((line) => /font-weight:100 900;/.test(line))], [asBefore, [true, true]]);
  const node = live.body.find('head');
  live.seen.state = { looks_stamp: 's2', looks: { pieces: { '#head': { size: 90 } } },
    kit: kitOf({ primary: '#333333' }, { font_primary: 'monument' }), fonts: FONTS_FROM_STATE };
  await pollState(live);
  want('the next ask carries the stamp',
    live.seen.urls.filter((u) => u.includes('/state/')).pop().split('?')[1], 'looks=s1');
  want('new looks are applied live', [rootVar(live, '--kit-primary'), styleOf(live, 'head', 'font-size'),
    rootVar(live, '--kit-font-primary')], ['#333333', '90px', '"Vent Monument"']);
  want('with no reload, no replay and no node rebuilt',
    [live.seen.reloads, live.seen.replays, live.body.find('head') === node], [0, 0, true]);

  /* 2 and 3. swap, then kit variables, then pieces; from the original. */
  const rules = sheets();
  const page = await run(source, { page: looksPage(), sheets: rules, framed: true, feed: FEED_PICS });
  const before = ruleText(rules);
  const inlineBefore = snapshot(page);
  const swap = { colours: { '#ed1c24': GREEN, '#ffffff': BLUE, '#000000': 'kit:primary', '#123456': 'kit:secondary' },
    fonts: { anton: 'asset:12' } };
  await send(page, { swap }, kitOf({ primary: '#010203' }), { fonts: FONTS_FROM_STATE });
  const text = ruleText(rules);
  want('rgb() and rgba() are swapped, alpha kept', /color: #00AA00; box-shadow: 0 2px 4px rgba\(0, 170, 0, 0\.5\)/.test(text), true);
  want('#rrggbbaa keeps its alpha', /outline-color: rgba\(0, 170, 0, 0\.502\)/.test(text), true);
  want('#rgb and #rgba are swapped, a kit colour as it is now', /\.?color: #0000FF; border-top-color: rgba\(1, 2, 3, 0\.667\)/.test(text), true);
  want('a swap onto an empty kit colour leaves the designer\'s', /color: #123456/.test(text), true);
  want('keyframes and nested rules are swapped', (text.match(/#00AA00(?=;)/g) || []).length >= 3, true);
  want('a custom property too', /--accent: #00AA00/.test(text), true);
  want('strings and urls are never rewritten', /content: "#ED1C24"; background-image: url\("a\.svg#ed1c24"\)/.test(text), true);
  want('a font face is never renamed', /font-family: "Anton"; src/.test(text), true);
  want('font-family and the font shorthand are swapped, fallbacks of var() too',
    [/font-family: "Show Head", sans-serif; font: 700 40px "Show Head", serif/.test(text),
      /font-family: var\(--kit-font-primary, "Show Head"\), sans-serif/.test(text)], [true, true]);
  want('inline styles are swapped', [styleOf(page, 'bar', 'background'), styleOf(page, 'bar', 'border-color')],
    ['#00AA00', 'rgba(0, 170, 0, 0.25)']);
  const paths = page.body.find('art').children;
  want('svg fill and stroke attributes are swapped',
    [paths[0].getAttribute('fill'), paths[0].getAttribute('stroke'), paths[1].getAttribute('fill')],
    [GREEN, BLUE, 'none']);
  await send(page, { swap: { colours: { '#ed1c24': BLUE } } });
  want('changed twice, it comes from the original: no drift',
    [styleOf(page, 'bar', 'background'), paths[0].getAttribute('fill'), /#00AA00/.test(ruleText(rules))],
    [BLUE, BLUE, false]);
  await send(page, {}, kitOf());
  want('cleared, the rules are the designer\'s own again', ruleText(rules), before);
  want('and so is every style and attribute', snapshot(page), inlineBefore);

  await send(page, { swap: { colours: { '#ed1c24': GREEN } }, kit: { primary: BLUE },
    pieces: { '#bar': { fill: '#999999' } } }, kitOf({ primary: '#111111' }));
  want('a piece beats a swap on the same element', styleOf(page, 'bar', 'background-color'), '#999999');
  want('the overlay\'s kit beats the show\'s', rootVar(page, '--kit-primary'), BLUE);
  want('a swap rewrites the fallback and the variable stays over it',
    /color: var\(--kit-primary, #00AA00\)/.test(ruleText(rules)), true);

  /* 4. Pieces. */
  const feed = JSON.parse(JSON.stringify(FEED_PICS));
  const p = await run(source, { page: looksPage(), framed: true, feed });
  const clean = snapshot(p);
  const all = { colour: '#AABBCC', fill: 'kit:primary', font: 'asset:12', size: 72, weight: 900,
    align: 'right', dx: 12, dy: -8, scale: 1.5 };
  await send(p, { pieces: { '#name': all, '#pic': { picture: '7', fit: 'contain' } } },
    kitOf({ primary: '#112233' }), { fonts: FONTS_FROM_STATE });
  const name = p.body.find('name');
  want('every piece property', ['color', 'background-color', 'font-family', 'font-size', 'font-weight',
    'text-align', 'translate', 'scale'].map((k) => name.style.getPropertyValue(k)),
  ['#AABBCC', 'var(--kit-primary)', '"Show Head"', '72px', '900', 'right', '12px -8px', '1.5']);
  want('moving never uses transform', name.style.getPropertyValue('transform'), '');
  want('a picture is the studio asset by its id', [styleOf(p, 'pic', 'object-fit'),
    p.body.find('pic').getAttribute('src')], ['contain', '/media/studio/seven.png']);
  const swapped = p.body.find('pic');
  swapped.listeners.error.forEach((fn) => fn());
  want('a swapped picture that does not load is the design\'s own, never a broken box', swapped.getAttribute('src'), 'own.png');
  const again = probesOf(p, '/media/studio/seven.png');
  runSeconds(p, 10);
  again().forEach((el) => el.listeners.load.forEach((fn) => fn()));
  want('and is drawn once it arrives', swapped.getAttribute('src'), '/media/studio/seven.png');
  await send(p, { pieces: { '#name': { colour: '#AABBCC', hidden: true } } });
  want('a removed key gives the designer\'s value back',
    [styleOf(p, 'name', 'font-size'), styleOf(p, 'name', 'translate'), styleOf(p, 'name', 'visibility'),
      p.body.find('pic').getAttribute('src')], ['', '', 'hidden', 'own.png']);
  await send(p, { pieces: {} }, kitOf());
  want('and with none left the page is as it was', snapshot(p), clean);
  await send(p, { pieces: { '#name': { size: 'huge', dx: 99999, colour: 'red', weight: 5 },
    'body } x{': { size: 20 } } });
  want('values that are not what they claim are not written', snapshot(p), clean);

  await send(p, { pieces: { '#list > div:nth-of-type(1) > b': { colour: '#ABCDEF' },
    '#sides > div:nth-of-type(1) > b': { colour: '#FEDCBA' } } });
  want('a piece in a repeated row is every row\'s', byClass(p, 'nm').filter((n) => n.localName === 'b')
    .map((n) => n.style.color), ['#ABCDEF', '#ABCDEF', '#ABCDEF']);
  want('two sides are not a list', byClass(p, 'snm').map((n) => n.style.color), ['#FEDCBA', '']);
  const added = p.body.find('list').appendChild(el('div', { class: 'rw' }, [el('b', { class: 'nm' }), el('i', { class: 'pts' })]));
  await settle();
  want('a row added later wears it too', added.children[0].style.color, '#ABCDEF');
  name.setAttribute('style', '');
  await send(p, { pieces: { '#name': { colour: '#123123' } } });
  name.setAttribute('style', 'color: #000001; width: 9px');
  await settle();
  want('an element the page\'s script rewrites keeps its look',
    [name.style.color, name.style.width], ['#123123', '9px']);
  await send(p, { pieces: {} });
  want('and cleared, holds what the script wrote', name.style.color, '#000001');

  const inlineSpan = await run(source, { page: () => {
    const made = looksPage()();
    made.body.find('name').look = { display: 'inline', translate: '-50% 0px' };
    return made;
  }, framed: true });
  await send(inlineSpan, { pieces: { '#name': { dx: 5 } } });
  want('an inline text can be moved, over the design\'s own translate',
    [styleOf(inlineSpan, 'name', 'display'), styleOf(inlineSpan, 'name', 'translate')],
    ['inline-block', 'calc(-50% + 5px) 0px']);
  /* A wired list is copied clean, and a marked one too. */
  const wiredRows = JSON.stringify([{ selector: '#list', kind: 'repeat', field: 'standings', limit: 3,
    row_fields: [{ selector: 'b', kind: 'text', field: 'name' }] }]);
  const wired = await run(source, { page: looksPage({ 'data-bindings': wiredRows,
    'data-looks': JSON.stringify({ pieces: { '#list > div:nth-of-type(1) > b': { colour: '#ABCDEF' } } }) }),
  framed: true, loading: false });
  await later(20);
  const cells = () => wired.body.find('list').children.map((r) => r.children[0]);
  want('a wired list is filled and wears the look', [cells().map((c) => c.textContent), cells().map((c) => c.style.color)],
    [['Test Alpha', 'Test Bravo'], ['#ABCDEF', '#ABCDEF']]);
  await send(wired, { pieces: {} });
  want('and cleared, no row keeps it', cells().map((c) => c.style.color), ['', '']);
  const marked = await run(source, { framed: true, page: () => {
    const made = looksPage({ 'data-looks': JSON.stringify({ pieces: {
      '#list > div:nth-of-type(1) > b': { colour: '#ABCDEF' } } }) })();
    made.body.find('list').attrs['data-vent-repeat'] = 'standings';
    return made;
  } });
  await later(20);
  const rows = () => marked.body.find('list').children.map((r) => r.children[0].style.color);
  want('a marked list wears it on every row', rows(), ['#ABCDEF', '#ABCDEF']);
  await send(marked, { pieces: {} });
  want('and its template was copied clean', rows(), ['', '']);

  /* A shorthand holding var() comes back whole when the piece is cleared. */
  const short = await run(source, { framed: true, page: () => {
    const made = looksPage()();
    made.body.find('name').style.cssText = 'background: var(--a) no-repeat; font: 700 40px var(--f); width: 9px';
    return made;
  } });
  const sn = short.body.find('name');
  const own = sn.style.cssText;
  await send(short, { pieces: { '#name': { fill: '#0000FF', size: 90 } } });
  await send(short, { pieces: { '#name': { size: 90 } } });
  want('one of two pieces cleared, the other shorthand is whole again',
    [sn.style.getPropertyValue('background'), sn.style.getPropertyValue('font-size')], ['var(--a) no-repeat', '90px']);
  await send(short, { pieces: {} });
  want('a shorthand holding var() is given back as it was', sn.style.cssText, own);
  await send(short, { pieces: { '#name': { fill: '#0000FF', font: 'asset:12' } } }, null, { fonts: FONTS_FROM_STATE });
  sn.style.width = '20px';
  await settle();
  await send(short, { pieces: {} });
  want('and what the script wrote meanwhile is kept', [sn.style.getPropertyValue('background'),
    sn.style.getPropertyValue('font'), sn.style.getPropertyValue('width')],
  ['var(--a) no-repeat', '700 40px var(--f)', '20px']);

  /* A built in font the file may not carry keeps something behind it. */
  const facedRules = [{ cssRules: [rule('.nm', 'font-family: Anton, serif')] }];
  const faced = await run(source, { framed: true, sheets: facedRules,
    page: () => {
      const made = looksPage()();
      made.body.find('name').look = { fontFamily: 'Georgia', display: 'block' };
      return made;
    } });
  const family = () => styleOf(faced, 'name', 'font-family');
  const PIXEL = '"Vent Pixel", "VentOverlayPixel", "Silkscreen"';
  await send(faced, { pieces: { '#name': { font: 'pixel' } } });
  want('a built in font on a piece falls back to the design\'s own', family(), PIXEL + ', Georgia, sans-serif');
  await send(faced, { pieces: { '#name': { font: 'kit:font_primary' } } }, kitOf({}, { font_primary: 'pixel' }));
  want('and through the kit', family(), 'var(--kit-font-primary), Georgia, sans-serif');
  await send(faced, { swap: { fonts: { anton: 'pixel' } } }, kitOf());
  want('a swap to a built in font keeps the designer\'s list behind it',
    facedRules[0].cssRules[0].style.cssText, 'font-family: ' + PIXEL + ', Anton, serif;');

  /* Colours and fonts held in the design's own variables. */
  const held = [{ cssRules: [
    rule(':root', '--red: #ab1234; --deep: var(--red); --face: "Bebas", serif; --loop: var(--loop)'),
    rule('.v', 'color: var(--deep); background: var(--gone, #00ff00); font-family: var(--face); border-top-color: var(--loop)'),
  ] }];
  const vars = await run(source, { framed: true, sheets: held, page: () => {
    const made = looksPage()();
    const s = el('span', { class: 'v' });
    s._text = 'x';
    made.body.appendChild(s);
    return made;
  } });
  await later(400);
  const found = lastOf(vars, 'vent-elements')?.palette || { colours: [], fonts: [] };
  want('the palette follows the design\'s variables, fallbacks too',
    ['#ab1234', '#00ff00'].map((c) => found.colours.some((row) => row.value === c)), [true, true]);
  want('and names the font behind one, not the var()',
    [found.fonts.some((f) => f.name === 'bebas'), found.fonts.some((f) => /var\(/.test(f.name))], [true, false]);

  /* 5. The report, framed only. */
  const look = await run(source, { page: looksPage(), framed: true, sheets: sheets() });
  await send(look, {}, kitOf({ primary: '#111111' }));
  await later(400);
  const report = lastOf(look, 'vent-elements');
  const entry = (sel) => (report?.elements || []).find((e) => e.selector === sel);
  want('each element says how it looks', entry('#head')?.look, { colour: 'kit:primary', fill: '',
    font: 'kit:font_primary', size: 64, weight: 800, align: 'center', box: [800, 100, 300, 60] });
  want('a part of a row says how it looks and what names it',
    (entry('#list')?.row_fields || []).map((f) => [f.piece, typeof f.look?.colour]),
    [['#list > div:nth-of-type(1) > b', 'string'], ['#list > div:nth-of-type(1) > i', 'string']]);
  const palette = report?.palette || { colours: [], fonts: [] };
  const colours = palette.colours.map((c) => c.value);
  want('the palette holds the file\'s colours, the kit by name, nothing hidden or see through',
    [colours.includes('#ed1c24'), colours.includes('#111111'), colours.includes('kit:primary'),
      colours.includes('#123456'), colours.some((c) => /^rgba\(0, 0, 0, 0/.test(c))], [true, true, true, false, false]);
  want('most used first', palette.colours.every((c, i, list) => !i || list[i - 1].count >= c.count), true);
  want('fonts by the name the file writes', palette.fonts.map((f) => f.name).filter((n) => /anton|kit:/.test(n)).sort(),
    ['anton', 'kit:font_primary']);
  await send(look, { swap: { colours: { '#ed1c24': GREEN }, fonts: { anton: 'asset:12' } } }, null,
    { fonts: FONTS_FROM_STATE });
  await later(400);
  const after = lastOf(look, 'vent-elements')?.palette;
  want('after a swap it still names the file\'s own, so the next change finds it',
    [after?.colours.some((c) => c.value === '#ed1c24'), after?.colours.some((c) => c.value === '#00aa00'),
      after?.fonts.some((f) => f.name === 'anton')], [true, false, true]);
  const many = await run(source, { framed: true, page: () => {
    const made = looksPage()();
    for (let i = 0; i < 40; i += 1) {
      const s = el('span', { style: `color: #0000${(i + 16).toString(16)}; font-family: F${i}` });
      s._text = 'x';
      made.body.appendChild(s);
    }
    return made;
  } });
  await later(400);
  want('at most 24 colours and 12 fonts', [lastOf(many, 'vent-elements')?.palette?.colours.length,
    lastOf(many, 'vent-elements')?.palette?.fonts.length], [24, 12]);
  const obs = await run(source, { page: looksPage({ 'data-looks': JSON.stringify({ pieces: { '#name': { size: 50 } } }) }) });
  await later(400);
  want('an unframed page wears its looks and reports nothing',
    [styleOf(obs, 'name', 'font-size'), obs.seen.sent.length], ['50px', 0]);

  /* 6. Drag, arrows, snap lines. */
  const drag = await run(source, { page: looksPage(), framed: true });
  const moved = () => drag.seen.sent.filter((m) => m.type === 'vent-moved');
  const guides = (pg) => pg.html.children.filter((c) => /^guide/.test(c.getAttribute('data-vent-own') || '')
    && c.style.display !== 'none').map((c) => c.getAttribute('data-vent-own'));
  const el_ = drag.body.find('name');
  await later(20);
  await send(drag, {}, null, { edit: true });
  await drag.press(el_, 'click', [110, 210]);
  want('a press without moving chooses, as before', [lastOf(drag, 'vent-picked')?.selector, moved().length], ['#name', 0]);
  /* The way a hand presses the chosen piece: down, a pixel of shake, up. */
  const chosen = () => drag.seen.sent.filter((m) => m.type === 'vent-picked').length;
  const chosenBefore = chosen();
  await drag.press(el_, 'pointerdown', [110, 210]);
  await drag.press(el_, 'pointermove', [111, 211]);
  await drag.press(el_, 'pointerup', [111, 211]);
  await drag.press(el_, 'click', [111, 211]);
  want('pressing the chosen piece without moving moves nothing and chooses again', [moved().length, chosen() - chosenBefore], [0, 1]);
  await drag.press(el_, 'pointerdown', [110, 210]);
  await drag.press(el_, 'pointermove', [150, 240]);
  want('dragging the chosen piece moves it and says so', [moved().pop(), styleOf(drag, 'name', 'translate')],
    [{ type: 'vent-moved', selector: '#name', dx: 40, dy: 30 }, '40px 30px']);
  await drag.press(el_, 'pointerup', [150, 240]);
  const picks = drag.seen.sent.filter((m) => m.type === 'vent-picked').length;
  await drag.press(drag.body.find('head'), 'click', [810, 110]);
  want('the click that ends a drag chooses nothing else',
    drag.seen.sent.filter((m) => m.type === 'vent-picked').length, picks);
  await drag.fire('keydown', { key: 'ArrowRight' });
  await drag.fire('keydown', { key: 'ArrowUp', shiftKey: true });
  want('arrows move 1, with Shift 10', moved().pop(), { type: 'vent-moved', selector: '#name', dx: 41, dy: 20 });
  /* Snap: the box is 120 wide from 100, so its centre reaches 960 at +800. */
  await send(drag, {}, null, { edit: true });
  await drag.press(el_, 'pointerdown', [110, 210]);
  await drag.press(el_, 'pointermove', [906, 210]);
  want('it snaps to the centre line and shows it', [moved().pop()?.dx, guides(drag)], [800, ['guide-x']]);
  await drag.press(el_, 'pointerup', [906, 210]);
  want('no guides once let go', guides(drag), []);
  await send(drag, {}, null, { edit: true });
  await drag.press(el_, 'pointerdown', [110, 210]);
  await drag.press(el_, 'pointermove', [107, 210]);
  want('it snaps to the safe margin', [moved().pop()?.dx, guides(drag)], [-4, ['guide-x']]);
  await drag.press(el_, 'pointerup', [107, 210]);
  /* A design drawn at half size: 20px of pointer is 40px of the design. */
  await send(drag, {}, null, { edit: true });
  drag.body.offsetWidth = 200;
  drag.body.rect = [0, 0, 100, 40];
  await drag.press(el_, 'pointerdown', [110, 210]);
  await drag.press(el_, 'pointermove', [130, 250]);
  want('the scale of the preview is accounted for', [moved().pop()?.dx, moved().pop()?.dy], [40, 80]);
  await drag.press(el_, 'pointerup', [130, 250]);
  delete drag.body.offsetWidth;
  const rowCell = drag.body.find('list').children[1].children[0];
  rowCell.rect = [500, 500, 40, 20];
  for (const type of ['pointerdown', 'pointerup', 'click']) await drag.press(rowCell, type, [510, 505]);
  want('in the looks editor a part of a row can be chosen', lastOf(drag, 'vent-picked')?.selector,
    '#list > div:nth-of-type(1) > b');
  await drag.post({ type: 'vent-looks', looks: {}, edit: false });
  await drag.post({ type: 'vent-pick', on: true });
  await drag.press(el_, 'click', [110, 210]);
  const n = moved().length;
  await drag.press(el_, 'pointerdown', [110, 210]);
  await drag.press(el_, 'pointermove', [200, 260]);
  await drag.fire('keydown', { key: 'ArrowRight' });
  want('without edit nothing is dragged', moved().length, n);

  /* 7. Only the framing window, shapes checked, sizes capped. */
  const guard = await run(source, { page: looksPage(), framed: true, sheets: sheets() });
  const untouched = snapshot(guard);
  const worn = { pieces: { '#name': { size: 40 } } };
  await guard.post({ type: 'vent-looks', looks: worn }, {});
  want('looks from anybody but the framing screen are ignored', snapshot(guard), untouched);
  const big = {};
  for (let i = 0; i < 201; i += 1) big['#p' + i] = { size: 10 };
  big['#name'] = { size: 40 };
  for (const bad of [{ looks: 'x' }, { looks: [] }, { looks: { pieces: [] } }, { looks: { pieces: big } },
    { looks: { ...worn, swap: { colours: Object.fromEntries(Array.from({ length: 41 }, (_, i) => ['#0000' + (i + 16).toString(16), GREEN])) } } },
    { looks: { pieces: worn.pieces, pad: 'x'.repeat(40000) } }, { looks: worn, kit: 'x' }, { looks: worn, fonts: 'x' }]) {
    await guard.post({ type: 'vent-looks', ...bad });
  }
  want('a message of the wrong shape or size is ignored', snapshot(guard), untouched);
  await guard.post({ type: 'vent-looks', looks: worn });
  want('a well formed one is applied', styleOf(guard, 'name', 'font-size'), '40px');

  /* A write by the page's own script repaints what was written and reads no
     sheet; a node put in looks again for pieces; a new sheet for the rules. */
  let reads = 0;
  const sheetRule = rule('.nm', 'color: #ed1c24');
  const counted = [{ get cssRules() { reads += 1; return [sheetRule]; } }];
  const tick = await run(source, { page: looksPage(), framed: true, sheets: counted });
  await send(tick, { swap: { colours: { '#ed1c24': GREEN } }, pieces: { '#name': { size: 40 } } });
  const written = tick.body.find('name');
  const atRest = reads;
  written.style.cssText = 'color: #ed1c24';
  await settle();
  want('a written element is painted again, swap and piece',
    [written.style.getPropertyValue('color'), written.style.getPropertyValue('font-size')], [GREEN, '40px']);
  want('and no style sheet is read for it', reads - atRest, 0);
  const extra = el('span', { style: 'color: #ed1c24' });
  tick.body.appendChild(extra);
  await settle();
  want('a node put in is swapped, the sheets still unread',
    [extra.style.getPropertyValue('color'), reads - atRest], [GREEN, 0]);
  tick.body.appendChild(el('style'));
  await settle();
  want('a sheet put in asks for the rules again', reads > atRest, true);

  /* A design whose build() writes its own style sheet keeps the swap: the look
     was painted when the page was served, the sheet arrives with the feed. */
  const wrote = [{ cssRules: [rule('.nm', 'color: #ed1c24')] }];
  await run(source, { page: looksPage({ 'data-looks': JSON.stringify({ pieces: {}, swap: { colours: { '#ed1c24': GREEN } } }) }),
    sheets: wrote, build: () => { wrote[0].cssRules = [rule('.nm', 'color: #ed1c24')]; } });
  want('a sheet written by build() is swapped too', wrote[0].cssRules[0].style.getPropertyValue('color'), GREEN);

  /* A preview taken off air still says what the design is made of. */
  const off = await run(source, { page: looksPage(), framed: true, sheets: sheets() });
  off.html.style.visibility = 'hidden';
  await send(off, {}, kitOf({ primary: '#111111' }));
  await later(400);
  want('a design taken off air still has its palette',
    [(lastOf(off, 'vent-elements')?.palette.colours.length || 0) > 0, off.html.style.visibility], [true, 'hidden']);

  /* 8. Neither attribute: not one style touched. */
  const bare = sheets();
  const plain = await run(source, { page: looksPage(), sheets: bare, state: { looks_stamp: '', looks: {}, kit: {} },
    feed: FEED_PICS });
  const fresh = looksPage()();
  await pollState(plain);
  want('no style, attribute or rule is touched', [snapshot(plain).split('\n').filter((l, i) => i && !/^script|\|null\|null\|null\|/.test(l)),
    ruleText(bare)],
  [snapshot(fresh).split('\n').filter((l, i) => i && !/^script|\|null\|null\|null\|/.test(l)), ruleText(sheets())]);
  want('nothing is set on the root and no guide is drawn',
    [plain.html.getAttribute('style'), guides(plain)], [null, []]);

  return failures;
}

/* Detail inside one sentence and one design (inbox 728, package L2b). */
const wantInto = (failures) => (label, actual, expected) => {
  const a = JSON.stringify(actual);
  const b = JSON.stringify(expected);
  if (a !== b) failures.push(`${label}\n      wanted ${b}\n      got    ${a}`);
};
const textEl = (tag, attrs, words, box) => {
  const node = el(tag, attrs);
  node._text = words;
  if (box) node.rect = box;
  return node;
};
const YORUBA = 'O\u0323la\u0301mide\u0301 Ade\u0301ba\u0301yo\u0323\u0300';

function wordsPage(attrs = {}) {
  return () => {
    const runtime = el('script', { id: 'vent-overlay-runtime', 'data-feed': '/feed/', 'data-every': '0', ...attrs });
    const title = textEl('h1', { id: 'title' }, 'Port Harcourt United', [100, 100, 600, 80]);
    title.look = { fontFamily: 'Georgia' };
    const line = textEl('p', { id: 'line' }, 'Big ');
    line.appendChild(textEl('span', {}, 'one'));
    line.appendChild(textEl('span', {}, 'two'));
    const flex = textEl('div', { id: 'flex' }, 'Red Card');
    flex.look = { display: 'flex' };
    const art = el('svg', { id: 'art' }, [textEl('text', { id: 'goal' }, 'Goal'),
      el('g', {}, [el('path', { fill: '#ED1C24' }), el('rect', {})]), el('defs', {}, [el('rect', {})])]);
    const list = el('div', { id: 'list' }, ['a', 'b'].map((v) => el('div', { class: 'rw' }, [
      textEl('b', { class: 'nm' }, v)])));
    const header = el('div', { id: 'header', class: 'hd' }, [textEl('em', { class: 'red' }, 'Now')]);
    const table = el('div', { id: 'table' }, [textEl('em', { class: 'red' }, 'Then')]);
    const body = el('body', {}, [runtime, title, line, flex, art, list, header, table]);
    return { html: el('html', {}, [el('head'), body]), body };
  };
}
const partsOf = (node) => node.descendants().filter((n) => n.getAttribute('data-vent-part') !== null);
const painted_ = (node, ...names) => partsOf(node).map((s) => [s.textContent,
  ...names.map((n) => s.style.getPropertyValue(n))]);
const gold = '#FFCC00';
const lastWord = { at: { by: 'words', from: -1, to: -1 }, colour: gold };

async function checkDetail(source) {
  const failures = [];
  const want = wantInto(failures);
  const feed = JSON.parse(JSON.stringify(FEED));
  feed.tournament.title = 'Port Harcourt United';
  const wiring = JSON.stringify([{ selector: '#title', kind: 'text', field: 'tournament.title' }]);
  const p = await run(source, { page: wordsPage({ 'data-bindings': wiring }), framed: true, feed });
  const title = p.body.find('title');
  const say = async (words) => {
    feed.version = 'v' + words;
    feed.tournament.title = words;
    p.sandbox.VENTOverlay.refresh();
    await settle();
  };
  const piece = async (selector, value) => send(p, { pieces: { [selector]: value } });

  await piece('#title', { parts: [lastWord, { at: { by: 'words', from: 3, to: 3 }, colour: BLUE }] });
  want('the last word is painted, and the words are what they were',
    [painted_(title, 'color'), title.textContent], [[['United', gold]], 'Port Harcourt United']);
  const span = partsOf(title)[0];
  want('a part takes nothing from the design\'s own span rules', span.getAttribute('style').startsWith('all: unset'), true);
  await piece('#title', { parts: [lastWord, { at: { by: 'words', from: 3, to: 3 }, colour: BLUE }] });
  want('asked again, nothing is wrapped twice', partsOf(title)[0] === span, true);
  await say('The Great Port Harcourt United');
  want('a name that grows is wrapped again, a part that was outside now draws',
    painted_(title, 'color'), [['Harcourt', BLUE], ['United', gold]]);
  await say('Sharks');
  want('a name that shrinks keeps the last word', painted_(title, 'color'), [['Sharks', gold]]);

  await say('Port Harcourt United');
  await piece('#title', { parts: [{ at: { by: 'words', from: 0, to: 1 }, colour: '#FF0000', size: 80 },
    { at: { by: 'words', from: 1, to: 1 }, colour: BLUE, weight: 900, italic: true, dy: -6, font: 'asset:12', fill: '#111111' }] });
  want('two parts overlap, the later one wins what it names', painted_(title, 'color', 'font-size', 'font-weight'),
    [['Port ', '#FF0000', '80px', ''], ['Harcourt', BLUE, '80px', '900']]);
  want('italic, a lift and a ground', painted_(title, 'font-style', 'position', 'top', 'background-color')[1].slice(1),
    ['italic', 'relative', '-6px', '#111111']);

  await piece('#title', { parts: [{ at: { by: 'text', is: 'HARCOURT  united' }, colour: gold }] });
  want('words named by what they say, capitals ignored', painted_(title, 'color'), [['Harcourt United', gold]]);

  await say(YORUBA);
  await piece('#title', { parts: [{ at: { by: 'letters', from: 0, to: 0 }, colour: gold },
    { at: { by: 'letters', from: -1, to: -1 }, colour: BLUE }] });
  want('a letter keeps its accent and its tone marks', painted_(title, 'color'),
    [['O\u0323', gold], ['o\u0323\u0300', BLUE]]);
  await piece('#title', { parts: [{ at: { by: 'letters', from: -8, to: -8 }, colour: gold }] });
  want('letters are counted without the spaces', painted_(title, 'color'), [['e\u0301', gold]]);
  await piece('#title', { parts: [{ at: { by: 'text', is: '\u00e1' }, colour: gold }] });
  want('and matched however the accent is written', painted_(title, 'color'),
    [['a\u0301', gold], ['a\u0301', gold]]);

  await say('Port Harcourt United');
  const GRAD = { kind: 'linear', angle: 90, stops: [['kit:primary', 0], [BLUE, 50], [GREEN, 50]] };
  await send(p, { pieces: { '#title': { colour: GRAD } } }, kitOf({ primary: '#111111' }));
  want('a gradient on words is drawn through the letters, kit stop and hard step too',
    painted_(title, 'background-image', 'background-clip', 'color'),
    [['Port Harcourt United', 'linear-gradient(90deg, var(--kit-primary) 0%, #0000FF 50%, #00AA00 50%)', 'text', 'transparent']]);
  want('and the box keeps its own ground', title.style.getPropertyValue('background-image'), '');
  await piece('#title', { fill: GRAD, parts: [{ at: { by: 'words', from: 0, to: 0 }, colour: GRAD, fill: '#111111' }] });
  want('a gradient fill on a box', title.style.getPropertyValue('background-image').startsWith('linear-gradient(90deg'), true);
  want('a part with a ground and a gradient has both', partsOf(title).map((s) => [s.style.getPropertyValue('background-color'),
    s.style.getPropertyValue('background-clip')]), [['#111111', ''], ['', 'text']]);
  await piece('#title', { colour: { kind: 'linear', angle: 90, stops: [[BLUE, 0]] } });
  want('one stop is no gradient', partsOf(title).length, 0);

  await piece('#flex', { parts: [{ at: { by: 'words', from: 1, to: 1 }, colour: gold }] });
  want('in a flex box the words stay one item', p.body.find('flex').childNodes.length, 1);

  await piece('#title', { parts: [lastWord] });
  title.textContent = 'designer words';
  await settle();
  want('the wiring still holds a wired element with parts', [title.textContent, painted_(title, 'color')],
    ['Port Harcourt United', [['United', gold]]]);

  await piece('#title', {});
  const settled_ = title.childNodes[0];
  await piece('#title', { parts: [lastWord] });
  await piece('#title', {});
  want('cleared, the design\'s very own text node is back', [title.childNodes.length, title.childNodes[0] === settled_,
    title.textContent], [1, true, 'Port Harcourt United']);

  /* A design's own script, on a piece nothing is wired to. */
  const free = await run(source, { page: wordsPage(), framed: true });
  const h = free.body.find('title');
  const held = h.childNodes[0];
  await send(free, { pieces: { '#title': { parts: [lastWord] } } });
  h.textContent = 'Eko Kings';
  await settle();
  want('words the page\'s script writes are wrapped again', painted_(h, 'color'), [['Kings', gold]]);
  await send(free, { pieces: {} });
  await send(free, { pieces: { '#title': { parts: [lastWord] } } });
  const mine = h.childNodes[0];
  mine.nodeValue = 'Abia Comets';
  await settle();
  want('a script writing into what it takes for its node is heard', [h.textContent, painted_(h, 'color')],
    ['Abia Comets', [['Comets', gold]]]);
  h.textContent = '';
  held.nodeValue = 'x';
  const line = free.body.find('line');
  const kept = line.childNodes[0];
  const onLine = { parts: [{ at: { by: 'words', from: 0, to: 0 }, colour: gold }] };
  await send(free, { pieces: { '#line': onLine } });
  /* Asked again with our spans already there. */
  await send(free, { pieces: { '#line': onLine, '#line > span:nth-of-type(2)': { colour: BLUE } } });
  want('our spans are not counted: no selector moves',
    line.children.filter((c) => c.getAttribute('data-vent-part') === null).map((c) => c.style.color), ['', BLUE]);
  kept.nodeValue = 'Huge ';
  await settle();
  want('the very node a script held is heard though set aside', painted_(line, 'color'), [['Huge', gold]]);
  await later(400);
  const listed_ = lastOf(free, 'vent-elements').elements;
  want('the report neither lists our spans nor loses the words',
    [listed_.filter((e) => e.selector.startsWith('#line')).map((e) => [e.selector, e.sample])],
    [[['#line', 'Huge'], ['#line > span:nth-of-type(1)', 'one'], ['#line > span:nth-of-type(2)', 'two']]]);

  /* Parts on a wired part of a repeated row. */
  const rowsWired = JSON.stringify([{ selector: '#list', kind: 'repeat', field: 'standings', limit: 3,
    row_fields: [{ selector: 'b', kind: 'text', field: 'name' }] }]);
  const rowFeed = JSON.parse(JSON.stringify(FEED));
  const r = await run(source, { page: wordsPage({ 'data-bindings': rowsWired }), framed: true, feed: rowFeed });
  const cells = () => r.body.find('list').children.map((row) => row.children[0]);
  await send(r, { pieces: { '#list > div:nth-of-type(1) > b': { parts: [lastWord] } } });
  want('every row\'s name has its last word painted', cells().map((c) => painted_(c, 'color')),
    [[['Alpha', gold]], [['Bravo', gold]]]);
  rowFeed.version = 'v2';
  rowFeed.teams[1].name = 'Test Zulu';
  r.sandbox.VENTOverlay.refresh();
  await settle();
  want('a renamed row is wrapped again', cells().map((c) => painted_(c, 'color')),
    [[['Alpha', gold]], [['Zulu', gold]]]);
  await send(r, { pieces: {} });
  want('cleared, no row has a span left', cells().map((c) => [c.children.length, c.textContent]),
    [[0, 'Test Alpha'], [0, 'Test Zulu']]);

  /* Served with parts on a part of a row nothing wires: the rows are copied
     after the parts were first put on. */
  const served_ = await run(source, { framed: true, feed: JSON.parse(JSON.stringify(FEED)),
    page: looksPage({ 'data-bindings': rowsWired, 'data-looks': JSON.stringify({ pieces: {
      '#list > div:nth-of-type(1) > i': { parts: [lastWord] } } }) }) });
  await later(20);
  const points = () => served_.body.find('list').children.map((row) => row.children[1]);
  want('a list copied after the parts were on wears them', points().map((c) => painted_(c, 'color')),
    [[['1', gold]], [['1', gold]]]);
  await send(served_, {});
  want('and copied clean, so cleared leaves nothing', points().map((c) => [c.children.length, c.textContent]),
    [[0, '1'], [0, '1']]);

  /* A piece with parts inside another with parts, added in either order. */
  const nest = await run(source, { page: wordsPage(), framed: true });
  const outer = nest.body.find('line');
  const inner = outer.children[0];
  const whole_ = { parts: [{ at: { by: 'letters', from: 0, to: -1 }, colour: gold }] };
  const inside = { parts: [{ at: { by: 'letters', from: 0, to: 0 }, colour: BLUE }] };
  const PIECE_IN = '#line > span:nth-of-type(1)';
  const shown_ = () => [outer.textContent, painted_(outer, 'color').filter((row) => row[0].trim())];
  const both = ['Big onetwo', [['Big ', gold], ['o', BLUE], ['two', gold]]];
  await send(nest, { pieces: { '#line': whole_ } });
  await send(nest, { pieces: { '#line': whole_, [PIECE_IN]: inside } });
  want('parts inside parts: the inner piece keeps its words, the outer the rest', shown_(), both);
  await send(nest, { pieces: { '#line': whole_ } });
  want('the inner one let go, its words are the outer\'s again', shown_(),
    ['Big onetwo', [['Big ', gold], ['one', gold], ['two', gold]]]);
  await send(nest, {});
  want('both cleared, the words and nodes are the design\'s', [outer.textContent, outer.childNodes.length,
    inner.childNodes.length], ['Big onetwo', 3, 1]);
  await send(nest, { pieces: { [PIECE_IN]: inside, '#line': whole_ } });
  want('and the same from a clean page, inner first', shown_(), both);

  /* A piece's own swap. */
  const own = [{ cssRules: [rule('.red', 'color: #ed1c24; background: #ed1c24'),
    rule('.hd', 'border-color: #ed1c24; font-family: Anton, serif')] }];
  const s = await run(source, { page: wordsPage(), framed: true, sheets: own });
  const em = (id) => s.body.find(id).children[0];
  const clean = snapshot(s);
  await send(s, { pieces: { '#header': { swap: { colours: { '#ed1c24': GREEN }, fonts: { anton: 'asset:12' } } } } },
    null, { fonts: FONTS_FROM_STATE });
  want('one red changes in the header and stays in the table', [em('header').style.color,
    em('header').style.getPropertyValue('background-color'), s.body.find('header').style.getPropertyValue('border-color'),
    s.body.find('header').style.getPropertyValue('font-family'), em('table').style.color],
  [GREEN, GREEN, GREEN, '"Show Head", serif', '']);
  want('and the sheet is as it was', own[0].cssRules[0].style.getPropertyValue('color'), '#ed1c24');
  await send(s, { pieces: {} });
  want('cleared, the header is the design\'s again', snapshot(s), clean);

  /* SVG shapes, the palette of one piece. */
  const v = await run(source, { page: wordsPage(), framed: true, sheets: own });
  const PATH = '#art > g > path';
  await send(v, { pieces: { [PATH]: { fill: GRAD, stroke: BLUE }, '#goal': { parts: [{ at: { by: 'words', from: 0, to: 0 },
    colour: gold }] } } }, kitOf({ primary: '#111111' }), { edit: true });
  const path = v.body.find('art').children[1].children[0];
  const gradient = v.body.descendants().find((n) => n.localName === 'lineargradient');
  want('a shape takes a gradient and a stroke', [path.style.getPropertyValue('fill'),
    path.style.getPropertyValue('stroke'), gradient && gradient.children.map((c) => c.getAttribute('style'))],
  [`url("#${gradient && gradient.id}")`, BLUE,
    ['stop-color: var(--kit-primary)', 'stop-color: #0000FF', 'stop-color: #00AA00']]);
  want('it runs left to right at 90 degrees', ['x1', 'y1', 'x2', 'y2'].map((a) => gradient?.getAttribute(a)),
    ['0', '0.5', '1', '0.5']);
  want('words in an SVG are wrapped as SVG words', partsOf(v.body.find('goal')).map((n) => [n.localName,
    n.style.getPropertyValue('fill')]), [['tspan', gold]]);
  await later(400);
  want('the editor is told of every shape', (lastOf(v, 'vent-elements')?.shapes || []).map((e) => e.selector),
    ['#art', '#goal', '#art > g', '#art > g > path', '#art > g > rect']);
  await v.press(v.body.find('header').children[0], 'click', null);
  want('a chosen piece comes with its own colours',
    lastOf(v, 'vent-picked')?.palette.colours.map((c) => c.value), ['#ed1c24']);
  await v.post({ type: 'vent-outline', selector: PATH });
  want('and so does one chosen from the list',
    [lastOf(v, 'vent-palette')?.selector, lastOf(v, 'vent-palette')?.palette.colours.map((c) => c.value).includes('kit:primary')],
    [PATH, false]);

  /* A script that writes into the first node, with a part over the first word. */
  const w = await run(source, { page: wordsPage(), framed: true });
  const clockish = w.body.find('title');
  await send(w, { pieces: { '#title': { parts: [{ at: { by: 'words', from: 0, to: 0 }, colour: gold }] } } });
  const seenAs = [];
  for (const words of ['TIME 5', 'TIME 6']) {
    clockish.childNodes[0].nodeValue = words;
    await settle();
    seenAs.push([clockish.textContent, painted_(clockish, 'color')]);
  }
  want('a script writing el.firstChild.nodeValue is heard through a part', seenAs,
    [['TIME 5', [['TIME', gold]]], ['TIME 6', [['TIME', gold]]]]);

  /* Six stops, never more. */
  const eight = { kind: 'linear', angle: 90, stops: [0, 1, 2, 3, 4, 5, 6, 7].map((n) => [BLUE, n * 10]) };
  await send(w, { pieces: { '#title': { colour: eight } } });
  want('a gradient is cut at 6 stops',
    (partsOf(clockish)[0]?.style.getPropertyValue('background-image').match(/%/g) || []).length, 6);

  /* One definition per paint, however often the words change. */
  const named = JSON.parse(JSON.stringify(FEED));
  const svgWired = JSON.stringify([{ selector: '#goal', kind: 'text', field: 'tournament.title' }]);
  const g = await run(source, { page: wordsPage({ 'data-bindings': svgWired }), framed: true, feed: named });
  const defs = () => g.body.descendants().filter((n) => n.localName === 'lineargradient').length;
  const run_ = (angle) => ({ kind: 'linear', angle, stops: [[BLUE, 0], [GREEN, 100]] });
  const worn = (angle) => ({ pieces: { '#goal': { colour: run_(angle) }, '#art > g > path': { fill: run_(angle) } } });
  await send(g, worn(90));
  want('two pieces of one paint share one definition', defs(), 1);
  for (let i = 0; i < 12; i += 1) {
    named.version = 'n' + i;
    named.tournament.title = 'NAME ' + i;
    g.sandbox.VENTOverlay.refresh();
    await settle();
  }
  const word = () => partsOf(g.body.find('goal'))[0]?.style.getPropertyValue('fill');
  want('12 new names leave one definition, and the words wear it', [defs(), /^url\("#vent-paint-\d+"\)$/.test(word())], [1, true]);
  for (const angle of [10, 20, 30]) await send(g, worn(angle));
  want('a paint no longer worn goes', defs(), 1);
  await send(g, {});
  want('and cleared, none is left', defs(), 0);

  /* The space between the items of a box is left alone. */
  const boxed = () => {
    const made = wordsPage()();
    const items = (tag, id, display) => {
      const host = el(tag, { id }, []);
      host.look = { display };
      ['\n  ', ['HOME'], '\n  ', ['AWAY'], '\n'].forEach((bit) => {
        host.appendChild(Array.isArray(bit) ? textEl('span', {}, bit[0]) : new host.childNodesType(bit));
      });
      return host;
    };
    made.body.appendChild(items('div', 'row', 'flex'));
    made.body.appendChild(items('div', 'cells', 'grid'));
    made.body.appendChild(items('tr', 'tr', 'table-row'));
    const outer_ = el('div', {}, [items('div', 'thin', 'contents')]);
    outer_.look = { display: 'flex' };
    made.body.appendChild(outer_);
    return made;
  };
  const x = await run(source, { page: boxed, framed: true });
  const ids = ['row', 'cells', 'tr', 'thin'];
  const paint_ = { colour: run_(90) };
  await send(x, { pieces: Object.fromEntries(ids.map((id) => ['#' + id, paint_])) });
  want('flex, grid, table and contents boxes gain nothing between their items',
    ids.map((id) => x.body.find(id).childNodes.map((n) => (n.nodeType === 3 ? 'text' : n.localName))),
    ids.map(() => ['text', 'span', 'text', 'span', 'text']));
  want('and the items\' words are painted', ids.map((id) => partsOf(x.body.find(id)).map((n) => n.textContent)),
    ids.map(() => ['HOME', 'AWAY']));
  return failures;
}

/* Added pieces (inbox 729). */
const ADD = (id, kind, extra = {}) => ({ id, kind, name: id, box: [10, 20, 200, 100], over: true, order: 0, ...extra });
const addedNode = (p, id) => p.html.descendants().find((n) => n.getAttribute('data-vent-added') === id);
const AT = (id) => `[data-vent-added="${id}"]`;
const shownAs = (p, id) => addedNode(p, id)?.style.getPropertyValue('display');
const pic = (p, id) => addedNode(p, id).children[0];

async function checkAdded(source) {
  const failures = [];
  const want = wantInto(failures);
  const edit_ = (page_, looks) => send(page_, looks, null, { edit: true });
  const list = [ADD('a1', 'picture', { picture: '7', shape: 'circle' }), ADD('a2', 'words', { words: 'Player of the day', order: 1 }),
    ADD('a3', 'shape', { over: false, shape: 'round' })];
  const page = () => {
    const made = wordsPage()();
    made.body.appendChild(el('div', { class: 'last' }, [textEl('b', {}, 'z')]));
    return made;
  };
  const p = await run(source, { page, framed: true, feed: FEED_PICS });
  const layers = () => p.body.children.filter((n) => n.localName === 'vent-added-layer');
  await edit_(p, { added: list });
  want('unsaved pieces are drawn, above and behind, in their order', layers().map((l) => [l.getAttribute('data-vent-own'),
    l.style.getPropertyValue('z-index'), l.children.map((c) => c.getAttribute('data-vent-added'))]).sort(),
  [['added-behind', '-1', ['a3']], ['added-over', '2147482000', ['a1', 'a2']]]);
  want('the box in the design\'s pixels', ['position', 'left', 'top', 'width', 'height']
    .map((n) => addedNode(p, 'a1').style.getPropertyValue(n)), ['absolute', '10px', '20px', '200px', '100px']);
  want('a picture from the studio, kept in shape', [pic(p, 'a1').getAttribute('src'),
    pic(p, 'a1').style.getPropertyValue('object-fit'), addedNode(p, 'a1').style.getPropertyValue('border-radius'),
    shownAs(p, 'a1')], ['/media/studio/seven.png', 'contain', '50%', 'block']);
  want('its words and the kit\'s own defaults', [addedNode(p, 'a2').textContent,
    addedNode(p, 'a2').style.getPropertyValue('font-size'), addedNode(p, 'a3').style.getPropertyValue('background-color')],
  ['Player of the day', '60px', 'var(--kit-primary, #ED1C24)']);

  /* Sections 3 and 3a on an added piece. */
  await edit_(p, { added: list, swap: { colours: { '#ed1c24': GREEN } }, pieces: {
    [AT('a2')]: { colour: '#AABBCC', size: 30, dx: 5, dy: 6, parts: [lastWord] },
    [AT('a3')]: { fill: BLUE }, [AT('a1')]: { fit: 'cover' } } });
  want('colour, size and place on added words', ['color', 'font-size', 'translate']
    .map((n) => addedNode(p, 'a2').style.getPropertyValue(n)), ['#AABBCC', '30px', '5px 6px']);
  want('parts on added words', painted_(addedNode(p, 'a2'), 'color'), [['day', gold]]);
  want('a fill on a shape, and a picture that covers', [addedNode(p, 'a3').style.getPropertyValue('background-color'),
    pic(p, 'a1').style.getPropertyValue('object-fit')], [BLUE, 'cover']);
  await edit_(p, { added: list, swap: { colours: { '#ed1c24': GREEN } } });
  want('the file\'s colour swap leaves an added piece alone, and a look let go is let go',
    [addedNode(p, 'a3').style.getPropertyValue('background-color'), addedNode(p, 'a2').style.getPropertyValue('font-size')],
    ['var(--kit-primary, #ED1C24)', '60px']);

  /* A broken picture is nothing; a new one comes back. */
  pic(p, 'a1').listeners.error.forEach((fn) => fn());
  want('a picture that will not load is not drawn', shownAs(p, 'a1'), 'none');
  await edit_(p, { added: list });
  want('and stays gone', shownAs(p, 'a1'), 'none');
  pic(p, 'a1').naturalWidth = 100;
  pic(p, 'a1').naturalHeight = 100;
  await edit_(p, { added: [{ ...list[0], picture: undefined }, list[1], list[2]] });
  want('a picture with nothing in it is not drawn', [shownAs(p, 'a1'), pic(p, 'a1').getAttribute('src')], ['none', null]);
  await edit_(p, { added: list });
  pic(p, 'a1').listeners.load.forEach((fn) => fn());
  await later(400);
  const report_ = lastOf(p, 'vent-elements');
  const entry = report_.elements.find((e) => e.selector === AT('a1'));
  want('listed like any piece, with how far it is stretched', [entry?.kind, entry?.added, entry?.natural, entry?.stretch,
    entry?.look.box, report_.elements.find((e) => e.selector === AT('a2'))?.kind,
    (report_.shapes || []).filter((e) => e.added).map((e) => e.selector)],
  ['src', true, [100, 100], 1, [0, 0, 100, 40], 'text', [AT('a3')]]);
  /* A picture of the file's own is measured the same way; a drawing is not. */
  const own_ = async (src) => {
    const pic_ = el('img', { id: 'small', src });
    pic_.naturalWidth = 100;
    pic_.naturalHeight = 50;
    pic_.rect = [0, 0, 300, 100];
    const q = await run(source, { page: () => { const made = buildPage({}); made.body.appendChild(pic_); return made; }, framed: true, feed: FEED_PICS });
    await later(400);
    return lastOf(q, 'vent-elements').elements.find((e) => e.selector === '#small')?.stretch;
  };
  want('a picture of the file says how far it is stretched, a drawing never', [await own_('face.png'), await own_('mark.svg')], [3, undefined]);
  const bare_ = await run(source, { page, framed: true, feed: FEED_PICS });
  await later(400);
  const paths_ = (r) => r.elements.filter((e) => !e.added).map((e) => e.selector);
  want('the layers move no selector', paths_(report_), paths_(lastOf(bare_, 'vent-elements')));

  /* Move it, size it. */
  const a1 = addedNode(p, 'a1');
  a1.rect = [10, 20, 200, 100];
  const handles = () => p.html.children.filter((c) => /^handle/.test(c.getAttribute('data-vent-own') || '')
    && c.style.display !== 'none').length;
  await p.post({ type: 'vent-outline', selector: AT('a1') });
  want('four corners on the chosen added piece', handles(), 4);
  await p.press(a1, 'pointerdown', [100, 70]);
  await p.press(a1, 'pointermove', [130, 90]);
  await p.press(a1, 'pointerup', [130, 90]);
  want('dragging moves it', [lastOf(p, 'vent-moved'), a1.style.getPropertyValue('translate')],
    [{ type: 'vent-moved', selector: AT('a1'), dx: 30, dy: 20 }, '30px 20px']);
  await p.press(a1, 'pointerdown', [210, 120]);
  await p.press(a1, 'pointermove', [260, 140]);
  await p.press(a1, 'pointerup', [260, 140]);
  want('a corner sizes it', [lastOf(p, 'vent-sized'), a1.style.getPropertyValue('width')],
    [{ type: 'vent-sized', selector: AT('a1'), box: [10, 20, 250, 120] }, '250px']);
  await p.press(a1, 'pointerdown', [10, 20]);
  await p.press(a1, 'pointermove', [30, 30]);
  await p.press(a1, 'pointerup', [30, 30]);
  want('the far corner stays put', lastOf(p, 'vent-sized')?.box, [30, 30, 230, 110]);
  await p.post({ type: 'vent-looks', looks: { added: list }, edit: false });
  await p.post({ type: 'vent-outline', selector: AT('a1') });
  want('no corners outside the editor', handles(), 0);

  await edit_(p, { added: [list[1]] });
  want('a removed piece is gone', [Boolean(addedNode(p, 'a1')), Boolean(addedNode(p, 'a2'))], [false, true]);
  const before = snapshot(p);
  await edit_(p, { added: Array.from({ length: 41 }, (_, i) => ADD('a' + i, 'shape')) });
  want('more than 40 is ignored', snapshot(p), before);
  await edit_(p, { added: [ADD('x', 'shape'), ADD('a9', 'script'), ADD('a8', 'shape', { box: [1, 2, 'w', 4] })] });
  want('a piece that is not one is not drawn', p.html.descendants().filter((n) => n.getAttribute('data-vent-added')).length, 0);

  /* Served and wired: connected like any other piece. */
  const wire = (id, kind, field, extra = {}) => ({ selector: AT(id), kind, field, ...extra });
  const served = [ADD('a1', 'picture', { picture: '7' }), ADD('a2', 'words', { words: 'stand in' }),
    ADD('a4', 'picture', { picture: '7' }), ADD('a5', 'words', { words: 'typed' }), ADD('a6', 'words', { words: 'w' })];
  const feed = JSON.parse(JSON.stringify(FEED_PICS));
  const q = await run(source, { feed, page: looksPage({ 'data-looks': JSON.stringify({ added: served }),
    'data-bindings': JSON.stringify([wire('a1', 'src', 'match.home.logo'), wire('a2', 'text', 'tournament.title'),
      wire('a4', 'src', 'knockout.champion.logo'), wire('a6', 'text', 'own.words', { words: 'mine' })]) }) });
  want('a wired picture and wired words read the feed, an unwired one says its own',
    [pic(q, 'a1').getAttribute('src'), addedNode(q, 'a2').textContent, addedNode(q, 'a5').textContent,
      addedNode(q, 'a6').textContent], ['/media/Pinned Home.png', 'Slot Cup', 'typed', 'mine']);
  want('wired and empty hides it, never the picture that stood there', [shownAs(q, 'a4'),
    pic(q, 'a4').getAttribute('src')], ['none', null]);
  feed.version = 'v2';
  feed.tournament.title = '';
  q.sandbox.VENTOverlay.refresh();
  await settle();
  want('words the feed empties go too', shownAs(q, 'a2'), 'none');

  /* The kit's logos, for a piece's picture and an added one. */
  const logos = (logo, second = '') => ({ ...kitOf(), logos: { logo, logo_secondary: second } });
  const marks = { added: [ADD('a1', 'picture', { picture: 'kit:logo' })],
    pieces: { '#pic': { picture: 'kit:logo_secondary' }, '#bar': { picture: 'kit:logo' } } };
  const k = await run(source, { feed: FEED_PICS, page: looksPage({ 'data-looks': JSON.stringify(marks),
    'data-kit': JSON.stringify(logos('/media/kit/one.png', 'https://api.v-ent.co/two.png')) }) });
  const drawn = () => [pic(k, 'a1').getAttribute('src'), shownAs(k, 'a1'), k.body.find('pic').getAttribute('src'),
    styleOf(k, 'pic', 'visibility'), styleOf(k, 'bar', 'background-image')];
  want('the kit\'s logos are drawn', [pic(k, 'a1').getAttribute('src'), k.body.find('bar').style.getPropertyValue('background-image')],
    ['/media/kit/one.png', 'url("/media/kit/one.png")']);
  k.seen.state = { looks_stamp: 'k2', looks: marks, kit: logos('/media/kit/new.png') };
  await pollState(k);
  want('changed in the kit, changed live, and an empty one hides the picture', drawn(),
    ['/media/kit/new.png', 'block', 'own.png', 'hidden', 'url("/media/kit/new.png")']);
  k.seen.state = { looks_stamp: 'k3', looks: marks, kit: logos('') };
  await pollState(k);
  want('no logo at all draws nothing, never a broken picture', drawn(), [null, 'none', 'own.png', 'hidden', 'none']);

  /* With a group it is hidden with its piece and moves as it does. */
  const g = await run(source, { page: looksPage(), framed: true, feed: FEED_PICS });
  const grouped = [ADD('a1', 'shape', { group: '#bar' })];
  const tick = async () => { g.seen.timers.filter((t) => t.every === 100).forEach((t) => t.fn()); await settle(); };
  await send(g, { added: grouped });
  const bar = g.body.find('bar');
  const anim = { currentTime: 120, playState: 'running',
    effect: { getKeyframes: () => [{ translate: '0 40px' }], getTiming: () => ({ duration: 400 }) } };
  bar.anims = [anim];
  await tick();
  const twins = () => (addedNode(g, 'a1').played || []).map((t) => [t.timing.duration, t.currentTime, t.cancelled]);
  await tick();
  want('its piece\'s animation plays on it too, at the same moment, once', twins(), [[400, 120, false]]);
  bar.anims = [];
  bar.look = { opacity: '0.4' };
  await tick();
  want('the copy goes when the animation does, and it fades with the piece',
    [twins()[0][2], addedNode(g, 'a1').style.getPropertyValue('opacity')], [true, '0.4']);
  await send(g, { added: grouped, pieces: { '#bar': { hidden: true } } });
  want('hidden with its piece', shownAs(g, 'a1'), 'none');
  await send(g, { added: grouped });
  want('and back with it', shownAs(g, 'a1'), 'block');
  await send(g, { added: [ADD('a1', 'shape', { group: '#no-such' })] });
  want('a piece whose partner is gone is not drawn', shownAs(g, 'a1'), 'none');

  const early = await run(source, { page: looksPage({ 'data-looks': JSON.stringify({ added: grouped }) }), loading: true });
  want('nothing is added while the file is still arriving', Boolean(addedNode(early, 'a1')), false);
  await early.parsed();
  want('and then it is', Boolean(addedNode(early, 'a1')), true);

  /* Words wired to the clock keep their parts on every tick. */
  const grad_ = { kind: 'linear', angle: 90, stops: [[BLUE, 0], [GREEN, 100]] };
  const ticking = JSON.parse(JSON.stringify(FEED));
  ticking.clock = { seconds: 100, running: false };
  const c = await run(source, { feed: ticking, framed: true, page: wordsPage({
    'data-looks': JSON.stringify({ added: [ADD('a1', 'words', { words: '00:00' })],
      pieces: { [AT('a1')]: { colour: grad_, parts: [{ at: { by: 'letters', from: 0, to: 1 }, size: 90 }] } } }),
    'data-bindings': JSON.stringify([{ selector: AT('a1'), kind: 'text', field: 'clock.text' }]) }) });
  c.body.appendChild(textEl('h2', { id: 'mark', 'data-vent': 'clock.text' }, ''));
  const beat = async (seconds) => {
    c.sandbox.VENT.clock.seconds = seconds;
    c.seen.timers.filter((t) => t.every === 1000).forEach((t) => t.fn());
    await settle();
    const node = addedNode(c, 'a1');
    return [node.textContent, painted_(node, 'font-size'),
      partsOf(node).every((s) => /gradient/.test(s.style.getPropertyValue('background-image')))];
  };
  want('every tick of the clock keeps the parts and the gradient', [await beat(101), await beat(102)],
    [['01:41', [['01', '90px'], [':41', '']], true], ['01:42', [['01', '90px'], [':42', '']], true]]);
  const still = c.body.find('mark').childNodes[0];
  await beat(102);
  want('a clock that stands still rewrites nothing', c.body.find('mark').childNodes[0] === still, true);

  /* The cap of 40, on looks as served. */
  const many = await run(source, { page: wordsPage({ 'data-looks': JSON.stringify({
    added: Array.from({ length: 41 }, (_, i) => ADD('a' + i, 'shape')) }) }) });
  want('served looks draw 40 added pieces and no more',
    many.html.descendants().filter((n) => n.getAttribute('data-vent-added') !== null).length, 40);

  /* A kit logo is an address or an asset, nothing else. */
  const logoOf = async (logo) => {
    const one = await run(source, { feed: FEED_PICS, page: wordsPage({
      'data-looks': JSON.stringify({ added: [ADD('a1', 'picture', { picture: 'kit:logo' })] }),
      'data-kit': JSON.stringify({ ...kitOf(), logos: { logo } }) }) });
    return pic(one, 'a1').getAttribute('src');
  };
  want('"none", "default" and a script address draw nothing; an asset\'s id draws the asset',
    [await logoOf('none'), await logoOf('default'), await logoOf('javascript:alert(1)'), await logoOf('7')],
    [null, null, null, '/media/studio/seven.png']);

  /* Only the whole of an added piece's address is one. */
  const odd = await run(source, { page: wordsPage(), framed: true });
  await send(odd, { added: [ADD('a1', 'words', { words: 'w' })], pieces: {
    ['body > vent-added-layer > ' + AT('a1')]: { hidden: true },
    [AT('a1') + ' > vent-words']: { hidden: true } } });
  want('a selector that only contains an added address reaches nothing',
    [addedNode(odd, 'a1').style.getPropertyValue('visibility'),
      addedNode(odd, 'a1').children[0].style.getPropertyValue('visibility')], ['', '']);

  /* A picture that failed: asked again, and fresh when removed and added back. */
  const r = await run(source, { page: wordsPage(), framed: true, feed: FEED_PICS });
  const one_ = { added: [ADD('a1', 'picture', { picture: '7' })] };
  await send(r, one_);
  const broken = () => pic(r, 'a1').listeners.error.forEach((fn) => fn());
  const before_ = addedNode(r, 'a1');
  const address_ = pic(r, 'a1').getAttribute('src');
  broken();
  await send(r, {});
  await send(r, one_);
  want('a removed piece added back is a new one, unseen while its picture is known not to load',
    [addedNode(r, 'a1') === before_, shownAs(r, 'a1')], [false, 'none']);
  const asked = probesOf(r, address_);
  const seconds_ = async (n) => { runSeconds(r, n); await settle(); return asked().length; };
  want('a picture that would not load is asked for again after ten seconds, unseen until it arrives',
    [await seconds_(9), await seconds_(1), shownAs(r, 'a1')], [0, 1, 'none']);
  asked()[0].listeners.load.forEach((fn) => fn());
  want('and is drawn when it does', [shownAs(r, 'a1'), await seconds_(10), pic(r, 'a1').getAttribute('src')], ['block', 1, address_]);

  /* A partner the file no longer has is said; a file swapped under one version is heard. */
  const swapped = JSON.parse(JSON.stringify(FEED_PICS));
  const l = await run(source, { page: wordsPage(), framed: true, feed: swapped });
  await send(l, { added: [ADD('a1', 'shape', { group: '#no-such' }), ADD('a2', 'shape', { group: '#title' }),
    ADD('a3', 'picture', { picture: '7' })] }, null, { edit: true });
  await later(400);
  want('the editor is told which piece lost its partner', (lastOf(l, 'vent-elements').shapes || [])
    .filter((e) => e.added).map((e) => Boolean(e.lost_group)), [true, false]);
  swapped.assets = [{ id: 7, name: 'face', kind: 'image', url: '/media/studio/eight.png' }];
  l.sandbox.VENTOverlay.refresh();
  await settle();
  want('a studio file changed under the same version is drawn', pic(l, 'a3').getAttribute('src'),
    '/media/studio/eight.png');
  return failures;
}

/* What a page shows before the feed has answered: nothing on air, its own
   names in the studio, and a design with nothing of ours in it as it is. */
async function checkFirstAnswer(source) {
  const failures = [];
  const want = wantInto(failures);
  const held = (p) => [p.html].concat(p.html.descendants())
    .some((n) => n.attrs['data-vent-own'] === 'first' && /opacity:0/.test(n.textContent));
  want('on air a design stays clear until the feed answers', held(await run(source, { noAnswer: true })), true);
  want('it is shown once the feed has answered', held(await run(source)), false);
  want('a file in the program link is on air, frame or not', held(await run(source, { noAnswer: true, framed: true, search: '?s=x&air=1' })), true);
  want('the studio shows the design while it waits', held(await run(source, { noAnswer: true, framed: true })), false);
  const plain = () => {
    const page = buildPage();
    page.body.descendants().forEach((n) => Object.keys(n.attrs)
      .filter((k) => k.startsWith('data-vent')).forEach((k) => { delete n.attrs[k]; }));
    return page;
  };
  want('a design with nothing of ours in it is left alone', held(await run(source, { noAnswer: true, page: plain })), false);
  // The script stands in the head, so in a browser it runs before there is a design.
  const inOrder = async (make) => {
    let page; let design;
    const early = () => { page = make(); design = page.body.children.filter((n) => n.tagName !== 'SCRIPT'); design.forEach((n) => page.body.removeChild(n)); return page; };
    const p = await run(source, { noAnswer: true, loading: true, page: early });
    const before = held(p);
    design.forEach((n) => page.body.appendChild(n));
    await p.parsed();
    return before + ' ' + held(p);
  };
  want('a design read after the script is held from the start', await inOrder(buildPage), 'true true');
  want('a design with nothing of ours is shown once it has been read', await inOrder(plain), 'true false');
  return failures;
}

const claims = async (src) => check(await run(src))
  .concat(await checkFirstAnswer(src), await checkMatch(src), await checkWiring(src), await checkColumns(src),
    await checkLooks(src), await checkDetail(src), await checkAdded(src));

/* ------------------------------------------------------------------- driver */

const source = fs.readFileSync(RUNTIME, 'utf8');
const selfTest = process.argv.includes('--self-test');

if (!selfTest) {
  const failures = await claims(source);
  if (failures.length) {
    console.error('overlay runtime: ' + failures.length + ' claim(s) failed\n');
    failures.forEach((f) => console.error('  - ' + f));
    process.exit(1);
  }
  console.log('overlay runtime: every claim holds');
  process.exit(0);
}

// The self-test: three ways of breaking the runtime, each of which must be
// caught. If any of them still passes, this checker is decoration.
// Patterns rather than literals: this file may be checked out with either
// line ending, and a break that silently fails to apply reads as a pass.
const breaks = [
  ['a score written with a comma', (s) => s.replace("!value.some(isNaN) ? ' : '", "!value.some(isNaN) ? ','")],
  ['a clock shown when there is none', (s) => s.replace("if (!c) return '';", 'if (!c) c = {};')],
  ['a design cut off before its exit has played',
    (s) => s.replace('if (atOnce || ms <= 0 ||', 'if (true || ms <= 0 ||')],
  ['a design hidden after it was brought back',
    (s) => s.replace("      clearTimeout(leaving);\n      leaving = null;", '      leaving = null;').replace("      clearTimeout(leaving);\r\n      leaving = null;", '      leaving = null;')],
  ['the last picture left when there is none',
    (s) => s.replace("if (now !== null) el.removeAttribute('src');", 'if (!next) return;')],
  ['the last face kept until the next has loaded',
    (s) => s.replace("if (now !== null) el.removeAttribute('src');", "if (now !== null && !next) el.removeAttribute('src');")],
  ['a video that goes empty still playing',
    (s) => s.replace("else if (el.localName === 'video' && el.load) el.load();", '')],
  ['a late picture drawn over the one that is wanted now',
    (s) => s.replace("if (el.__ventAsked !== url) return;", 'el.__ventFed = url;')],
  ['a swapped picture that failed never tried again',
    (s) => s.replace("var url = own === null && !el.__ventFed ? '' : el.__ventDressed || el.__ventFed || '';",
      "var url = own === null && !el.__ventFed ? '' : el.__ventFed || ''; if (el.__ventDressed) { setAddress(el, el.__ventDressed); return true; }")],
  ['an empty box drawn where a picture is gone', (s) => s.replace("nothing ? 'hidden' :", "nothing ? '' :")],
  ['a picture that failed left broken',
    (s) => s.replace("badPictures[failed] = pictureTicks;", 'return;')],
  ['a picture asked for again on screen',
    (s) => s.replace("probe.setAttribute('src', url);", "waiting[0].setAttribute('src', url);")],
  ['a picture that arrived not drawn',
    (s) => s.replace("probe.addEventListener('load', arrived);", '')],
  ['a failed picture never tried again',
    (s) => s.replace('    retryPictures();', '')],
  ['the picture in the file forgotten',
    (s) => s.replace("el.__ventFile = el.getAttribute('src') || '';", "el.__ventFile = '';")],
  ['the asset branch removed',
    (s) => s.replace(/\} else if \(parts\[0\] === 'asset'\) \{[\s\S]*?root = data\.asset \|\| \{\}; parts\.shift\(\);/, '} else if (false) {')],
  ['nested repeats not built',
    (s) => s.replace(/\n\s*repeat\(el, row, data\);/, '')],
  ['a marked template element skipped',
    (s) => s.replace(/if \(typeof root\.matches === 'function' && root\.matches\(selector\)\) out\.push\(root\);/, '')],
  ['string rows not addressable',
    (s) => s.replace('return { url: row, img: row, name: row };', 'return {};')],
  ['on_air.match no longer means match',
    (s) => s.replace("parts.shift(); /* legacy on_air */", '')],
  ['the table alias missing from the one list function',
    (s) => s.replace("if (what === 'standings') return data.teams || [];", '')],
  ['link options read case sensitively',
    (s) => s.replace('key.toLowerCase() === name', 'key === name')],
  ['the pin not passed to the feed',
    (s) => s.replace("['m', 'station']", '[]')],
  ['?always ignored',
    (s) => s.replace('next.hidden && !ALWAYS', 'next.hidden')],
  ['the reload guard removed',
    (s) => s.replace('if (!remember(stamp)) return;', '')],
  ['the wiring not applied again after build()',
    (s) => s.replace('applyBindings(data, true); /* after build */', '')],
  ['the page script allowed to overwrite a wired element',
    (s) => s.replace('if (reapply()) burst += 1; /* holds */', '')],
  ['no limit on two sides rewriting each other',
    (s) => s.replace('if (burst >= BURST) {', 'if (false) {')],
  ['a header taken for the row of a list build() draws',
    (s) => s.replace('return Boolean(rowsOf(el)) || ', 'return true || ')],
  ['a header removed once its class changes',
    (s) => s.replace('if ((host.__ventKeep || []).indexOf(child) !== -1) return true;', '')
      .replace('return !looksLikeRow(child, host.__ventBindTemplate);',
        'return signatureOf(child) !== signatureOf(host.__ventBindTemplate);')],
  ['an odd row kept on air',
    (s) => s.replace('return mine.some(function (c) { return theirs.indexOf(c) !== -1; });',
      "return mine.join(' ') === theirs.join(' ');")],
  ['a row copied while the file is still being read',
    (s) => s.replace("if (document.readyState === 'loading') return false;", '')],
  ['row parts read from the detached template',
    (s) => s.replace('el.__ventFields = fieldsIn(first,', 'el.__ventFields = fieldsIn(first.cloneNode(true),')],
  ['any write on the page counted against the wiring',
    (s) => s.replace('if (reapply()) burst += 1; /* holds */', 'burst += 1; reapply(); /* holds */')],
  ['a press left to reach the page',
    (s) => s.replace('event.stopPropagation(); /* pick */', '')
      .replace('if (event.stopImmediatePropagation) event.stopImmediatePropagation();', '')],
  ['a press found by the browser target alone',
    (s) => s.replace('var hit = pressedAt(event);', 'var hit = listedAt(event.target);')],
  ['messages taken from anybody',
    (s) => s.replace('if (event.source !== window.parent) return;', '')],
  ['the runtime listing its own nodes',
    (s) => s.replace('function isOwn(node) {', 'function isOwn(node) { return false;')],
  ['TRUE and FALSE written on air',
    (s) => s.replace("if (value === true || value === false) value = value ? (el.__ventWord || 'Yes') : ''; /* yes or no */", '')],
  ['the word taken from the copy alone',
    (s) => s.replace('if (word) target.__ventWord = word;', '')],
  ['a copied row left at the number its count started from',
    (s) => s.replace('followDrawn(el, b, built); /* parts nobody connected */', '')],
  ['a part left without its column head',
    (s) => s.replace('part.heading = headingOf(', "part.heading = '' && headingOf(")],
  ['a band across the row taking a column head',
    (s) => s.replace('return !off(mine, head.centre); }).length > 1', 'return !off(mine, head.centre); }).length > 99')],
  ['own words read from the feed',
    (s) => s.replace("b.field === 'own.words' ? String(b.words || '') : ", '')],
  ['the position wrapper ignored when an element is looked up',
    (s) => s.replace("if (document.getElementById('vent-sits')) {", 'if (false) {')],
  /* Looks and kit (inbox 725). Everything from here on is tried against the
     looks claims first. */
  ['kept rows built again',
    (s) => s.replace("host.getAttribute('data-vent-rows') === 'keep'", 'false')],
  ['rows kept that nobody asked to keep',
    (s) => s.replace("host.getAttribute('data-vent-rows') === 'keep' &&", '')],
  ['a kept row not filled',
    (s) => s.replace('return Boolean(host) && host !== root && root.contains(host);', 'return Boolean(host) && host !== root;')],
  ['a list inside a kept row not filled',
    (s) => s.replace('if (outer && root.contains(outer)) return;', 'if (outer) return;')],
  ['the kit not on the root until there is a document',
    (s) => s.replace(/applyVars\(\);(\r?\n)(\s*)if \(Object\.keys\(ASSET_FONTS\)/, 'whenReady(applyVars);$1$2if (Object.keys(ASSET_FONTS)')],
  ['words on the main colour not worked out',
    (s) => s.replace('return fits[0] ||', 'return list[0] ||')],
  ['an accent nobody can read kept',
    (s) => s.replace('contrast(now[0], now[1]) >= 3', 'true')],
  ['the looks stamp never sent back',
    (s) => s.replace("encodeURIComponent(looksStamp)", "''")],
  ['asset fonts left out of the one font writer',
    (s) => s.replace('var list = feedFonts.concat(ours);', 'var list = feedFonts;')],
  ["the show's kit beating the overlay's own",
    (s) => s.replace("? String(LOOKS.kit[key]) : (KIT[key] || '');", "&& !KIT[key] ? String(LOOKS.kit[key]) : (KIT[key] || '');")],
  ['a piece losing to the swap',
    (s) => s.replace('var to = overrides[name] ||', 'var to = (!swap && overrides[name]) ||')],
  ['a swap worked from what was last written',
    (s) => s.replace('var base = m && value === m.written && priority === m.priority ? m.base',
      'var base = m && !swap ? m.base')],
  ['alpha thrown away by a swap',
    (s) => s.replace('if (colour.a === null || colour.a >= 1) return to;', 'return to;')],
  ['strings and urls rewritten',
    (s) => s.replace(/var TOKEN = .*?;(\r?\n)/, 'var TOKEN = /#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})(?![0-9a-z_-])|rgba?\\([^()]*\\)/gi;$1')],
  ['a font face renamed',
    (s) => s.replace('if (r.style && r.type !== 5) visit(r);', 'if (r.style) visit(r);')],
  ['pieces moved with transform',
    (s) => s.replace("set('translate', moveBy(first.translate, dx, dy));", "set('transform', 'translate(' + dx + 'px,' + dy + 'px)');")],
  ['a piece staying on one row',
    (s) => s.replace('return node ? spread(node, ids) : [];', 'return node ? [node] : [];')],
  ['two sides of a scorebug taken for a list',
    (s) => s.replace('return rows && !openRows(rows) ? rows : null;', 'return rows;')],
  ['a rewritten element losing its look',
    (s) => s.replace('keepLooks(records);', '')],
  ['a row copied with its paint on',
    (s) => s.replace('if (!painted.length && !wrapped.length && !dressed.length) return;', 'return;')],
  ['the report sent with no looks',
    (s) => s.replace('elements: withLooks(rules)', 'elements: listed.map(function (e) { return e.out; })')],
  ['the palette naming the swapped colours',
    (s) => s.replace('var given = cascade(node, rules, true, pseudo);', 'var given = cascade(node, rules, false, pseudo);')],
  ['hidden nodes in the palette',
    (s) => s.replace('|| unseen(node)) return;', ') return;')],
  ['the palette not capped',
    (s) => s.replace("most(colours, 'value', 24)", "most(colours, 'value', 2400)")],
  ['a press without moving taken for a drag',
    (s) => s.replace('if (!drag.moving && Math.abs(byX) < 3 && Math.abs(byY) < 3) return;', '')
      .replace('if (drag && drag.moving) dragged = true;', 'if (drag) dragged = true;')],
  ['no snapping',
    (s) => s.replace('Math.abs(off) <= 8 &&', 'false &&')],
  ["the preview's scale ignored",
    (s) => s.replace('return drawn > 0 ? drawn : 1;', 'return 1;')],
  ['Shift no faster',
    (s) => s.replace('var step = event.shiftKey ? 10 : 1;', 'var step = 1;')],
  ['dragging outside the editor',
    (s) => s.replace('if (!editing || !outlined || typeof x', 'if (!outlined || typeof x')],
  ['looks taken from anybody',
    (s) => s.replace('if (event.source !== window.parent) return;', "if (event.source !== window.parent && (!event.data || event.data.type !== 'vent-looks')) return;")],
  ['any size of looks taken',
    (s) => s.replace('&& JSON.stringify(looks).length <= 32768', '')
      .replace('if (swaps > 40) fits = false;', '')],
  ['a shorthand left broken when a piece is cleared',
    (s) => s.replace('if (released && whole) {', 'if (false) {')],
  ["the script's own writes lost when the text is put back",
    (s) => s.replace('Object.keys(whole.theirs).forEach(', '[].forEach(')],
  ['the palette blind to variables',
    (s) => s.replace("var at = value.indexOf('var(');", 'var at = -1;')],
  ['a built in font on a piece with nothing behind it',
    (s) => s.replace('if (unserved(value)) {', 'if (false) {')],
  ['a swap to a built in font with nothing behind it',
    (s) => s.replace("return swap.behind[bareName(item)] ? to + ', ' + item : to;", 'return to;')],
  ['looks cleared before the first answer never heard of',
    (s) => s.replace("looksStamp = '-';", '')],
  ['every write given the whole pass, sheets and all',
    (s) => s.replace("var one = r.type === 'attributes' && !all;", 'all = rules = true; var one = false;')],
  ['a written element never painted again',
    (s) => s.replace('else repaint(work.elements);', '')],
  ['a sheet written by build() left in the designer\'s colours',
    (s) => s.replace('paintLooks(true);', 'paintLooks();')],
  ['a new style sheet left unread',
    (s) => s.replace('due.rules = due.rules || rules;', '')],
  ['the report blind while the overlay is off air',
    (s) => s.replace("if (off === 'hidden') root.visibility = '';", '')],
  ['a page with no looks painted anyway',
    (s) => s.replace('if (!painted.length && !wrapped.length && !dressed.length && !hasLooks()) return;',
      "document.documentElement.style.setProperty('--kit-touched', '1');")],
  ['a face in one file left to a false bold',
    (s) => s.replace("files[f.slot] === 1 ? '100 900' : ''", "''")],
  ['a given weight written over',
    (s) => s.replace("test(String(f.weight || '')) ? String(f.weight)", "test('') ? ''")],
];
/* Detail and added pieces (inbox 728, 729), tried against their own claims first. */
const detailFrom = breaks.length;
breaks.push(
  ['negative counts not from the end',
    (s) => s.replace('var from = at.from < 0 ? count + 1 + at.from : at.from;', 'var from = at.from;')],
  ['letters counted a code point at a time',
    (s) => s.replace('if (typeof Intl === \'object\' && Intl.Segmenter) {', 'return Array.from(text); if (0) {')],
  ['spaces counted as letters',
    (s) => s.replace("if (/^\\s+$/.test(g)) { inWord = false; return -1; }", "if (/^\\s+$/.test(g)) inWord = false;")],
  ['words matched with their capitals',
    (s) => s.replace("g.normalize('NFC').toLowerCase()", 'g')],
  ['the earlier part winning',
    (s) => s.replace('run.parts.forEach(', 'run.parts.slice().reverse().forEach(')],
  ['parts wrapped again on every paint',
    (s) => s.replace('if (styles.length && standing(el, key)) return;', '')],
  ['the design\'s span rules reaching our parts',
    (s) => s.replace("span.setAttribute('style', 'all: unset')", "span.setAttribute('style', '')")],
  ['a part losing its lift, slant and ground',
    (s) => s.replace("set('position', 'relative'); set('top', css.top);", '').replace("'font-weight', 'font-style'", "'font-weight'")
      .replace("if (css.fill && !svg) set(", 'if (0) set(')],
  ['a gradient painted over the box',
    (s) => s.replace("set('background-clip', 'text');", '')],
  ['a ground clipped away with its gradient',
    (s) => s.replace('if (css.fill) inner = span.appendChild(newSpan(false));', '')],
  ['one stop taken for a gradient',
    (s) => s.replace('stops.length < 2', 'stops.length < 1')],
  ['a gradient running the wrong way',
    (s) => s.replace("['x2', 0.5 + x], ['y2', 0.5 - y]", "['x2', 0.5 - x], ['y2', 0.5 + y]")],
  ['a gradient on a box not drawn',
    (s) => s.replace("} else if (fill) set('background-image', fill.css);", '}')],
  ['a shape with no stroke',
    (s) => s.replace("if (stroke) set('stroke'", 'if (0) set(\'stroke\'')],
  ['HTML spans put inside an SVG',
    (s) => s.replace("var svg = Boolean(parent.ownerSVGElement) || parent.localName === 'svg';", 'var svg = false;')],
  ['a flex box split into columns',
    (s) => s.replace('/flex|grid/.test(', '/never/.test(')],
  ['the words of a part lost to the report',
    (s) => s.replace('else if (isPart(n)) runs[runs.length - 1] += n.textContent;', 'else if (isPart(n)) return;')],
  ['our spans counted by wiring',
    (s) => s.replace('else if (!isOwn(child) && !isPart(child)) out.push(child);', 'else if (!isOwn(child)) out.push(child);')],
  ['a path looked up through our spans by the browser',
    (s) => s.replace('return wrapped.length > 0 &&', 'return false &&')],
  ['words the script writes left plain',
    (s) => s.replace('var holder = !all && r.type !== \'attributes\' ? partsHolder(r.target) : null;', 'var holder = null;')],
  ['a write into our chunk thrown away',
    (s) => s.replace('m.orig.nodeValue = c[0].nodeValue;', '')],
  ['the set aside node not watched',
    (s) => s.replace('if (observer) observer.observe(orig, { characterData: true });', '')],
  ['cleared parts left as split nodes',
    (s) => s.replace('if (!styles.length && !el.__ventParts) return;', 'if (!styles.length) return;')],
  ['a row copied with its parts on',
    (s) => s.replace("wrapped.slice().forEach(function (el) { if (root.contains(el)) unwrap(el); }); /* parts first */", '')],
  ['the outer piece splitting the inner one\'s words',
    (s) => s.replace('|| anothers(orig, el)) return;', ') return;')],
  ['the outer piece not giving its words up',
    (s) => s.replace('round.forEach(unwrap);', '')],
  ['a piece\'s swap reaching only itself',
    (s) => s.replace("Array.prototype.slice.call(el.querySelectorAll('*'))).forEach(function (one) {", '[]).forEach(function (one) {')],
  ['a piece\'s swap ignored',
    (s) => s.replace('pieceSwap(el, one.swap, one.top === el, set);', '')],
  ['no shapes for the editor',
    (s) => s.replace('message.shapes = ', 'message.none = ')],
  ['no palette with the chosen piece',
    (s) => s.replace('if (editing) picked.palette = paletteFor(outlined);', '')],
  ['no palette for one chosen from the list',
    (s) => s.replace("tell({ type: 'vent-palette',", "tell({ type: 'vent-none',")],
  ['added pieces never drawn',
    (s) => s.replace('var list = LOOKS.added.slice()', 'var list = [].slice()')],
  ['behind drawn above',
    (s) => s.replace("(over ? '2147482000' : '-1')", "'2147482000'")],
  ['the layer counted as a div of the design',
    (s) => s.replace("document.createElement('vent-added-layer')", "document.createElement('div')")
      .replace("if (!node || node.nodeType !== 1) return false;", "if (!node || node.nodeType !== 1 || String(node.getAttribute('data-vent-own')).indexOf('added') === 0) return false;")],
  ['an added piece not a piece',
    (s) => s.replace('|| ADDED_PATH.test(selector))) return [];', ')) return [];')],
  ['the file\'s swap rewriting an added piece',
    (s) => s.replace('mine ? null : swap', 'swap')],
  ['a broken picture left on screen',
    (s) => s.replace('|| (img && !img.__ventUrl)', '')],
  ['no word of how far a picture is stretched',
    (s) => s.replace('out.natural = [img.naturalWidth, img.naturalHeight];', '')],
  ['added pieces not listed',
    (s) => s.replace('addedEntries(list, false);', '')],
  ['no corners to size by',
    (s) => s.replace('    placeHandles();\n', '').replace('    placeHandles();\r\n', '')],
  ['a corner dragging moves instead',
    (s) => s.replace('if (startSize(x, y)) return;', '')],
  ['the far corner moving too',
    (s) => s.replace('left ? drag.from[0] + drag.from[2] - w : drag.from[0]', 'drag.from[0]')],
  ['corners outside the editor',
    (s) => s.replace('var row = editing ? addedRow(outlined) : null;', 'var row = addedRow(outlined);')],
  ['a removed piece left behind',
    (s) => s.replace('delete ADDED[id];', '').replace('if (ADDED[id].parentElement) ADDED[id].parentElement.removeChild(ADDED[id]);', '')],
  ['any number of pieces taken',
    (s) => s.replace('looks.added.length <= 40', 'true')],
  ['wiring ignored by an added piece',
    (s) => s.replace('return b.selector === selector; })[0];', 'return false; })[0];')],
  ['wired and empty falling back',
    (s) => s.replace('if (!wired || showing) {', 'if (!value || showing) {')],
  ['a group never followed',
    (s) => s.replace('setInterval(followGroups, 100);', '').replace('    followGroups();\n', '').replace('    followGroups();\r\n', '')],
  ['the piece\'s animation not copied',
    (s) => s.replace('var twin = node.animate(', 'var twin = null && node.animate(')],
  ['the copy started from the beginning',
    (s) => s.replace('twin.currentTime = a.currentTime;', '')],
  ['a fade not followed',
    (s) => s.replace('opacity *= Number(look.opacity);', 'opacity *= 1;')],
  ['the kit\'s logos never read',
    (s) => s.replace('KIT_LOGOS = raw && isMap(raw.logos) ? raw.logos : {};', '')],
  ['an empty kit logo leaving the design\'s picture',
    (s) => s.replace('if (/^kit:/.test(p.picture) && !picture) {', 'if (false) {')],
  ['added while the file is still arriving',
    (s) => s.replace("if (!document.body || document.readyState === 'loading') return;", 'if (!document.body) return;')],
);
const addedFrom = breaks.findIndex((b) => b[0] === 'added pieces never drawn');

breaks.push(
  ['new clock words left without their parts',
    (s) => s.replace('if (words.textContent !== said && node.__ventWant) applyParts(node, node.__ventWant);', '')],
  ['a still clock rewritten each second',
    (s) => s.replace('if (el.textContent !== time) el.textContent = time;', 'el.textContent = time;')],
  ['a gradient made for every span',
    (s) => s.replace('var node = gradients[paint.css];', 'var node = null;').replace('function prunePaints() {', 'function prunePaints() { return;')],
  ['an unworn gradient kept',
    (s) => s.replace('function prunePaints() {', 'function prunePaints() { return;')],
  ['the space between flex items wrapped',
    (s) => s.replace(/if \(\/\^\[[^\n]*&& holdsBoxes\(parent\)\) return;/, '')],
  ['a contents box not looked through',
    (s) => s.replace("look && look.display === 'contents'", 'false')],
  ['a studio font given a weight range',
    (s) => s.replace("var weight = i < feedFonts.length ? ''", "var weight = false ? ''")
      .replace('ours.forEach(function (f) { files', 'list.forEach(function (f) { files')],
  ['a write to our first span lost',
    (s) => s.replace('if (fresh[0].nodeType === 1) writesThrough(fresh[0], orig);', '')],
  ['more than 40 served pieces drawn',
    (s) => s.replace('.filter(fitsAdded).slice(0, 40)', '.filter(fitsAdded)')],
  ['more than 6 stops drawn',
    (s) => s.replace('value.stops.slice(0, 6)', 'value.stops')],
  ['a kit logo address not checked',
    (s) => s.replace('if (/^(\\/|https?:|data:image\\/)/.test(logo)) return', 'if (logo) return')],
  ['an added address not anchored at the start',
    (s) => s.replace('var ADDED_PATH = /^', 'var ADDED_PATH = /')],
  ['an added address not anchored at the end',
    (s) => s.replace('(a\\d{1,6})"\\]$/;', '(a\\d{1,6})"\\]/;')],
  ['a removed piece remembered',
    (s) => s.replace('delete ADDED[id];', '')],
  ['a lost partner not said',
    (s) => s.replace('out.lost_group = true;', 'out.lost_group = false;')],
  ['a swapped studio file not heard',
    (s) => s.replace('lastData.assets = data.assets;', '')],
  ['sample words on air', (s) => s.replace('    markYours();', '')],
  ['a made up match on stream',
    (s) => s.replace('if (framed && window.addEventListener)', 'if (window.addEventListener)')
      .replace('if (event.source !== window.parent) return;', '')
      .replace('if (!framed || !sample) return;', 'if (!sample) return;')],
  ['names from the file on air before the feed answers', (s) => s.replace('body{opacity:0!important}', '')],
  ['a file in the program link taken for the editor', (s) => s.replace(" && option('air') === null", '')],
  ['a hold decided before the design has been read', (s) => s.replace("  if (!framed) {\n    waitingFirst", "  if (!framed && showsOurs()) {\n    waitingFirst").replace("  if (!framed) {\r\n    waitingFirst", "  if (!framed && showsOurs()) {\r\n    waitingFirst")],
  ['a design of somebody else never let go', (s) => s.replace('if (!showsOurs()) firstAnswer();', '')],
  ['a design never shown after the feed answered', (s) => s.replace('    firstAnswer();\n', '').replace('    firstAnswer();\r\n', '')],
  ['the studio blank until the feed answers', (s) => s.replace(/if \(!framed\) \{(\r?\n\s+waitingFirst)/, 'if (true) {$1')],
  ['the made up match kept over the real one',
    (s) => s.replace('if (blank(data[key])) data[key]', 'if (true) data[key]')],
  ['typed words still held back', (s) => s.replace('waiting(el, !wired.some(', 'waiting(el, true || !wired.some(')],
);

// One break, in a process of its own: 0 caught, 1 not caught or not applied.
const only = process.argv.find((a) => a.startsWith('--break='));
if (only) {
  const [what, breakIt] = breaks[Number(only.split('=')[1])];
  const broken = breakIt(source);
  if (broken === source) {
    console.error('SELF-TEST could not apply the break: ' + what);
    process.exit(1);
  }
  /* The first group that fails is proof enough, so the likely one goes first:
     most of a run is waiting on timers. */
  const groups = [async (src) => check(await run(src)), checkFirstAnswer, checkMatch, checkWiring, checkColumns];
  const looksFirst = breaks.findIndex((b) => b[0] === 'the kit not on the root until there is a document');
  const index = Number(only.split('=')[1]);
  if (index >= looksFirst) groups.unshift(checkLooks); else groups.push(checkLooks);
  if (index >= addedFrom) groups.unshift(checkAdded, checkDetail);
  else if (index >= detailFrom) groups.unshift(checkDetail, checkAdded);
  else groups.push(checkDetail, checkAdded);
  let failures = [];
  try {
    for (const group of groups) {
      failures = await group(broken);
      if (failures.length) break;
    }
  } catch (error) {
    failures = [String(error)];
  }
  if (failures.length === 0) {
    console.error('SELF-TEST passed a runtime with ' + what + ' - this checker proves nothing');
    process.exit(1);
  }
  console.log('caught: ' + what + ' (' + failures.length + ' claim(s) failed)');
  process.exit(0);
}

// Most of a run is waiting on timers, so several go side by side.
let bad = 0;
let next = 0;
const me = fileURLToPath(import.meta.url);
async function worker() {
  while (next < breaks.length) {
    const i = next;
    next += 1;
    const code = await new Promise((done) => {
      spawn(process.execPath, [me, '--self-test', '--break=' + i], { stdio: 'inherit' })
        .on('close', done).on('error', () => done(1));
    });
    if (code !== 0) bad += 1;
  }
}
/* VENT_CHECK_JOBS lowers it on a machine that is shared. */
await Promise.all(Array.from({ length: Number(process.env.VENT_CHECK_JOBS) || 12 }, worker));

if (bad) process.exit(1);
console.log('self-test: every deliberate break was caught (' + breaks.length + ')');
