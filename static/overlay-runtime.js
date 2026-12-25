/* The V-ENT overlay runtime.
 *
 * Injected ahead of an uploaded overlay's own scripts by `serve_overlay`. It
 * fetches the tournament, fills anything marked as data, and keeps doing so
 * while the browser source is open.
 *
 * The question this answers: can ANY html file uploaded here be driven by live
 * data. Not quite, and the edge is the design. A file containing
 * `<div>ALIEN X</div>` cannot be driven, because nothing can know whether that
 * is a team name or a word in the artwork, and guessing rewrites the wrong text
 * on air. So the file says which bits are data, with one attribute:
 *
 *     <div data-vent="team.name"></div>
 *     <img data-vent-src="team.logo">
 *     <span data-vent="team.won">0</span>
 *     <tbody data-vent-repeat="standings">
 *       <tr>
 *         <td data-vent="place"></td>
 *         <td data-vent="name"></td>
 *         <td data-vent="won"></td>
 *       </tr>
 *     </tbody>
 *     <div data-vent-show="team.won">Only drawn when they have won something</div>
 *     <div data-vent-yours-group><b data-vent-yours>Name of your guest</b></div>
 *
 * `data-vent-yours` marks sample words only the organiser can give: they are
 * never shown on air until somebody has wired them or typed their own. A
 * `data-vent-yours-group` round them (the plate) goes with them when every one
 * inside is still waiting.
 *
 * A file that instead defines `window.build()` and reads `window.VENT` gets
 * that object and has `build()` called for it, which is how a scripted overlay
 * like the KON10DR pack is driven with a fifteen-line adapter.
 *
 * Which team the overlay is about comes from its own `?t=TAG`, untouched, so a
 * file written for another system keeps working the way its author expects.
 * `?m=` (a match id, `final`, `third`) and `?station=` pin the match shown;
 * `?always` keeps the page visible; `?s=` names a broadcast. Every option name
 * is read case blind.
 *
 * `data-kit` and `data-looks` (and later the state answer) carry the show's
 * colours and fonts and what an organiser changed on this overlay; they are
 * applied beside the file, and a page with neither is not touched.
 *
 * In the studio's wiring screen the page sits in a frame, and then (only then)
 * it also reports what it drew that can carry data, lets the organiser press an
 * element to choose it, and answers what each field reads now.
 */
(function () {
  'use strict';

  var tag = document.getElementById('vent-overlay-runtime');
  var FEED = tag && tag.getAttribute('data-feed');
  var EVERY = Number((tag && tag.getAttribute('data-every')) || 4000);
  if (!FEED) return;

  var lastVersion = null;

  /* Sitting in a frame means the studio's wiring screen is showing us. A page
     open as a browser source in OBS is the top window. The program link frames
     us too and is on air, so it says so: `?air=1`. */
  var framed = Boolean(window.parent && window.parent !== window) && option('air') === null;

  /* One option off this page's own address, its name read case blind: `?M=223`
     on air is `?m=223` (it failed at the Challengers Cup). null when absent,
     '' for one written with no value. */
  function option(name) {
    var found = null;
    new URLSearchParams(location.search).forEach(function (value, key) {
      if (found === null && key.toLowerCase() === name) found = value;
    });
    return found;
  }

  /* `?always`: the page stays visible even when its card says off air. */
  var ALWAYS = (function () {
    var value = option('always');
    return value !== null && !/^(0|false|off)$/i.test(value);
  })();

  /* The match or station this link is pinned to goes on to the feed, so the
     SERVER resolves it and answers `match` and `next`. */
  var FEED_URL = (function () {
    var passed = ['m', 'station'].map(function (name) {
      var value = option(name);
      return value ? name + '=' + encodeURIComponent(value) : '';
    }).filter(Boolean).join('&');
    if (!passed) return FEED;
    return FEED + (FEED.indexOf('?') === -1 ? '?' : '&') + passed;
  })();

  /* Opened with no `?s=`, the page follows the tournament's live broadcast
     (inbox 695). The server chose the feed when the page loaded; the public
     feed says only whether a broadcast is live, because a broadcast's token is
     the credential for its own feed. So the page asks the server again, with a
     reload, when a broadcast starts while it reads the public feed, or when
     the broadcast it follows ends (rather than blanking on `retired`). At most
     once a minute per page, so a race can never become a loop. */
  var FOLLOW = tag && tag.getAttribute('data-follow') === '1';
  var ON_BROADCAST = FEED.indexOf('/studio/') !== -1;
  function followMoved(data) {
    if (!FOLLOW || !data) return false;
    var moved = ON_BROADCAST
      ? Boolean(data.session && data.session.retired)
      : data.broadcast_live === true;
    if (!moved) return false;
    var key = 'vent-follow:' + location.pathname;
    var last = 0;
    try { last = Number(window.sessionStorage.getItem(key) || 0); } catch (e) { /* private mode */ }
    /* Inside the guard: the public feed is still right, so it is drawn; a
       broadcast that ended keeps its last frame rather than blanking, and
       the reload happens on the first poll after the minute. */
    if (Date.now() - last < 60000) return ON_BROADCAST;
    try { window.sessionStorage.setItem(key, String(Date.now())); } catch (e) { /* private mode */ }
    location.reload();
    return true;
  }

  /* Which team this overlay is about. The overlay's own convention wins: `?t=`
     is what every pack I have seen uses, and rewriting it would break files
     that already work. */
  function wantedTag() {
    return String(option('t') || option('team') || '').toUpperCase();
  }

  /* `team.name` out of the data, with the row's own fields addressable bare so
     a repeat can say `name` rather than `team.name`. */
  function clockText(data) {
    /* No clock is not a clock at nought: a feed without one leaves it empty. */
    var c = data && data.clock;
    if (!c) return '';
    var seconds = Number(c.seconds || 0);
    if (c.running && data.__fetchedAt) {
      var gone = (Date.now() - data.__fetchedAt) / 1000;
      seconds = c.mode === 'down' ? Math.max(0, seconds - gone) : seconds + gone;
    }
    seconds = Math.floor(seconds);
    var m = Math.floor(seconds / 60);
    var sec = seconds % 60;
    return (m < 10 ? '0' : '') + m + ':' + (sec < 10 ? '0' : '') + sec;
  }

  function read(path, scope, data) {
    var parts = String(path).split('|')[0].trim().split('.');
    var root;
    /* `on_air.match.x` and `on_air.next.x` are the old names of `match.x` and
       `next.x`, for marked and wired elements alike. The raw `on_air` object a
       script reads is left as the server sent it. */
    if (parts[0] === 'on_air' && parts.length > 1 && (parts[1] === 'match' || parts[1] === 'next')) {
      parts.shift(); /* legacy on_air */
    }
    /* The clock the operator runs (B8), worked out here so it ticks every
       second rather than every poll. */
    if (parts[0] === 'clock' && parts[1] === 'text' && parts.length === 2) return clockText(data);
    if (parts.length === 1) {
      /* Inside a repeat, `scope` is the row and a bare field means that row's
         own field, which is the documented rule. At the top level `scope` is
         null, and this used to fall back to an empty object, so a bare name
         anywhere outside a repeat resolved to '' silently for ever. Falling
         back to the feed root instead means a bare name means what a reader
         would expect it to mean in both places. */
      root = scope || data;
    } else if (parts[0] === 'tournament') {
      root = data.tournament; parts.shift();
    } else if (parts[0] === 'team') {
      root = data.__team || {}; parts.shift();
    } else if (parts[0] === 'player') {
      root = (data.__team && data.__team.players && data.__team.players[0]) || {};
      parts.shift();
    } else if (parts[0] === 'asset') {
      /* Whatever the organiser assigned that name to in the studio's media
         library. Always read from the feed and never from the row, so
         `asset.hero` means the same thing inside a repeat as outside one.
         Without this branch it fell to the `scope || data` case below and
         resolved to '' inside every repeat, which is the silent kind of wrong
         that is discovered on air. */
      root = data.asset || {}; parts.shift();
    } else if (parts[0] === 'match' || parts[0] === 'next' || parts[0] === 'last') {
      /* The match this link shows, from the feed root, inside a repeat too,
         unless the row has that key itself (a station row's `next`). */
      var own = scope && Object.prototype.hasOwnProperty.call(scope, parts[0])
        && typeof scope[parts[0]] === 'object';
      root = own ? scope : data;
    } else {
      root = scope || data;
    }
    var value = root;
    for (var i = 0; i < parts.length; i += 1) {
      if (value === null || value === undefined) return '';
      value = value[parts[i]];
    }
    return value === null || value === undefined ? '' : value;
  }

  /* Everything under `root` carrying `selector`, and `root` itself when it
     carries it too.

     `querySelectorAll` only ever descends, so a repeat whose template IS the
     marked element - `<div data-vent-repeat="pictures"><img data-vent-src="url">`
     - had its rows cloned and then never filled. Nothing errored: the overlay
     drew the right number of empty images. */
  function within(root, selector) {
    var out = [];
    if (typeof root.matches === 'function' && root.matches(selector)) out.push(root);
    root.querySelectorAll(selector).forEach(function (el) { out.push(el); });
    return out;
  }

  /* A yes or no reads as the designer's own word, or as nothing: a stream says
     QUALIFIED, never TRUE. The word is kept before anything is written over it. */
  function setText(el, value) {
    if (el.__ventWord === undefined) el.__ventWord = el.textContent.trim();
    if (value === true || value === false) value = value ? (el.__ventWord || 'Yes') : ''; /* yes or no */
    /* A row's score is two numbers in a list, and is read as a score. */
    if (Array.isArray(value)) value = value.join(value.length === 2 && !value.some(isNaN) ? ' : ' : ', ');
    var next = String(value === null || value === undefined ? '' : value);
    if (el.textContent !== next) el.textContent = next;
  }

  /* A picture on air is the right one, the design's own, or nothing (B8, 24
     December 2026). With no value a marked picture used to keep what it had, so
     the last player's face stayed over the next player's name; and one that did
     not load drew the browser's broken picture box. `own` is what the file came
     with. An address that failed is tried again on the clock below: a sponsor
     wall whose data never moves is never redrawn. */
  var badPictures = {};
  var failedPictures = [];
  var pictureTicks = 0;
  var dressed = []; /* pictures the looks have swapped */
  /* Hidden or drawn: an added piece says how for itself, a wired picture has
     no picture of its own to fall back on, a marked one is always on screen. */
  function pictureSeen(el) {
    if (el.__ventShowPicture) el.__ventShowPicture();
    else if (el.__ventOwnPicture === null) el.style.visibility = el.__ventUrl ? '' : 'hidden';
  }
  /* Every second. An address that failed is asked for again every ten, once,
     by a picture nobody sees: what is on screen does not blink while it is asked. */
  function retryPictures() {
    pictureTicks += 1;
    failedPictures = failedPictures.filter(function (el) {
      return badPictures[el.__ventAsked] !== undefined && document.documentElement.contains(el);
    });
    Object.keys(badPictures).forEach(function (url) {
      var waiting = failedPictures.filter(function (el) { return el.__ventAsked === url; });
      if (!waiting.length) { delete badPictures[url]; return; }
      if (pictureTicks - badPictures[url] < 10) return;
      badPictures[url] = pictureTicks;
      var probe = document.createElement(waiting[0].tagName);
      var arrived = function () {
        delete badPictures[url];
        failedPictures.forEach(function (el) {
          if (el.__ventAsked !== url) return;
          drawPicture(el);
          pictureSeen(el);
        });
      };
      probe.addEventListener('load', arrived);
      probe.addEventListener('loadeddata', arrived);
      probe.setAttribute('src', url);
    });
  }
  /* The address on the element. The old one is taken off first: a browser goes
     on drawing the last picture until the next has loaded, which is the last
     player's face under the next player's name. A video is told to let go. */
  function setAddress(el, next) {
    var now = el.getAttribute('src');
    if ((now || '') === next && (now !== null || !next)) return;
    if (now !== null) el.removeAttribute('src');
    if (next) el.setAttribute('src', next);
    else if (el.localName === 'video' && el.load) el.load();
  }
  /* What the file came with, read before anything of ours is written. */
  function fileAddress(el) {
    if (el.__ventFile === undefined) el.__ventFile = el.getAttribute('src') || '';
    return el.__ventFile;
  }
  /* What the feed says goes here. */
  function showPicture(el, url, own) {
    fileAddress(el);
    el.__ventFed = url;
    el.__ventOwnPicture = own;
    return drawPicture(el);
  }
  /* What the looks put here instead, or nothing. */
  function dressPicture(el, url) {
    if (!url && !el.__ventDressed) return;
    if (el.__ventOwnPicture === undefined) el.__ventOwnPicture = fileAddress(el);
    el.__ventDressed = url;
    if (url && dressed.indexOf(el) === -1) dressed.push(el);
    if (!url) dressed = dressed.filter(function (one) { return one !== el; });
    drawPicture(el);
    pictureSeen(el);
  }
  /* A picture with a size and no address is drawn by the browser as an empty
     box, on air as well (seen 25 December 2026 with a logo that was gone). The
     editor keeps the box: it is the only thing there to press. */
  function nothingToDraw(el, nothing) {
    if (nothing === Boolean(el.__ventNothing)) return;
    if (nothing) el.__ventSeenBefore = el.style.visibility;
    el.__ventNothing = nothing;
    el.style.visibility = nothing ? 'hidden' : el.__ventSeenBefore || '';
  }
  /* The one place an address is chosen: the looks, else the feed, else the
     file's own. Wired and empty is nothing, whatever the looks say. */
  function drawPicture(el) {
    var own = el.__ventOwnPicture;
    var url = own === null && !el.__ventFed ? '' : el.__ventDressed || el.__ventFed || '';
    el.__ventAsked = url;
    if (url && badPictures[url] !== undefined) {
      if (failedPictures.indexOf(el) === -1) failedPictures.push(el);
      url = '';
    }
    el.__ventUrl = url;
    if (!el.__ventWatched) {
      el.__ventWatched = true;
      el.addEventListener('error', function () {
        var failed = el.getAttribute('src');
        if (!failed || failed !== el.__ventUrl) return;
        badPictures[failed] = pictureTicks;
        drawPicture(el);
        pictureSeen(el);
      });
    }
    setAddress(el, url || own || '');
    nothingToDraw(el, !framed && el.localName === 'img' && own === '' && !url && !el.__ventShowPicture);
    return Boolean(url);
  }

  /* Inside a repeat of `root`'s own: that repeat fills it. A row kept from the
     last draw sits in a repeat itself, and that one is above `root`. */
  function inRepeat(el, root) {
    var host = el.closest('[data-vent-repeat]');
    return Boolean(host) && host !== root && root.contains(host);
  }

  function fill(root, scope, data) {
    /* Text. Only written when it differs, so an overlay mid-animation is not
       restarted four times a minute by a value that did not move. */
    within(root, '[data-vent]').forEach(function (el) {
      if (inRepeat(el, root)) return;
      setText(el, read(el.getAttribute('data-vent'), scope, data));
    });

    within(root, '[data-vent-src]').forEach(function (el) {
      if (inRepeat(el, root)) return;
      showPicture(el, String(read(el.getAttribute('data-vent-src'), scope, data)), fileAddress(el));
    });

    /* Drawn only when there is something to draw. A zero, an empty string and a
       missing value are all "nothing", because on a stream an empty box is
       worse than an absent one. */
    within(root, '[data-vent-show]').forEach(function (el) {
      var value = read(el.getAttribute('data-vent-show'), scope, data);
      var on = !(value === '' || value === 0 || value === false);
      el.style.display = on ? '' : 'none';
    });
  }

  /* A row of a repeat is usually an object. `pictures` is a list of URLs, and
     a bare string has no fields to address, so it is given the two names a
     designer would reach for. */
  function row_of(row) {
    if (typeof row !== 'string') return row;
    return { url: row, img: row, name: row };
  }

  /* Which rows a list name means. ONE answer, for the marked repeat and the
     wired one: two answers is how a wired `standings` list emptied the table
     (the feed calls it `teams`). A dotted name, `groups.0.rows` or
     `knockout.rounds.1.matches`, is read from the feed. */
  function rowsFor(what, scope, data) {
    if (scope && Array.isArray(scope[what])) return scope[what];
    if (what === 'players') return (data.__team && data.__team.players) || [];
    if (what === 'standings') return data.teams || [];
    var found = what.indexOf('.') !== -1 ? read(what, null, data) : data[what];
    return Array.isArray(found) ? found : [];
  }

  function repeat(root, scope, data) {
    root.querySelectorAll('[data-vent-repeat]').forEach(function (host) {
      /* A repeat inside another repeat belongs to its row, and is filled when
         that row is built. Filling it here as well would read it from the
         wrong place, and would corrupt the template the outer repeat caches
         from its first child. */
      var outer = host.parentElement && host.parentElement.closest('[data-vent-repeat]');
      if (outer && root.contains(outer)) return;

      var what = host.getAttribute('data-vent-repeat');
      /* Inside a row, a repeat over one of that row's own lists: a player's
         `pictures`, say. The row wins, because a name that exists on the row
         cannot have meant the one at the top of the feed. */
      var rows = rowsFor(what, scope, data);

      /* The first child is the template, kept off-screen rather than removed,
         so the file remains something a designer can open and edit. */
      if (!host.__ventTemplate) {
        unpaint(host);
        var first = host.firstElementChild;
        if (!first) return;
        host.__ventTemplate = first.cloneNode(true);
      }
      /* `data-vent-rows="keep"`: the rows stay and are filled where they are, so
         an entrance runs once and not at every score. Asked for, because a
         page's own script may count on fresh rows. */
      var kept = host.__ventRowsKept;
      if (host.getAttribute('data-vent-rows') === 'keep' && kept && kept.length === rows.length
          && kept.length === host.children.length
          && kept.every(function (el, i) { return host.children[i] === el; })) {
        rows.forEach(function (raw, i) {
          fill(kept[i], row_of(raw), data);
          repeat(kept[i], row_of(raw), data);
        });
        return;
      }
      host.__ventRowsKept = kept = [];
      host.innerHTML = '';
      rows.forEach(function (raw) {
        var row = row_of(raw);
        var el = host.__ventTemplate.cloneNode(true);
        fill(el, row, data);
        /* Still detached, so a repeat inside it has no outer host above it and
           is built here with this row as its scope. */
        repeat(el, row, data);
        host.appendChild(el);
        kept.push(el);
      });
    });
  }

  /* Every font the organiser uploaded, declared as a family named by its slot.

     CEO, 3 September 2026, asking whether fonts should be uploaded to the
     studio or carried inside the HTML file: both. This is the studio half. A
     designer writes `font-family: 'hero'` and the organiser decides later what
     hero is, with no URL to paste and nothing to base64.

     The other half needs nothing from here: a font inlined as a data URI is
     part of the file and always works, which is why it stays the safe default.

     Written once and only when the list changes. A stylesheet rebuilt every
     four seconds would make a browser re-evaluate every rule on the page for
     six hours. */
  var fontsWritten = '';
  var feedFonts = [];

  /* `fonts` is the feed's list; called bare, only the looks' fonts moved. */
  function writeFonts(fonts) {
    if (arguments.length) feedFonts = fonts || [];
    var ours = fontFiles();
    var list = feedFonts.concat(ours);
    var key = list.map(function (f) { return f.slot + ':' + f.url; }).join('|');
    if (key === fontsWritten) return;
    fontsWritten = key;

    var style = document.getElementById('vent-overlay-fonts');
    if (!style) {
      style = document.createElement('style');
      style.id = 'vent-overlay-fonts';
      /* Ahead of the overlay's own styles, so the file can still override
         anything here. It is their design. */
      document.head.insertBefore(style, document.head.firstChild);
    }
    var files = {};
    ours.forEach(function (f) { files[f.slot] = (files[f.slot] || 0) + 1; });
    style.textContent = list.map(function (f, i) {
      /* A look's or the kit's face that is one file answers every weight, or
         the browser fakes the bold; a weight that is given stays. The feed's
         own studio fonts are declared as they always were. */
      var weight = i < feedFonts.length ? ''
        : /^(normal|bold|[1-9]00( [1-9]00)?)$/.test(String(f.weight || '')) ? String(f.weight)
          : files[f.slot] === 1 ? '100 900' : '';
      /* The slot is already restricted to letters, digits and underscores at
         upload, so it cannot carry a quote out of a font name and into CSS. */
      return "@font-face{font-family:'" + f.slot + "';src:url('" + f.url
        + "') format('" + f.format + "');" + (weight ? 'font-weight:' + weight + ';' : '')
        + 'font-display:swap;}';
    }).join('\n');
  }

  /* -----------------------------------------------------------------------
     Text layers: words an operator put on top of somebody else's design.

     CEO, 4 September 2026, inbox row 52: "also should be able to add text,
     change the font size, color, position, animation of that text also on any
     overlay".

     Handed over in `data-layers` on this script's own tag, which the server
     writes ONLY when the overlay has at least one. **A file with no layers is
     served and drawn exactly as it was**: no attribute, so `readLayers` gives
     an empty list, so nothing below ever runs. No container, no stylesheet, no
     class, nothing appended. That is not a nicety. This is a designer's file,
     opened once at a venue and left running for six hours, and the only safe
     thing to add when there is nothing to add is nothing.

     Everything is measured in pixels at 1920x1080, the raster the rest of the
     studio uses, against a unit that scales with the source: a browser source
     opened 1280 wide draws a 64px caption at 42px, which is what somebody who
     typed 64 meant.

     The entry and exit animations are one shot. Nothing here loops, breathes
     or glows: a graphic that moves on its own is a graphic the audience looks
     at instead of the match. `prefers-reduced-motion` is deliberately NOT
     consulted, and that is the one place this differs from the rest of the
     platform. The preference belongs to whoever is at the machine RENDERING
     the stream, and honouring it would silently stop every caption animating
     for an operator who set it for their own desktop, in front of an audience
     who never expressed it. ----------------------------------------------- */

  var ANCHOR = {
    top_left: 'left:0;top:0;',
    top_centre: 'left:50%;top:0;',
    top_right: 'right:0;top:0;',
    middle_left: 'left:0;top:50%;',
    centre: 'left:50%;top:50%;',
    middle_right: 'right:0;top:50%;',
    bottom_left: 'left:0;bottom:0;',
    bottom_centre: 'left:50%;bottom:0;',
    bottom_right: 'right:0;bottom:0;'
  };

  /* Pulling the box back onto its own anchor. Kept apart from the operator's
     nudge, which is a second translate, so one cannot eat the other. */
  var CENTRING = {
    top_centre: '-50%, 0',
    centre: '-50%, -50%',
    bottom_centre: '-50%, 0',
    middle_left: '0, -50%',
    middle_right: '0, -50%'
  };

  var FAMILY = {
    house: "'ClashGrotesk','Clash Grotesk',system-ui,sans-serif",
    condensed: "'Barlow Condensed',system-ui,sans-serif",
    display: "'Monument Extended',system-ui,sans-serif",
    accent: "'Astronum',system-ui,sans-serif"
  };

  var ENTRY = {
    rise: 'ventLayerRise', fade: 'ventLayerFade',
    slide_left: 'ventLayerInLeft', slide_right: 'ventLayerInRight', none: null
  };
  var EXIT = {
    fade: 'ventLayerOutFade', drop: 'ventLayerOutDrop',
    slide_left: 'ventLayerOutLeft', slide_right: 'ventLayerOutRight', none: null
  };

  var ENTRY_MS = 420;
  var EXIT_MS = 320;

  var LAYER_CSS = [
    /* Inset rather than padded. An absolutely positioned child anchors to its
       containing block's PADDING box, so padding here moved nothing at all and
       a caption at top_left sat in the very corner of the frame. Found by
       measuring the drawn box in a real browser, which is the only place it is
       visible: the markup and the stylesheet both look right. */
    '#vent-layers{--vu:calc(100vw / 1920);position:fixed;',
    'left:calc(var(--vu) * 48);top:calc(var(--vu) * 48);',
    'right:calc(var(--vu) * 48);bottom:calc(var(--vu) * 48);',
    'pointer-events:none;z-index:2147483000;}',
    '#vent-layers .vl{position:absolute;}',
    '#vent-layers .vl-in{display:block;white-space:pre-wrap;line-height:1.12;',
    'margin:0;visibility:hidden;}',
    '#vent-layers .vl-on{visibility:visible;}',
    '@keyframes ventLayerRise{from{opacity:0;',
    'transform:translateY(calc(var(--vu) * 28))}to{opacity:1;transform:none}}',
    '@keyframes ventLayerFade{from{opacity:0}to{opacity:1}}',
    '@keyframes ventLayerInLeft{from{opacity:0;',
    'transform:translateX(calc(var(--vu) * -60))}to{opacity:1;transform:none}}',
    '@keyframes ventLayerInRight{from{opacity:0;',
    'transform:translateX(calc(var(--vu) * 60))}to{opacity:1;transform:none}}',
    '@keyframes ventLayerOutFade{from{opacity:1}to{opacity:0}}',
    '@keyframes ventLayerOutDrop{from{opacity:1;transform:none}',
    'to{opacity:0;transform:translateY(calc(var(--vu) * 28))}}',
    '@keyframes ventLayerOutLeft{from{opacity:1;transform:none}',
    'to{opacity:0;transform:translateX(calc(var(--vu) * -60))}}',
    '@keyframes ventLayerOutRight{from{opacity:1;transform:none}',
    'to{opacity:0;transform:translateX(calc(var(--vu) * 60))}}'
  ].join('');

  function readLayers() {
    var raw = tag && tag.getAttribute('data-layers');
    if (!raw) return [];
    try {
      var list = JSON.parse(raw);
      return Array.isArray(list) ? list : [];
    } catch (err) {
      /* A caption must never take an on-air page down. */
      if (window.console) console.warn('V-ENT overlay: layers unreadable', err);
      return [];
    }
  }

  /* Every value is checked again here even though the API already refused the
     bad ones. This string goes straight into `style.cssText`, and one value
     that is not what it claims to be does not break that caption, it breaks
     the whole declaration block. */
  function whole(value, low, high, fallback) {
    var number = Number(value);
    if (!isFinite(number)) return fallback;
    number = Math.round(number);
    return Math.min(high, Math.max(low, number));
  }

  function colourOf(value) {
    return /^#([0-9a-f]{6}|[0-9a-f]{8})$/i.test(String(value || ''))
      ? String(value) : '#FFFFFF';
  }

  function familyOf(layer) {
    var slot = String(layer.font_slot || '');
    /* A font the organiser uploaded, declared by `writeFonts` above under this
       same name. It wins, because they chose it for this broadcast. */
    if (/^[a-z0-9_]{1,40}$/.test(slot)) return "'" + slot + "',sans-serif";
    return FAMILY[layer.family] || FAMILY.house;
  }

  function alignOf(value) {
    if (value === 'left' || value === 'right') return value;
    return 'center';
  }

  function placeOf(value) {
    /* `as_designed` is in the shared list because a GRAPHIC can be left where
       its own design put it. Words have no design of their own, so it means
       what a caption means with nothing set: the bottom centre. */
    return ANCHOR[value] ? value : 'bottom_centre';
  }

  var LAYERS = readLayers();
  var layerNodes = null;
  var lastData = null;

  function schedule(node, layer) {
    var delay = whole(layer.delay_ms, 0, 60000, 0);
    var live = whole(layer.duration_ms, 0, 600000, 0);
    var entry = ENTRY[layer.entry];
    var leave = EXIT[layer.exit];

    setTimeout(function () {
      node.className = 'vl-in vl-on';
      if (entry) node.style.animation = entry + ' ' + ENTRY_MS + 'ms ease-out both';
      /* 0 means it stays until the overlay goes, the same word the rest of the
         studio uses for a duration. */
      if (live <= 0) return;
      setTimeout(function () {
        if (!leave) { node.className = 'vl-in'; return; }
        node.style.animation = leave + ' ' + EXIT_MS + 'ms ease-in both';
        setTimeout(function () { node.className = 'vl-in'; }, EXIT_MS);
      }, live);
    }, delay);
  }


  /* ------------------------------------------------- what a layer paints

     CEO, 4 September 2026, inbox row 51: "there should be elements you can add
     or ways to add certan uploaded things like images, sponsor logos, player
     images or videos as like elements that will then be movable inside an
     element once they are loaded".

     A caption and a sponsor logo differ in what is drawn and in nothing else,
     so everything around this, the anchor, the nudge, the order, the entrance,
     the delay, is the same code for both. Only these two functions differ. */

  function wordsOf(layer) {
    var inner = document.createElement('div');
    inner.className = 'vl-in';
    inner.style.cssText = 'font-family:' + familyOf(layer) + ';'
      + 'font-size:calc(var(--vu) * ' + whole(layer.font_size, 8, 400, 64) + ');'
      + 'font-weight:' + whole(layer.weight, 100, 900, 600) + ';'
      + 'color:' + colourOf(layer.colour) + ';';
    /* textContent, never innerHTML. An operator types a caption, and a caption
       is words. */
    inner.textContent = String(layer.text || '');
    return inner;
  }

  function mediaOf(layer) {
    if (layer.kind !== 'asset') return null;
    var src = String(layer.asset_url || '');
    /* A layer pointing at media that has been deleted draws nothing at all.
       The alternative is the browser's broken-image glyph, on air. */
    if (!src) return null;

    var video = layer.asset_kind === 'video';
    var node = document.createElement(video ? 'video' : 'img');
    node.className = 'vl-in';
    node.src = src;
    if (video) {
      /* A clip in a layer is decoration, not the programme: it plays itself,
         says nothing, and loops rather than freezing on a last frame. */
      node.muted = true;
      node.autoplay = true;
      node.loop = true;
      node.playsInline = true;
    } else {
      node.alt = '';
    }

    /* Width in pixels at 1920x1080, height from the media's own proportions:
       an operator stretching a sponsor's logo is a conversation nobody wants
       to have. Zero means whatever size the file is.

       And it is never drawn above its natural size. That is the rule the whole
       platform holds to, because no filter adds detail a file never had, and a
       logo blown up four times on a broadcast is the most visible way to break
       it. The cap is applied once the browser knows the natural width. */
    var asked = whole(layer.width_px, 0, 1920, 0);
    if (asked > 0) {
      node.style.width = 'calc(var(--vu) * ' + asked + ')';
    }
    node.style.height = 'auto';
    node.style.display = 'block';

    var capNatural = function () {
      var natural = video ? node.videoWidth : node.naturalWidth;
      if (!natural || !asked) return;
      if (asked > natural) node.style.width = 'calc(var(--vu) * ' + natural + ')';
    };
    node.addEventListener(video ? 'loadedmetadata' : 'load', capNatural);

    /* A file that will not load takes its own layer away rather than leaving a
       gap where something was cued. */
    node.addEventListener('error', function () {
      if (node.parentNode) node.parentNode.style.display = 'none';
    });
    return node;
  }

  function buildLayers() {
    if (!LAYERS.length || layerNodes) return;

    var style = document.createElement('style');
    style.id = 'vent-layers-css';
    style.textContent = LAYER_CSS;
    (document.head || document.documentElement).appendChild(style);

    var host = document.createElement('div');
    host.id = 'vent-layers';
    (document.body || document.documentElement).appendChild(host);

    layerNodes = [];
    LAYERS.forEach(function (layer) {
      var place = placeOf(layer.position);
      var outer = document.createElement('div');
      outer.className = 'vl';
      outer.style.cssText = ANCHOR[place]
        + 'z-index:' + whole(layer.order, 0, 999, 0) + ';'
        + 'text-align:' + alignOf(layer.align) + ';'
        + 'transform:translate(' + (CENTRING[place] || '0, 0') + ')'
        + ' translate(calc(var(--vu) * ' + whole(layer.offset_x, -800, 800, 0)
        + '), calc(var(--vu) * ' + whole(layer.offset_y, -800, 800, 0) + '));';

      var inner = mediaOf(layer) || wordsOf(layer);

      outer.appendChild(inner);
      host.appendChild(outer);
      layerNodes.push({ layer: layer, node: inner });
      schedule(inner, layer);
    });

    /* The feed may well have answered before the document was ready, in which
       case a layer bound to a feed path would have shown its fallback until
       something else changed. */
    if (lastData) fillLayers(lastData);
  }

  /* A layer bound to a feed path, kept up to date. `text` is what is drawn
     when the path resolves to nothing, which is the whole reason both exist:
     a caption on a fixture nobody has picked yet must say something. */
  function fillLayers(data) {
    if (!layerNodes) return;
    layerNodes.forEach(function (entry) {
      /* Only words are filled from the feed. Writing textContent onto an image
         would empty the element it is drawn by. */
      if (entry.layer.kind === 'asset') return;
      var path = entry.layer.field;
      if (!path) return;
      var value = read(path, null, data);
      var next = (value === '' || value === null || value === undefined)
        ? String(entry.layer.text || '') : String(value);
      if (entry.node.textContent !== next) entry.node.textContent = next;
    });
  }

  /* ------------------------------------------------------------------
     Bindings (B9). The organiser pointed elements of a designer's file at
     fields in the studio; they arrive on the script tag. Nothing here writes
     into the file: an element is found by the path the studio stored.
     ------------------------------------------------------------------ */
  var BINDINGS = [];
  try { BINDINGS = JSON.parse((tag && tag.getAttribute('data-bindings')) || '[]') || []; } catch (e) { BINDINGS = []; }

  /* A design is drawn with names in it so its maker can see it. On air those are
     made up, so a page that shows anything of ours stays clear, its entrances
     held at their first frame, until the first answer of the feed is in it.
     Clear by opacity: a script that measures or asks what is visible reads the
     page as it will be. This script is read before the design itself, so every
     page is held at once, and a design with nothing of ours in it is let go the
     moment the browser has read it. */
  var waitingFirst = null;
  function showsOurs() {
    return BINDINGS.length || typeof window.build === 'function'
      || ['', '-src', '-repeat', '-show', '-yours', '-yours-group'].some(function (what) {
        return document.querySelector('[data-vent' + what + ']');
      });
  }
  if (!framed) {
    waitingFirst = document.createElement('style');
    waitingFirst.setAttribute('data-vent-own', 'first');
    waitingFirst.textContent = 'body{opacity:0!important}*,*::before,*::after{animation-play-state:paused!important}';
    (document.head || document.documentElement).appendChild(waitingFirst);
    whenReady(function () { if (!showsOurs()) firstAnswer(); });
  }
  function firstAnswer() {
    if (waitingFirst && waitingFirst.parentElement) waitingFirst.parentElement.removeChild(waitingFirst);
    waitingFirst = null;
  }
  var STATE = tag && tag.getAttribute('data-state');
  var animation = { play: null, hidden: false, hold: false, replay_on_change: true };
  var lastSignature = null;
  var hasClock = BINDINGS.some(function (b) { return String(b.field).indexOf('clock') === 0; });

  /* How a wired picture sits in its box (inbox 670): `fit` cover or contain,
     `position` center or top. Written only when the organiser chose one, so a
     design nobody adjusted is drawn exactly as its designer drew it. */
  function setPictureLook(el, opts) {
    if (!opts) return;
    var fit = opts.fit === 'contain' || opts.fit === 'cover' ? opts.fit : '';
    var where = opts.position === 'top' || opts.position === 'center' ? opts.position : '';
    if (el.tagName === 'IMG' || el.tagName === 'VIDEO') {
      if (fit) el.style.objectFit = fit;
      if (where) el.style.objectPosition = where;
    } else {
      if (fit) el.style.backgroundSize = fit;
      if (where) el.style.backgroundPosition = where;
    }
  }

  function computed(el) {
    try { return window.getComputedStyle ? window.getComputedStyle(el) : null; } catch (e) { return null; }
  }

  /* A box that never had a picture has no size for one either, and would show
     the file at its natural size. A box the designer styled is left alone. */
  function fillsBox(el) {
    if (el.__ventBoxed !== undefined) return;
    var look = computed(el);
    el.__ventBoxed = Boolean(look && look.backgroundImage === 'none'
      && /^(auto( auto)?)?$/.test(look.backgroundSize || ''));
    if (!el.__ventBoxed) return;
    el.style.backgroundSize = 'cover';
    el.style.backgroundPosition = 'center';
    el.style.backgroundRepeat = 'no-repeat';
  }

  function setValue(el, kind, value, opts) {
    if (!el) return;
    if (kind === 'src') {
      var url = String(value || '');
      if (el.tagName === 'IMG' || el.tagName === 'VIDEO') {
        /* Wired by the organiser: nothing to show hides it, there is no picture of its own. */
        el.style.visibility = showPicture(el, url, null) ? '' : 'hidden';
      } else {
        if (url) fillsBox(el);
        el.style.backgroundImage = url ? 'url("' + url.replace(/"/g, '%22') + '")' : 'none';
      }
      setPictureLook(el, opts);
    } else if (kind === 'show') {
      el.style.display = value && value !== '0' && value !== 'false' ? '' : 'none';
    } else {
      setText(el, value);
    }
  }

  /* -----------------------------------------------------------------------
     The drawn page. Which element is which, by the SAME rule as the server's
     static read (`vent_tournament/design_binding.py`): a shared fixture holds
     the two together. The runtime's own nodes are never counted or listed.
     ----------------------------------------------------------------------- */
  var SKIP = { script: 1, style: 1, head: 1, title: 1, noscript: 1, template: 1, svg: 1 };
  var NOFILL = { br: 1, hr: 1, input: 1, textarea: 1, select: 1, canvas: 1, iframe: 1, source: 1,
    track: 1, wbr: 1, area: 1, meta: 1, link: 1, embed: 1, col: 1, base: 1 };
  var MAX_ELEMENTS = 400;

  /* By name, never by prefix: a design may well call its own picture
     `vent-logo`. */
  var OWN_IDS = { 'vent-layers': 1, 'vent-layers-css': 1, 'vent-overlay-fonts': 1, 'vent-overlay-runtime': 1,
    'vent-yours-css': 1 };

  /* The spans round parts of a sentence (inbox 728) and the added pieces'
     layers (729). Wiring sees neither: the part's words are its parent's. */
  function isPart(node) {
    return Boolean(node) && node.nodeType === 1 && node.getAttribute('data-vent-part') !== null;
  }
  function inAdded(node) {
    for (var walk = node; walk && walk.nodeType === 1; walk = walk.parentElement) {
      if (walk.getAttribute('data-vent-added') !== null) return true;
    }
    return false;
  }
  var ADDED_PATH = /^\[data-vent-added="(a\d{1,6})"\]$/;
  var wrapped = [];   /* elements whose words are wrapped in parts */

  function isOwn(node) {
    if (!node || node.nodeType !== 1) return false;
    if (node.getAttribute('data-vent-own') !== null) return true;
    return Boolean(OWN_IDS[node.id]);
  }

  /* Element children as the file has them: the wrapper the position control
     adds is looked straight through. */
  function childrenOf(node) {
    var out = [];
    Array.prototype.forEach.call(node.children, function (child) {
      if (child.id === 'vent-sits') out = out.concat(childrenOf(child));
      else if (!isOwn(child) && !isPart(child)) out.push(child);
    });
    return out;
  }

  function parentOf(node) {
    var up = node.parentElement;
    return up && up.id === 'vent-sits' ? up.parentElement : up;
  }

  function idCounts() {
    var counts = {};
    Array.prototype.forEach.call(document.querySelectorAll('[id]'), function (el) {
      counts[el.id] = (counts[el.id] || 0) + 1;
    });
    return counts;
  }

  function stepOf(node, ids) {
    var id = node.id;
    if (id && /^-?[A-Za-z_][A-Za-z0-9_-]*$/.test(id) && !(ids[id] > 1)) return '#' + id;
    var up = parentOf(node);
    var same = up ? childrenOf(up).filter(function (c) { return c.localName === node.localName; }) : [node];
    if (same.length < 2) return node.localName;
    return node.localName + ':nth-of-type(' + (same.indexOf(node) + 1) + ')';
  }

  function pathOf(node, stop, ids) {
    var steps = [];
    for (var walk = node; walk && walk !== stop; walk = parentOf(walk)) {
      var step = stepOf(walk, ids);
      steps.unshift(step);
      if (step.charAt(0) === '#') break;
    }
    return steps.join(' > ');
  }

  /* A browser counts our spans among a block's spans, so while any are there a
     path through a span is walked the way it was written: without them. */
  function walkPath(path, from) {
    var cur = from;
    var steps = path.split(' > ');
    for (var i = 0; i < steps.length && (cur || !i); i += 1) {
      var m = /^([a-z][a-z0-9-]*)(?::nth-of-type\((\d+)\))?$/i.exec(steps[i]);
      if (!cur) cur = document.querySelector(steps[i]);
      else if (m) {
        cur = childrenOf(cur).filter(function (c) { return c.localName === m[1]; })[Number(m[2] || 1) - 1];
      } else {
        cur = childrenOf(cur).filter(function (c) { return '#' + c.id === steps[i]; })[0];
      }
    }
    return cur || null;
  }
  function throughSpans(path) { return wrapped.length > 0 && /(^|> )t?span\b/.test(path); }

  /* A stored path, looked up on the page as it is now. */
  function find(selector) {
    var path = String(selector);
    if (throughSpans(path)) return walkPath(path, null);
    if (document.getElementById('vent-sits')) {
      path = path.replace(/(^|> )body > /, '$1body > #vent-sits > ');
    }
    try { return document.querySelector(path); } catch (e) { return null; }
  }

  function classesOf(node) {
    return String(node.getAttribute('class') || '').split(/\s+/).filter(Boolean);
  }
  function signatureOf(node) { return node.localName + '.' + classesOf(node).sort().join(' '); }

  /* The children of a block that repeat: two or more sharing tag and class,
     all but at most one. When the odd one comes first (a header row), three or
     more after it. Line breaks are no rows, and a block with words of its own
     is a text, whatever is inside it. */
  function rowsOf(node) {
    if (ownText(node)) return null;
    var kids = childrenOf(node).filter(function (c) {
      return !SKIP[c.localName] && c.localName !== 'br' && c.localName !== 'wbr';
    });
    for (var start = 0; start < 2; start += 1) {
      if (kids.length < start + 2) return null;
      var sig = signatureOf(kids[start]);
      var same = kids.filter(function (k) { return signatureOf(k) === sig; });
      if (same.length >= (start ? 3 : 2) && same.length >= kids.length - 1) return same;
    }
    return null;
  }

  /* Two of something, or a list of bare items: each is also worth wiring alone
     (a scorebug's two sides are not a table). */
  function openRows(rows) {
    return rows.length < 3 || rows.every(function (r) { return !childrenOf(r).length; });
  }

  function ownText(node) {
    var runs = [''];
    Array.prototype.forEach.call(node.childNodes, function (n) {
      if (n.nodeType === 3) runs[runs.length - 1] += n.nodeValue;
      else if (isPart(n)) runs[runs.length - 1] += n.textContent; /* a part's words */
      else runs.push('');
    });
    return runs.map(function (run) { return run.trim(); }).filter(Boolean).join(' ');
  }

  function hasBackground(node) {
    if (/url\(/.test(node.style.backgroundImage || '')) return true;
    var look = computed(node);
    return Boolean(look && /url\(/.test(look.backgroundImage || ''));
  }

  /* What one element can carry: {kind, sample, empty}, or null. */
  function carries(node) {
    var tag = node.localName;
    if (tag === 'img' || tag === 'video') return { kind: 'src', sample: '', empty: false };
    var text = ownText(node);
    if (text) return { kind: 'text', sample: text.slice(0, 60), empty: false };
    if (hasBackground(node)) return { kind: 'src', sample: '', empty: false };
    if (!NOFILL[tag] && !childrenOf(node).length && (node.id || classesOf(node).length)) {
      return { kind: 'text', sample: '', empty: true };
    }
    return null;
  }

  function fieldsIn(row, stop, ids, out, depth) {
    childrenOf(row).forEach(function (child) {
      if (SKIP[child.localName]) return;
      var what = carries(child);
      var holdsText = childrenOf(child).some(function (c) { return c.textContent.trim(); });
      if (what && !(what.kind === 'text' && holdsText)) {
        var field = { selector: pathOf(child, stop, ids), kind: what.kind, tag: child.localName,
          sample: what.sample };
        if (what.empty) field.empty = true;
        out.push(field);
      }
      if (depth < 6) fieldsIn(child, stop, ids, out, depth + 1);
    });
    return out;
  }

  function entryOf(node, selector, what) {
    var box = node.getBoundingClientRect();
    var out = { selector: selector, kind: what.kind, tag: node.localName, sample: what.sample,
      id: node.id || '', classes: classesOf(node), empty: what.empty,
      rect: [Math.round(box.left), Math.round(box.top), Math.round(box.width), Math.round(box.height)] };
    measureStretch(out, node, box);
    return out;
  }

  /* The picture in a piece, an <img> or a background, and how far the piece
     stretches it. A picture still on its way reports again when it arrives. */
  var measured = {};
  function watch(img) {
    if (img.__ventMeasured) return;
    img.__ventMeasured = true;
    img.addEventListener('load', function () { scheduleReport(); });
  }
  function measureStretch(out, node, box) {
    var look = computed(node) || {};
    if (node.localName === 'img') {
      watch(node);
      stretchInto(out, node, box.width, box.height, look.objectFit);
      return;
    }
    var url = /^url\("([^"]*)"\)$/.exec(node.style.backgroundImage || '');
    var fit = look.backgroundSize;
    if (!url || (fit !== 'cover' && fit !== 'contain')) return;
    var img = measured[url[1]];
    if (!img) {
      img = measured[url[1]] = new Image();
      watch(img);
      img.src = url[1];
    }
    stretchInto(out, img, box.width, box.height, fit);
  }

  /* How many times its own size a picture is drawn: the editor says so above
     1.2. A vector drawing is sharp at any size. */
  function stretchInto(out, img, width, height, fit) {
    if (!img.naturalWidth || !img.naturalHeight || !width || !height) return;
    if (/\.svg([?#]|$)|^data:image\/svg/i.test(img.getAttribute('src') || '')) return;
    var across = width / img.naturalWidth;
    var down = height / img.naturalHeight;
    out.natural = [img.naturalWidth, img.naturalHeight];
    out.stretch = Math.round((fit === 'contain' || fit === 'scale-down' ? Math.min(across, down)
      : Math.max(across, down)) * 100) / 100;
  }

  /* -----------------------------------------------------------------------
     What heads each part of a list's row: the organiser cannot tell "3" from
     "3", but P from W they can. Found by where things are drawn, so it works
     for any markup. Framed only, like the rest of the report.
     ----------------------------------------------------------------------- */
  function cellOf(node, row) {
    for (var walk = node; walk && walk !== row; walk = parentOf(walk)) {
      if (walk.localName === 'td' || walk.localName === 'th') return walk;
    }
    return null;
  }

  function spanOf(cell) { return Number(cell.getAttribute('colspan')) || 1; }

  /* A real `<th>` over the same column of a table wins. */
  function tableHead(row, node) {
    var cell = cellOf(node, row);
    if (!cell) return '';
    var column = 0;
    childrenOf(parentOf(cell)).some(function (c) {
      if (c === cell) return true;
      column += spanOf(c);
      return false;
    });
    var table = row;
    while (table && table.localName !== 'table') table = parentOf(table);
    if (!table) return '';
    var heads = Array.prototype.filter.call(table.querySelectorAll('*'), function (tr) {
      var kinds = tr.localName === 'tr' ? childrenOf(tr).map(function (c) { return c.localName; }) : [];
      return kinds.indexOf('th') !== -1 && kinds.indexOf('td') === -1;
    });
    if (!heads.length) return '';
    var at = 0;
    var found = '';
    childrenOf(heads[heads.length - 1]).forEach(function (th) {
      if (column >= at && column < at + spanOf(th)) found = th.textContent.trim();
      at += spanOf(th);
    });
    return found;
  }

  /* A text inside a row of some list, this one or another, is no column head. */
  function inARow(node, list, rows) {
    if (rows.some(function (r) { return r.contains(node); })) return true;
    for (var walk = node; walk && parentOf(walk) && !walk.contains(list); walk = parentOf(walk)) {
      if (!childrenOf(walk).length) continue;
      var set = rowsOf(parentOf(walk));
      if (set && set.indexOf(walk) !== -1) return true;
    }
    return false;
  }

  /* The line of texts drawn closest above the first row, within the list or
     up to three blocks round it. */
  function headLine(list, rows, columns) {
    var scope = list;
    for (var up = 0; up < 3 && parentOf(scope) && scope !== document.body; up += 1) scope = parentOf(scope);
    var top = rows[0].getBoundingClientRect();
    var wide = list.getBoundingClientRect();
    var reach = Math.max(80, 3 * top.height);
    var above = [];
    Array.prototype.forEach.call(scope.querySelectorAll('*'), function (node) {
      if (SKIP[node.localName] || isOwn(node) || isPart(node)) return;
      var text = ownText(node);
      if (!text || /^[+\-]?\d+([.:]\d+)?%?$/.test(text)) return;
      var box = node.getBoundingClientRect();
      var bottom = box.top + box.height;
      var centre = box.left + box.width / 2;
      if (!box.width || !box.height || bottom > top.top + 2 || top.top - bottom > reach) return;
      if (centre < wide.left - 20 || centre > wide.left + wide.width + 20) return;
      var look = computed(node);
      if ((look && look.visibility === 'hidden') || inARow(node, list, rows)) return;
      above.push({ text: text.slice(0, 40), centre: centre, bottom: bottom, height: box.height });
    });
    var lowest = above.reduce(function (a, b) { return !a || b.bottom > a.bottom ? b : a; }, null);
    if (!lowest) return [];
    var line = above.filter(function (h) { return h.bottom >= lowest.bottom - Math.max(4, lowest.height / 2); });
    /* One lone text over several columns is the table's title, not its heads. */
    return line.length < 2 && columns > 1 ? [] : line;
  }

  /* Each head belongs to the part it sits over, else to the nearest one within
     half a column. A part with two equally near heads has none, and nor has a
     band drawn across the row, which lies under several. */
  function headingOf(index, boxes, line) {
    var mine = boxes[index];
    if (!mine || !mine.width) return '';
    function off(box, centre) {
      return centre < box.left ? box.left - centre : Math.max(0, centre - box.left - box.width);
    }
    if (line.filter(function (head) { return !off(mine, head.centre); }).length > 1) return '';
    var near = line.filter(function (head) {
      var least = off(mine, head.centre);
      return least <= mine.width / 2 && boxes.every(function (other) {
        return !other || !other.width || off(other, head.centre) >= least;
      });
    }).map(function (head) {
      return { text: head.text, away: Math.abs(head.centre - mine.left - mine.width / 2) };
    }).sort(function (a, b) { return a.away - b.away; });
    if (!near.length || (near[1] && near[1].away - near[0].away <= 1)) return '';
    return near[0].text;
  }

  /* The parts of a row as they are reported: with their id, classes and head.
     A list the feed has emptied keeps the heads it last showed. */
  function headed(list, rows, parts) {
    var row = rows && rows[0];
    var nodes = (parts || []).map(function (p) { return row ? partOf(row, p.selector) : null; });
    var measured = nodes.map(function (n) { return n ? n.getBoundingClientRect() : null; });
    var line = row ? headLine(list, rows, nodes.length) : [];
    var kept = list.__ventHeads || {};
    var now = {};
    var out = (parts || []).map(function (p, i) {
      var part = {};
      Object.keys(p).forEach(function (key) { part[key] = p[key]; });
      var node = nodes[i];
      if (!node) {
        part.heading = kept[p.selector] || '';
        return part;
      }
      part.id = node.id || '';
      part.classes = classesOf(node);
      part.heading = headingOf(i, measured, line);
      part.heading = tableHead(row, node).slice(0, 40) || part.heading;
      now[p.selector] = part.heading;
      return part;
    });
    if (row) list.__ventHeads = now;
    return out;
  }

  /* Everything on the page that can carry data: `[{el, out}]`, in page order. */
  function describe() {
    var body = document.body;
    var list = [];
    if (!body) return list;
    var ids = idCounts();
    /* What is wired stays listed, under the path it was saved with, whatever
       the wiring has made of it. */
    var wired = BINDINGS.map(function (b) { return { el: find(b.selector), b: b }; });
    function wiringOf(node) {
      return wired.filter(function (w) { return w.el === node; })[0];
    }
    function visit(node, inside) {
      if (list.length >= MAX_ELEMENTS || SKIP[node.localName]) return;
      var mine = wiringOf(node);
      var repeats = mine && mine.b.kind === 'repeat' && node.__ventBindTemplate;
      var rows = inside || node === body || (mine && mine.b.kind !== 'repeat') ? null : rowsOf(node);
      if (repeats || rows) {
        var count = repeats ? node.__ventRows : rows.length;
        var entry = entryOf(node, mine ? mine.b.selector : pathOf(node, null, ids),
          { kind: 'repeat', sample: count + ' rows', empty: false });
        entry.rows = count;
        /* Read while the row was on the page: a detached copy has no computed
           style, so a picture from the stylesheet would read as a text. */
        entry.row_fields = headed(node, repeats ? node.__ventBuilt : rows,
          repeats ? node.__ventFields : fieldsIn(rows[0], rows[0], ids, [], 0));
        list.push({ el: node, out: entry });
      }
      var hidden = [];
      if (repeats) hidden = childrenOf(node).filter(function (c) { return !isKept(node, c); });
      else if (rows && !openRows(rows)) hidden = rows;
      childrenOf(node).forEach(function (child) {
        if (SKIP[child.localName] || list.length >= MAX_ELEMENTS) return;
        var skip = inside || hidden.indexOf(child) !== -1;
        if (!skip) {
          var what = carries(child);
          var saved = wiringOf(child);
          if (!what && saved && saved.b.kind !== 'repeat') {
            what = { kind: saved.b.kind === 'src' ? 'src' : 'text', sample: '', empty: true };
          }
          /* One entry per path: a block that repeats is listed as the list
             (by `visit` below), not also as its own words or background. */
          var isList = saved ? saved.b.kind === 'repeat' && child.__ventBindTemplate : rowsOf(child);
          if (what && !isList) {
            list.push({ el: child,
              out: entryOf(child, saved && saved.b.kind !== 'repeat' ? saved.b.selector : pathOf(child, null, ids), what) });
          }
        }
        visit(child, skip);
      });
    }
    visit(body, false);
    addedEntries(list, false);
    /* 300 is the longest selector the server saves. */
    return list.filter(function (e) { return e.out.selector.length <= 300; });
  }

  /* What an element held before any wiring touched it, kept the first time it
     is wired so that unwiring it in the studio's preview puts it back. */
  function keepOriginal(el) {
    if (el.__ventOrig) return;
    unpaint(el);
    el.__ventOrig = { html: el.innerHTML, style: el.getAttribute('style'), src: el.getAttribute('src') };
  }
  function restoreOriginal(selector) {
    var el = find(selector);
    if (!el || !el.__ventOrig) return;
    var o = el.__ventOrig;
    el.innerHTML = o.html;
    if (o.style === null) el.removeAttribute('style'); else el.setAttribute('style', o.style);
    if (el.__ventAsked !== undefined) { el.__ventDressed = ''; showPicture(el, '', o.src || ''); }
    el.__ventBindTemplate = null;
    el.__ventDrawn = null;
    el.__ventBuilt = null;
    el.__ventBoxed = undefined;
  }

  var HEADING = /(^|[-_ ])(head|header|heading|hdr|thead|foot|footer)($|[-_ ])/i;

  /* Does this look like another of `row`? The same tag and a class in common,
     or neither has a class; a list item or a table row is one among bare ones
     too. One whose class calls it a header or a footer, and the row's does
     not, is not. */
  function looksLikeRow(node, row) {
    if (node.localName !== row.localName) return false;
    var mine = classesOf(node);
    var theirs = classesOf(row);
    if (HEADING.test(mine.join(' ')) && !HEADING.test(theirs.join(' '))) return false;
    if (!theirs.length) return !mine.length || node.localName === 'li' || node.localName === 'tr';
    return mine.some(function (c) { return theirs.indexOf(c) !== -1; });
  }

  /* A header or a footer beside the rows of a wired list stays: only a row is
     ever taken out. Those there when the list was first read are known by
     node, whatever the page's script calls them later. */
  function isKept(host, child) {
    if ((host.__ventKeep || []).indexOf(child) !== -1) return true;
    if ((host.__ventBuilt || []).indexOf(child) !== -1) return false;
    return !looksLikeRow(child, host.__ventBindTemplate);
  }

  /* Is there a row to copy? Never a guess: a block with only its column head,
     waiting for the page to draw the rows, is left alone until it has them. One
     lone child is a row only on a page with no `build()` of its own. */
  function hasRow(el) {
    /* A heavy file can still be arriving when the feed answers. */
    if (document.readyState === 'loading') return false;
    return Boolean(rowsOf(el)) || (typeof window.build !== 'function' && childrenOf(el).length === 1);
  }

  function partOf(row, selector) {
    if (throughSpans(selector)) return walkPath(selector, row);
    try {
      return row.querySelector(':scope > ' + selector) || row.querySelector(selector);
    } catch (e) { return null; }
  }

  /* What the design itself says there, on whichever of its rows says anything:
     a row that did not go through was drawn with the box empty. */
  function wordDrawn(el, selector) {
    var said = (el.__ventDrawn || []).map(function (row) {
      var part = partOf(row, selector);
      return part ? part.textContent.trim() : '';
    }).filter(Boolean);
    return said[0] || '';
  }

  /* The copies are taken while the design may still be counting its numbers up
     from 0. Its script goes on with the row it drew, now off the page, so a part
     nobody connected reads that row: the stream and the preview say the same. */
  function followDrawn(el, b, built) {
    if (!el.__ventDrawn) return;
    var wired = (b.row_fields || []).map(function (f) { return f.selector; });
    (el.__ventFields || []).forEach(function (part) {
      if (part.kind !== 'text' || wired.indexOf(part.selector) !== -1) return;
      var from = partOf(el.__ventDrawn[0], part.selector);
      if (!from || childrenOf(from).length) return;
      built.forEach(function (copy) {
        var to = partOf(copy, part.selector);
        if (to && to.textContent !== from.textContent) to.textContent = from.textContent;
      });
    });
  }

  /* A wired list. Rows already built are filled where they are, so a redraw
     neither flickers nor restarts their animation; they are built again only
     when their number, the wiring, or the page's own script changed them. */
  function applyRows(el, b, data, signature) {
    var rows = rowsFor(String(b.field), null, data);
    if (b.limit) rows = rows.slice(0, b.limit);
    if (!el.__ventBindTemplate) {
      var drawn = rowsOf(el);
      var first = drawn ? drawn[0] : el.firstElementChild;
      if (!first) return;
      var kids = childrenOf(el);
      el.__ventFields = fieldsIn(first, first, idCounts(), [], 0);
      unpaint(first);
      el.__ventBindTemplate = first.cloneNode(true);
      el.__ventDrawn = drawn ? drawn.slice() : [first];
      el.__ventRows = drawn ? drawn.length : kids.length;
      el.__ventKeep = kids.filter(function (k) {
        return k !== first && !(drawn && drawn.indexOf(k) !== -1) && !looksLikeRow(k, first);
      });
      el.__ventBuilt = null;
    }
    var spec = JSON.stringify(b);
    var mine = Array.prototype.filter.call(el.children, function (c) { return !isKept(el, c); });
    var built = el.__ventBuilt;
    if (!built || el.__ventSpec !== spec || built.length !== rows.length || mine.length !== built.length
        || built.some(function (node, i) { return mine[i] !== node; })) {
      var before = mine.length ? mine[mine.length - 1] : null;
      before = before ? el.children[Array.prototype.indexOf.call(el.children, before) + 1] || null : null;
      mine.forEach(function (node) { el.removeChild(node); });
      built = rows.map(function () {
        var copy = el.__ventBindTemplate.cloneNode(true);
        el.insertBefore(copy, before);
        return copy;
      });
      el.__ventBuilt = built;
      el.__ventSpec = spec;
      [700, 2500].forEach(function (ms) { setTimeout(reapply, ms); });
    }
    rows.forEach(function (raw, i) {
      var row = row_of(raw);
      var copy = built[i];
      (b.row_fields || []).forEach(function (f) {
        var target = partOf(copy, f.selector);
        var v = read(f.field, row, data);
        if (target && (v === true || v === false)) {
          var word = wordDrawn(el, f.selector);
          if (word) target.__ventWord = word;
        }
        setValue(target, f.kind, v, f);
        signature.push(String(v));
      });
    });
    followDrawn(el, b, built); /* parts nobody connected */
    signature.push(rows.length);
  }

  /* `quiet` is a second pass over the same data (after `build()`, or after the
     page's own script rewrote something), which never replays the animation. */
  /* Sample words nobody has answered yet are not on air ("Map name" went out
     on a stream). In the studio's frame they stay, faded, or there would be
     nothing to press. */
  function markYours() {
    var asked = within(document, '[data-vent-yours]');
    if (!asked.length) return;
    if (!document.getElementById('vent-yours-css')) {
      var style = document.createElement('style');
      style.id = 'vent-yours-css';
      style.textContent = '[data-vent-waiting]{' + (framed ? 'opacity:.45' : 'display:none') + '!important}';
      (document.head || document.documentElement).appendChild(style);
    }
    var wired = BINDINGS.map(function (b) { return find(b.selector); }).filter(Boolean);
    function waiting(el, on) {
      if (on === (el.getAttribute('data-vent-waiting') !== null)) return;
      if (on) el.setAttribute('data-vent-waiting', ''); else el.removeAttribute('data-vent-waiting');
    }
    asked.forEach(function (el) {
      waiting(el, !wired.some(function (w) { return w === el || el.contains(w) || w.contains(el); }));
    });
    within(document, '[data-vent-yours-group]').forEach(function (group) {
      var inside = within(group, '[data-vent-yours]');
      /* Faded once in the studio, by the words themselves. */
      waiting(group, !framed && inside.length > 0 && inside.every(function (el) {
        return el.getAttribute('data-vent-waiting') !== null;
      }));
    });
  }

  function applyBindings(data, quiet) {
    var signature = [];
    BINDINGS.forEach(function (b) {
      /* An added piece reads its own wiring when it is drawn. */
      if (ADDED_PATH.test(b.selector)) {
        if (String(b.field).indexOf('clock') !== 0) signature.push(String(read(b.field, null, data)));
        return;
      }
      var el = find(b.selector);
      if (!el) return;
      /* Nothing is touched, or remembered as the original, before the rows. */
      if (b.kind === 'repeat' && !el.__ventBindTemplate && !hasRow(el)) return;
      keepOriginal(el);
      var delay = b.delay_ms ? b.delay_ms + 'ms' : '';
      if (delay && el.style.animationDelay !== delay) el.style.animationDelay = delay;
      if (b.kind === 'repeat') {
        applyRows(el, b, data, signature);
        return;
      }
      /* The organiser's own words are in the wiring, not in the feed. */
      var value = b.field === 'own.words' ? String(b.words || '') : read(b.field, null, data);
      setValue(el, b.kind, value, b);
      if (String(b.field).indexOf('clock') !== 0) signature.push(String(value));
    });
    markYours();
    var joined = signature.join('|');
    if (!quiet && lastSignature !== null && joined !== lastSignature && animation.replay_on_change
        && !animation.hold) {
      replay();
    }
    lastSignature = joined;
  }

  /* -----------------------------------------------------------------------
     A wired value holds. A page's own script that rewrites a wired element is
     answered before the browser paints. Our own writes are thrown away from
     the observer's queue, so it cannot set itself off; two sides rewriting
     each other are slowed to one go every quarter second after `BURST`. Only a
     change to a wired element is answered, and only a go that had to write
     something counts, so a ticker elsewhere costs nothing.
     ----------------------------------------------------------------------- */
  var BURST = 30;
  var observer = null;
  var burst = 0;
  var burstFrom = 0;
  var later = null;

  /* Draws the wiring again. True when that changed the page. */
  function reapply() {
    if (observer) observer.takeRecords();
    applyBindings(lastData, true);
    paintLooks();
    return Boolean(observer && observer.takeRecords().length);
  }

  function ownRecord(record) {
    for (var node = record.target; node; node = node.parentElement) {
      if (isOwn(node)) return true;
    }
    var moved = Array.prototype.slice.call(record.addedNodes || [])
      .concat(Array.prototype.slice.call(record.removedNodes || []));
    return moved.length > 0 && moved.every(isOwn);
  }

  /* A change inside a wired element, or a node put in or taken out that is or
     holds one. */
  function touchesWiring(records) {
    var wired = BINDINGS.map(function (b) { return find(b.selector); }).filter(Boolean);
    function holds(node) {
      return wired.some(function (el) { return node === el || (node.nodeType === 1 && node.contains(el)); });
    }
    return records.some(function (r) {
      return wired.some(function (el) { return el.contains(r.target); })
        || Array.prototype.some.call(r.addedNodes || [], holds)
        || Array.prototype.some.call(r.removedNodes || [], holds);
    });
  }

  function onMutations(all) {
    var records = Array.prototype.filter.call(all, function (r) { return !ownRecord(r); });
    if (!records.length) return;
    scheduleReport();
    keepLooks(records);
    if (!BINDINGS.length || !lastData || later || !touchesWiring(records)) return;
    var now = Date.now();
    if (now - burstFrom > 1000) { burstFrom = now; burst = 0; }
    if (burst >= BURST) {
      later = setTimeout(function () { later = null; reapply(); }, 250);
      return;
    }
    if (reapply()) burst += 1; /* holds */
  }

  function watchPage() {
    if (observer || typeof window.MutationObserver !== 'function'
        || (!framed && !BINDINGS.length && !hasLooks())) return;
    observer = new window.MutationObserver(onMutations);
    observer.observe(document.documentElement, { subtree: true, childList: true, characterData: true,
      attributes: true, attributeFilter: ['src', 'style', 'class', 'id', 'fill', 'stroke'] });
  }

  /* -----------------------------------------------------------------------
     Looks and kit (inbox 725). What an organiser changed on this overlay
     (`data-looks`) and what the whole show wears (`data-kit`), applied beside
     the file: nothing is written into it. Last wins: the file, `swap`, the kit
     variables, `pieces`. Everything is worked out from the designer's own
     value each time, so changing twice never drifts and clearing gives the
     original back. A page with neither attribute has not one style touched.
     ----------------------------------------------------------------------- */

  /* What a built in font key means on a page that carries no file for it. The
     server's `fonts` entry for the key wins over this. */
  var BUILT_IN = {
    clash: '"Vent Clash", "VentOverlayClash", "Clash Grotesk"',
    monument: '"Vent Monument", "VentOverlayMonument", "Monument Extended"',
    barlow: '"Vent Barlow", "VentOverlayBarlow", "Barlow Condensed"',
    astronum: '"Vent Astronum", "VentOverlayAstronum", "Astronum"',
    pixel: '"Vent Pixel", "VentOverlayPixel", "Silkscreen"'
  };
  var MOVED_MAX = 4000;

  function readJson(name, fallback) {
    try {
      var raw = tag && tag.getAttribute(name);
      return raw ? JSON.parse(raw) : fallback;
    } catch (e) {
      if (window.console) console.warn('V-ENT overlay: ' + name + ' unreadable', e);
      return fallback;
    }
  }
  function isMap(value) { return Boolean(value) && typeof value === 'object' && !Array.isArray(value); }

  var LOOKS = { pieces: {}, swap: {}, kit: {}, added: [] };
  var KIT = {};
  var KIT_LOGOS = {};  /* `logo` and `logo_secondary` to an address or an asset id */
  var ASSET_FONTS = {};
  var kitVars = [];
  var painted = [];   /* styles and elements holding a value of ours */
  var previewing = false;
  var editing = false;
  var looksStamp = '';

  function useLooks(raw) {
    var looks = isMap(raw) ? raw : {};
    LOOKS = {
      pieces: isMap(looks.pieces) ? looks.pieces : {},
      swap: isMap(looks.swap) ? looks.swap : {},
      kit: isMap(looks.kit) ? looks.kit : {},
      added: (Array.isArray(looks.added) ? looks.added : []).filter(fitsAdded).slice(0, 40)
    };
  }
  /* The kit as the server stores it, flattened to key and value. */
  function useKit(raw) {
    KIT = {};
    KIT_LOGOS = raw && isMap(raw.logos) ? raw.logos : {};
    ['colours', 'fonts'].forEach(function (list) {
      (raw && Array.isArray(raw[list]) ? raw[list] : []).forEach(function (row) {
        if (row && /^[a-z0-9_]{1,40}$/.test(row.key)) KIT[row.key] = String(row.value || '');
      });
    });
  }
  function useFonts(list) {
    ASSET_FONTS = {};
    (Array.isArray(list) ? list : []).forEach(function (f) {
      if (!f || typeof f.key !== 'string' || typeof f.url !== 'string') return;
      var family = String(f.family || '').replace(/['"\\;{}<>]/g, '').trim();
      var url = f.url.replace(/['\\\s<>]/g, '');
      if (family && url) ASSET_FONTS[f.key] = { family: family, url: url, weight: f.weight };
    });
  }
  function fontFiles() {
    return Object.keys(ASSET_FONTS).map(function (key) {
      var f = ASSET_FONTS[key];
      var path = f.url.split(/[?#]/)[0].toLowerCase();
      return { slot: f.family, url: f.url, weight: f.weight, format: /\.woff2$/.test(path) ? 'woff2'
        : /\.woff$/.test(path) ? 'woff' : /\.otf$/.test(path) ? 'opentype' : 'truetype' };
    });
  }

  /* The overlay's own value for a kit entry beats the show's. */
  function kitValue(key) {
    return Object.prototype.hasOwnProperty.call(LOOKS.kit, key) && LOOKS.kit[key]
      ? String(LOOKS.kit[key]) : (KIT[key] || '');
  }
  /* A COLOUR or a FONT of the contract, as CSS; '' when it names nothing. */
  function colourValue(value) {
    var kit = /^kit:([a-z0-9_]{1,40})$/.exec(String(value));
    var hex = kit ? kitValue(kit[1]) : String(value);
    return /^#[0-9a-f]{6}$/i.test(hex) ? hex : '';
  }
  function fontKey(value) {
    var kit = /^kit:([a-z0-9_]{1,40})$/.exec(String(value));
    return kit ? kitValue(kit[1]) : String(value);
  }
  /* A built in face this page has no file for: keep a fallback behind it. */
  function unserved(value) {
    var key = fontKey(value);
    return Object.prototype.hasOwnProperty.call(BUILT_IN, key)
      && !Object.prototype.hasOwnProperty.call(ASSET_FONTS, key);
  }
  function fontValue(value) {
    var key = fontKey(value);
    if (Object.prototype.hasOwnProperty.call(ASSET_FONTS, key)) return '"' + ASSET_FONTS[key].family + '"';
    return Object.prototype.hasOwnProperty.call(BUILT_IN, key) ? BUILT_IN[key] : '';
  }
  function kitVar(key) { return '--kit-' + key.replace(/_/g, '-'); }

  /* How far apart two colours are to the eye, 1 to 21 (WCAG). */
  function contrast(a, b) {
    var light = [a, b].map(function (hex) {
      var c = [1, 3, 5].map(function (at) {
        var v = parseInt(hex.slice(at, at + 2), 16) / 255;
        return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
      });
      return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
    });
    return (Math.max(light[0], light[1]) + 0.05) / (Math.min(light[0], light[1]) + 0.05);
  }
  /* The first of `list` that reads on `ground`, else the one that reads best. */
  function readable(ground, list, enough) {
    var fits = list.filter(function (hex) { return contrast(hex, ground) >= (enough || 4.5); });
    return fits[0] || list.slice().sort(function (a, b) {
      return contrast(b, ground) - contrast(a, ground); })[0];
  }

  /* A page names its own three colours, `data-vent-colours="main second text"`
     on <html>, and gets back words that read whatever kit is put on it:
     `--vent-on-primary` and `--vent-on-secondary` for words on those colours,
     `--vent-on-primary-large` for words of 40px and up on the main one (3 is
     enough there, so off white stays on a strong red),
     `--vent-accent` for words in the main colour on the second. */
  function readingVars(want) {
    var own = String(document.documentElement.getAttribute('data-vent-colours') || '').split(/\s+/);
    if (own.length !== 3) return;
    var now = ['primary', 'secondary', 'text'].map(function (key, i) {
      return colourValue(want[kitVar(key)] || own[i]);
    });
    if (!now[0] || !now[1] || !now[2]) return;
    var words = [now[2], '#F4F2EE', '#111215'];
    want['--vent-on-primary'] = readable(now[0], words);
    want['--vent-on-primary-large'] = readable(now[0], words, 3);
    want['--vent-on-secondary'] = readable(now[1], words);
    /* Accent words are large, so 3 is enough for them. */
    want['--vent-accent'] = contrast(now[0], now[1]) >= 3 ? now[0] : want['--vent-on-secondary'];
  }

  function applyVars() {
    var style = document.documentElement.style;
    var want = {};
    var keys = Object.keys(KIT).concat(Object.keys(LOOKS.kit));
    keys.forEach(function (key) {
      if (!/^[a-z0-9_]{1,40}$/.test(key)) return;
      var raw = kitValue(key);
      var value = /^#/.test(raw) ? colourValue(raw) : fontValue(raw);
      if (value) want[kitVar(key)] = value;
    });
    readingVars(want);
    kitVars.forEach(function (name) { if (!want[name]) style.removeProperty(name); });
    Object.keys(want).forEach(function (name) {
      if (style.getPropertyValue(name) !== want[name]) style.setProperty(name, want[name]);
    });
    kitVars = Object.keys(want);
  }

  /* ------------------------------------------------- declarations, colours */

  /* `name: value !important` pairs of a cssText, quotes and brackets kept
     whole. Read this way, not by longhand: a shorthand holding a var() has no
     longhand values. */
  function declarations(text) {
    var out = [];
    var depth = 0;
    var quote = '';
    var from = 0;
    function add(to) {
      var piece = text.slice(from, to);
      var at = piece.indexOf(':');
      from = to + 1;
      if (at < 0) return;
      var value = piece.slice(at + 1).trim();
      var priority = /\s*!\s*important$/i.test(value) ? 'important' : '';
      if (priority) value = value.replace(/\s*!\s*important$/i, '');
      out.push({ name: piece.slice(0, at).trim(), value: value, priority: priority });
    }
    for (var i = 0; i < text.length; i += 1) {
      var c = text.charAt(i);
      if (quote) {
        if (c === '\\') i += 1; else if (c === quote) quote = '';
      } else if (c === '"' || c === "'") quote = c;
      else if (c === '(') depth += 1;
      else if (c === ')') depth -= 1;
      else if (c === ';' && !depth) add(i);
    }
    add(text.length);
    return out;
  }

  function splitTop(text, mark) {
    var out = [];
    var depth = 0;
    var quote = '';
    var from = 0;
    for (var i = 0; i < text.length; i += 1) {
      var c = text.charAt(i);
      if (quote) { if (c === quote) quote = ''; } else if (c === '"' || c === "'") quote = c;
      else if (c === '(') depth += 1;
      else if (c === ')') depth -= 1;
      else if (c === mark && !depth) { out.push(text.slice(from, i).trim()); from = i + 1; }
    }
    out.push(text.slice(from).trim());
    return out.filter(Boolean);
  }

  /* A colour, or a url or a string that must be stepped over. */
  var TOKEN = /url\(\s*(?:"[^"]*"|'[^']*'|[^)]*)\)|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})(?![0-9a-z_-])|rgba?\([^()]*\)/gi;

  /* {hex: '#rrggbb', a: 0..1 or null}, or null for what is no colour. */
  function parseColour(token) {
    var m = /^#([0-9a-f]+)$/i.exec(token);
    if (m) {
      var h = m[1];
      if (h.length < 5) h = h.replace(/./g, '$&$&');
      if (h.length !== 6 && h.length !== 8) return null;
      return { hex: '#' + h.slice(0, 6).toLowerCase(),
        a: h.length === 8 ? Math.round(parseInt(h.slice(6), 16) / 255 * 1000) / 1000 : null };
    }
    m = /^rgba?\(\s*([\d.]+%?)[\s,]+([\d.]+%?)[\s,]+([\d.]+%?)\s*(?:[,/]\s*([\d.]+%?)\s*)?\)$/i.exec(token);
    if (!m) return null;
    var hex = [1, 2, 3].map(function (n) {
      var v = /%$/.test(m[n]) ? parseFloat(m[n]) * 2.55 : Number(m[n]);
      return ('0' + Math.max(0, Math.min(255, Math.round(v))).toString(16)).slice(-2);
    }).join('');
    var a = m[4] === undefined ? null : /%$/.test(m[4]) ? parseFloat(m[4]) / 100 : Number(m[4]);
    return { hex: '#' + hex, a: a };
  }

  function swapColours(value, swap) {
    return value.replace(TOKEN, function (token) {
      var colour = parseColour(token);
      var to = colour && swap.colours[colour.hex];
      if (!to) return token;
      if (colour.a === null || colour.a >= 1) return to;
      var n = parseInt(to.slice(1), 16);
      return 'rgba(' + [n >> 16 & 255, n >> 8 & 255, n & 255].join(', ') + ', ' + colour.a + ')';
    });
  }

  function bareName(name) { return name.replace(/^(["'])([\s\S]*)\1$/, '$2').trim().toLowerCase(); }

  /* A `font-family` list, `var(--x, "Name")` fallbacks included. */
  function swapFamilies(value, swap) {
    var changed = false;
    var out = splitTop(value, ',').map(function (item) {
      var call = /^var\(\s*(--[\w-]+)\s*,([\s\S]*)\)$/.exec(item);
      if (call) {
        var inner = swapFamilies(call[2].trim(), swap);
        if (inner === call[2].trim()) return item;
        changed = true;
        return 'var(' + call[1] + ', ' + inner + ')';
      }
      var to = swap.fonts[bareName(item)];
      if (!to) return item;
      changed = true;
      return swap.behind[bareName(item)] ? to + ', ' + item : to;
    });
    return changed ? out.join(', ') : value;
  }

  /* The family list of a `font` shorthand is what follows its size. */
  var FONT_SHORTHAND = /^([\s\S]*?(?:\d(?:px|em|rem|%|vw|vh|vmin|pt)|calc\([^)]*\))(?:\s*\/\s*[\w.%]+)?\s+)([\s\S]+)$/;

  function swapValue(name, value, swap) {
    if (!swap || name.indexOf('--kit-') === 0) return value;
    if (name === 'font-family') return swapFamilies(value, swap);
    if (name === 'font') {
      var parts = FONT_SHORTHAND.exec(value);
      if (parts) return swapColours(parts[1], swap) + swapFamilies(parts[2], swap);
    }
    var out = swapColours(value, swap);
    return name.indexOf('--') === 0 ? swapFamilies(out, swap) : out;
  }

  /* The page's swap, or a piece's own (same shape). */
  function compileSwap(from) {
    var swap = { colours: Object.create(null), fonts: Object.create(null), behind: Object.create(null) };
    var any = false;
    var source = from || LOOKS.swap;
    var colours = isMap(source.colours) ? source.colours : {};
    Object.keys(colours).forEach(function (key) {
      var from = parseColour(String(key));
      var to = colourValue(colours[key]);
      if (from && to) { swap.colours[from.hex] = to; any = true; }
    });
    var fonts = isMap(source.fonts) ? source.fonts : {};
    Object.keys(fonts).forEach(function (key) {
      var to = fontValue(fonts[key]);
      if (to) { swap.fonts[bareName(key)] = to; swap.behind[bareName(key)] = unserved(fonts[key]); any = true; }
    });
    return any ? swap : null;
  }

  /* -------------------------------------------------------------- painting */

  /* A style or an element's attributes, read and written the same way. */
  function styleBox(style) {
    return {
      holder: style,
      style: true,
      get: function (n) { return style.getPropertyValue(n); },
      priority: function (n) { return style.getPropertyPriority(n); },
      set: function (n, v, p) { if (v === '') style.removeProperty(n); else style.setProperty(n, v, p); }
    };
  }
  function attrBox(el) {
    return {
      holder: el,
      get: function (n) { return el.getAttribute(n) || ''; },
      priority: function () { return ''; },
      set: function (n, v) { if (v === '') el.removeAttribute(n); else el.setAttribute(n, v); }
    };
  }

  function byName(text) {
    var out = {};
    declarations(text || '').forEach(function (d) { out[d.name] = d; });
    return out;
  }

  /* A style's text as it was before our first write, with what somebody else
     has written since. Needed because a shorthand holding var() cannot be put
     back name by name: writing one longhand over it empties the others. */
  function wholeOf(style) {
    var now = style.cssText || '';
    var was = style.__ventWhole;
    var memory = style.__ventPaint;
    if (!memory || !was) return { before: now, theirs: {} };
    if (now === was.after) return was;
    /* Nothing of ours is left in it: they wrote the whole thing anew. */
    var ours = Object.keys(memory).some(function (n) {
      return memory[n].written !== '' && style.getPropertyValue(n) === memory[n].written;
    });
    if (!ours) return { before: now, theirs: {} };
    var then = byName(was.after);
    var here = byName(now);
    Object.keys(then).concat(Object.keys(here)).forEach(function (n) {
      var a = then[n];
      var b = here[n];
      if (a && b && a.value === b.value && a.priority === b.priority) return;
      if (b ? b.value !== '' : a.value !== '') was.theirs[n] = b || null;
    });
    return was;
  }

  /* Each name gets our override, else the swap of the designer's value, else
     the designer's value. When one of ours is let go on a style, its whole
     text goes back first and what still stands is written over it. */
  function paint(box, node, names, overrides, swap) {
    var holder = box.holder;
    var whole = box.style ? wholeOf(holder) : null;
    var released = write(box, names, overrides, swap);
    if (released && whole) {
      holder.cssText = whole.before;
      Object.keys(whole.theirs).forEach(function (n) {
        var d = whole.theirs[n];
        if (d) holder.setProperty(n, d.value, d.priority); else holder.removeProperty(n);
      });
      holder.__ventPaint = null;
      write(box, swap ? namesIn(holder) : [], overrides, swap);
    }
    if (whole) {
      whole.after = holder.cssText || '';
      holder.__ventWhole = holder.__ventPaint ? whole : null;
    }
    if (holder.__ventPaint && !holder.__ventListed) {
      holder.__ventListed = true;
      painted.push({ box: box, node: node });
    }
  }

  /* What we wrote is remembered; anything else found there is somebody's newer
     value and becomes the designer's. True when a name of ours was let go. */
  function write(box, names, overrides, swap) {
    var holder = box.holder;
    var released = false;
    var memory = holder.__ventPaint || {};
    var all = names.concat(Object.keys(memory), Object.keys(overrides));
    var done = {};
    all.sort(function (a, b) { return (a in overrides ? 1 : 0) - (b in overrides ? 1 : 0); });
    all.forEach(function (name) {
      if (done[name]) return;
      done[name] = true;
      var value = box.get(name);
      var priority = box.priority(name);
      var m = memory[name];
      var base = m && value === m.written && priority === m.priority ? m.base
        : { v: value, p: priority };
      var to = overrides[name] || { v: swap ? swapValue(name, base.v, swap) : base.v, p: base.p };
      var same = to.v === base.v && to.p === base.p;
      var target = to.v + '\n' + to.p;
      if (!m || value !== m.written || target !== m.target) {
        if (to.v !== value || to.p !== priority) box.set(name, to.v, to.p);
      }
      if (same) {
        if (m) released = true;
        delete memory[name];
      } else memory[name] = { base: base, written: box.get(name), priority: box.priority(name), target: target };
    });
    holder.__ventPaint = Object.keys(memory).length ? memory : null;
    return released;
  }

  var PAINTED_ATTRS = ['fill', 'stroke', 'stop-color'];

  function namesIn(style) { return declarations(style.cssText || '').map(function (d) { return d.name; }); }

  function paintElement(el, want, swap) {
    if (el.style) {
      paint(styleBox(el.style), el, swap ? namesIn(el.style) : [], want ? overridesFor(el, want) : {}, swap);
    }
    if (el.localName === 'img' || el.localName === 'video') dressPicture(el, want ? want.src : '');
    var names = swap ? PAINTED_ATTRS.filter(function (n) { return el.getAttribute(n) !== null; }) : [];
    if (names.length || el.__ventPaint) paint(attrBox(el), el, names, {}, swap);
  }

  /* Every style rule of the page's own sheets, keyframes and nested rules
     included. A sheet from elsewhere refuses to be read, and is left. */
  function eachRule(visit) {
    function walk(rules) {
      Array.prototype.forEach.call(rules || [], function (r) {
        if (r.style && r.type !== 5) visit(r);
        var inner = null;
        try { inner = r.cssRules; } catch (e) { /* refused */ }
        if (inner && inner.length) walk(inner);
      });
    }
    Array.prototype.forEach.call(document.styleSheets || [], function (sheet) {
      if (sheet.ownerNode && isOwn(sheet.ownerNode)) return;
      var rules = null;
      try { rules = sheet.cssRules; } catch (e) { return; }
      walk(rules);
    });
  }

  function hasLooks() {
    return Object.keys(LOOKS.pieces).length > 0 || LOOKS.added.length > 0
      || Object.keys(LOOKS.swap).some(function (k) {
      return isMap(LOOKS.swap[k]) && Object.keys(LOOKS.swap[k]).length > 0;
    });
  }

  /* ---------------------------------------------------------------- pieces */

  function number(value, low, high) {
    return typeof value === 'number' && isFinite(value) && value >= low && value <= high ? value : null;
  }
  /* A picture is an asset's id, or one of the kit's logos: the state sends
     those as addresses, so one change there moves every overlay using it. */
  function pictureUrl(id) {
    var kit = /^kit:(logo|logo_secondary)$/.exec(String(id));
    if (kit) {
      var logo = String(KIT_LOGOS[kit[1]] || '');
      if (/^(\/|https?:|data:image\/)/.test(logo)) return logo.replace(/['"\\\s<>]/g, '');
      id = logo; /* an asset id, as the kit is stored */
    }
    if (!/^\d{1,9}$/.test(String(id))) return '';
    var row = ((lastData && lastData.assets) || []).filter(function (a) { return String(a.id) === String(id); })[0];
    return row ? String(row.url || '') : '';
  }

  /* A piece inside a repeated row is every row's. Only a true list counts: one
     marked or wired, or one whose rows are not listed on their own, so the two
     sides of a scorebug stay two. */
  function rowsIn(list) {
    if (list.getAttribute('data-vent-repeat') !== null) return childrenOf(list);
    if (list.__ventBindTemplate) {
      return childrenOf(list).filter(function (c) { return !isKept(list, c); });
    }
    if (list === document.body) return null;
    var rows = rowsOf(list);
    return rows && !openRows(rows) ? rows : null;
  }
  function spread(node, ids) {
    for (var row = node; row && parentOf(row); row = parentOf(row)) {
      var list = parentOf(row);
      var rows = rowsIn(list);
      if (!rows || rows.indexOf(row) === -1) continue;
      var rest = row === node ? '' : pathOf(node, row, ids);
      return spread(list, ids).reduce(function (out, one) {
        (rowsIn(one) || []).forEach(function (r) {
          var hit = rest ? partOf(r, rest) : r;
          if (hit) out.push(hit);
        });
        return out;
      }, []);
    }
    return [node];
  }
  function targetsOf(selector, ids) {
    if (typeof selector !== 'string' || selector.length > 300
        || !(/^[\w#.:() >-]+$/.test(selector) || ADDED_PATH.test(selector))) return [];
    var node = find(selector);
    return node ? spread(node, ids) : [];
  }

  /* What the design drew there before anything of ours. */
  function drawnFirst(el) {
    if (el.__ventFirst && el.style.__ventPaint) return el.__ventFirst;
    var look = computed(el) || {};
    el.__ventFirst = { display: look.display || '', translate: look.translate || '',
      scale: look.scale || '', image: look.backgroundImage || 'none', family: look.fontFamily || '' };
    return el.__ventFirst;
  }

  function moveBy(base, dx, dy) {
    var parts = base && base !== 'none' ? splitTop(base, ' ') : [];
    return [dx, dy].map(function (by, i) {
      var was = parts[i] || '0px';
      if (!by) return was;
      return was === '0px' || was === '0' ? by + 'px' : 'calc(' + was + ' + ' + by + 'px)';
    }).join(' ');
  }

  function colourCss(value) {
    var resolved = colourValue(value);
    if (!resolved) return '';
    return /^kit:/.test(value) ? 'var(' + kitVar(String(value).slice(4)) + ')' : resolved;
  }
  /* A font of the contract as a `font-family`; `family` is the designer's. */
  function faceOf(value, family) {
    if (!value || !fontValue(value)) return '';
    var face = /^kit:/.test(value) ? 'var(' + kitVar(value.slice(4)) + ')' : fontValue(value);
    if (unserved(value)) {
      if (family) face += ', ' + family;
      if (!/(^|,)\s*(sans-serif|serif|monospace)\s*$/.test(family)) face += ', sans-serif';
    }
    return face;
  }
  /* A PAINT: one colour, or a gradient of 2 to 6 stops. */
  function paintOf(value) {
    if (typeof value === 'string') return colourCss(value) ? { solid: colourCss(value) } : null;
    if (!isMap(value) || value.kind !== 'linear' || !Array.isArray(value.stops)) return null;
    var angle = number(value.angle, 0, 360);
    var stops = value.stops.slice(0, 6).map(function (stop) {
      var colour = Array.isArray(stop) ? colourCss(stop[0]) : '';
      return colour && number(stop[1], 0, 100) !== null ? [colour, stop[1]] : null;
    }).filter(Boolean);
    if (angle === null || stops.length < 2) return null;
    return { angle: angle, stops: stops, css: 'linear-gradient(' + angle + 'deg, '
      + stops.map(function (s) { return s[0] + ' ' + s[1] + '%'; }).join(', ') + ')' };
  }

  /* An SVG shape cannot take a CSS gradient, so it is given one of our own, in
     an svg of the runtime's: one definition per paint, shared by all who wear
     it, so words rewrapped for hours add none. */
  var SVG_NS = 'http://www.w3.org/2000/svg';
  var paintHost = null;
  var paintCount = 0;
  var gradients = {};   /* the paint as CSS to its definition */
  function svgPaint(paint) {
    if (paint.solid) return paint.solid;
    if (!paintHost || !document.documentElement.contains(paintHost)) {
      paintHost = document.createElementNS(SVG_NS, 'svg');
      paintHost.setAttribute('data-vent-own', 'paints');
      paintHost.setAttribute('width', '0');
      paintHost.setAttribute('height', '0');
      paintHost.setAttribute('style', 'position:absolute');
      document.body.appendChild(paintHost);
    }
    var node = gradients[paint.css];
    if (!node || node.parentElement !== paintHost) {
      node = gradients[paint.css] = document.createElementNS(SVG_NS, 'linearGradient');
      paintCount += 1;
      node.setAttribute('id', 'vent-paint-' + paintCount);
      paintHost.appendChild(node);
      var turn = paint.angle * Math.PI / 180;
      var x = Math.round(Math.sin(turn) * 500) / 1000;
      var y = Math.round(Math.cos(turn) * 500) / 1000;
      [['x1', 0.5 - x], ['y1', 0.5 + y], ['x2', 0.5 + x], ['y2', 0.5 - y]].forEach(function (end) {
        node.setAttribute(end[0], String(end[1]));
      });
      paint.stops.forEach(function (s) {
        var stop = document.createElementNS(SVG_NS, 'stop');
        stop.setAttribute('offset', s[1] + '%');
        stop.setAttribute('style', 'stop-color: ' + s[0]);
        node.appendChild(stop);
      });
    }
    return 'url("#' + node.getAttribute('id') + '")';
  }

  /* A definition nothing on the page names any more goes. */
  function prunePaints() {
    var keys = Object.keys(gradients);
    if (!keys.length) return;
    var used = {};
    Array.prototype.forEach.call(document.querySelectorAll('[style]'), function (el) {
      (String(el.getAttribute('style')).match(/#vent-paint-\d+/g) || []).forEach(function (ref) {
        used[ref.slice(1)] = true;
      });
    });
    keys.forEach(function (css) {
      var node = gradients[css];
      if (used[node.getAttribute('id')]) return;
      if (node.parentElement) node.parentElement.removeChild(node);
      delete gradients[css];
    });
  }

  function variableOf(node, name, rules) {
    for (var walk = node; walk && walk.nodeType === 1; walk = walk.parentElement) {
      var value = cascade(walk, rules, true, false)[name];
      if (value) return value;
    }
    return '';
  }

  /* A piece's own swap: worked from what the design declares there, so one red
     changes in this piece and stays everywhere else. */
  var pieceRules = null;
  function pieceSwap(el, swap, top, set) {
    var rules = pieceRules || (pieceRules = sheetRules());
    var given = cascade(el, rules, true, false);
    PAINTED_ATTRS.slice(0, 3).forEach(function (name) {
      var memory = el.__ventPaint && el.__ventPaint[name];
      var value = memory ? memory.base.v : el.getAttribute(name);
      if (value && !given[name]) given[name] = value;
    });
    if (top) {
      ['color', 'font-family'].forEach(function (name) {
        if (!given[name]) given[name] = inherited(el, name, rules, true);
      });
    }
    function lookup(name) { return variableOf(el, name, rules); }
    Object.keys(given).forEach(function (name) {
      if (name !== 'color' && name !== 'font-family' && !PAINTS.test(name)) return;
      var value = resolveVars(given[name] || '', lookup, 0);
      var next = swapValue(name, value, swap);
      if (next === value) return;
      if (name === 'background-color') {
        if (/gradient\(/.test(next)) name = 'background-image';
        else if (!parseColour(next)) next = (next.match(TOKEN) || []).filter(parseColour)[0] || next;
      }
      set(name, next);
    });
  }

  function overridesFor(el, want) {
    var out = {};
    function set(name, value) { out[name] = { v: String(value), p: 'important' }; }
    var p = want.piece;
    var first = drawnFirst(el);
    var svg = Boolean(el.ownerSVGElement);
    (want.swaps || []).forEach(function (one) { pieceSwap(el, one.swap, one.top === el, set); });
    var colour = p.colour ? paintOf(p.colour) : null;
    var fill = p.fill ? paintOf(p.fill) : null;
    var stroke = p.stroke && svg ? paintOf(p.stroke) : null;
    /* A gradient on words is drawn by parts, so the box keeps its ground. */
    if (colour && colour.solid) set('color', colour.solid);
    else if (colour && svg) set('fill', svgPaint(colour));
    if (fill && svg) set('fill', svgPaint(fill));
    else if (fill && fill.solid) {
      set('background-color', fill.solid);
      if (/gradient/.test(first.image)) set('background-image', 'none');
    } else if (fill) set('background-image', fill.css);
    if (stroke) set('stroke', svgPaint(stroke));
    var face = faceOf(p.font, first.family);
    if (face) set('font-family', face);
    if (number(p.size, 8, 600) !== null) set('font-size', p.size + 'px');
    if (number(p.weight, 100, 900) !== null) set('font-weight', p.weight);
    if (p.align === 'left' || p.align === 'center' || p.align === 'right') set('text-align', p.align);
    var dx = number(p.dx, -MOVED_MAX, MOVED_MAX) || 0;
    var dy = number(p.dy, -MOVED_MAX, MOVED_MAX) || 0;
    var scale = number(p.scale, 0.1, 5);
    if (dx || dy) set('translate', moveBy(first.translate, dx, dy));
    if (scale !== null) {
      var was = first.scale && first.scale !== 'none' ? first.scale.split(' ') : ['1'];
      set('scale', was.map(function (v) { return Number(v) * scale || scale; }).join(' '));
    }
    /* A bare inline word cannot be moved or scaled. One the page has put away
       stays away. */
    if ((dx || dy || scale !== null) && first.display === 'inline'
        && el.style.getPropertyValue('display') !== 'none') set('display', 'inline-block');
    if (p.hidden === true) set('visibility', 'hidden');
    /* An added picture draws its own (it is an img inside). */
    if (el.getAttribute('data-vent-added') !== null) return out;
    var picture = p.picture === undefined ? '' : pictureUrl(p.picture);
    var isMedia = el.localName === 'img' || el.localName === 'video';
    var fit = p.fit === 'contain' || p.fit === 'cover' ? p.fit : '';
    if (fit) set(isMedia ? 'object-fit' : 'background-size', fit);
    /* A kit logo the kit does not have is no picture, not the design's own. */
    if (/^kit:/.test(p.picture) && !picture) {
      if (isMedia) set('visibility', 'hidden'); else set('background-image', 'none');
    }
    if (picture && !isMedia) {
      set('background-image', 'url("' + picture.replace(/"/g, '%22') + '")');
      if (first.image === 'none') {
        set('background-size', fit || 'cover');
        set('background-position', 'center');
        set('background-repeat', 'no-repeat');
      }
    }
    return out;
  }

  /* -----------------------------------------------------------------------
     Detail inside one sentence (inbox 728). Parts are spans of ours round some
     of the words; the words themselves never change. The designer's text node
     is set aside and put back, so clearing leaves the page's own nodes.
     Letters are what a reader sees as one; spaces are not counted.
     ----------------------------------------------------------------------- */
  function graphemes(text) {
    if (typeof Intl === 'object' && Intl.Segmenter) {
      return Array.from(new Intl.Segmenter().segment(text), function (s) { return s.segment; });
    }
    return text.match(/[\s\S][\u0300-\u036f]*/g) || [];
  }
  function sameAs(g) { return /^\s+$/.test(g) ? ' ' : g.normalize('NFC').toLowerCase(); }

  /* Which of the letters of `all` a part reaches. */
  function reached(at, all) {
    var out = [];
    if (!isMap(at)) return out;
    if (at.by === 'text') {
      var want = graphemes(String(at.is || '').replace(/\s+/g, ' ')).map(sameAs);
      var seq = [];
      var where = [];
      all.forEach(function (g, i) {
        var s = sameAs(g);
        if (s === ' ' && seq[seq.length - 1] === ' ') return;
        seq.push(s);
        where.push(i);
      });
      for (var i = 0; want.length && i + want.length <= seq.length; i += 1) {
        if (!want.every(function (w, n) { return seq[i + n] === w; })) continue;
        for (var j = where[i]; j <= where[i + want.length - 1]; j += 1) out.push(j);
        i += want.length - 1;
      }
      return out;
    }
    if ((at.by !== 'words' && at.by !== 'letters') || !Number.isInteger(at.from) || !Number.isInteger(at.to)) {
      return out;
    }
    var count = -1;
    var inWord = false;
    var index = all.map(function (g) {
      if (/^\s+$/.test(g)) { inWord = false; return -1; }
      if (at.by === 'letters' || !inWord) count += 1;
      inWord = true;
      return count;
    });
    var from = at.from < 0 ? count + 1 + at.from : at.from;
    var to = at.to < 0 ? count + 1 + at.to : at.to;
    var first = -1;
    var last = -1;
    index.forEach(function (n, i) {
      if (n < 0 || n < from || n > to) return;
      if (first < 0) first = i;
      last = i;
    });
    for (var k = first; first >= 0 && k <= last; k += 1) out.push(k);
    return out;
  }

  /* What each part asks for, as CSS. A gradient on the whole piece is a part
     under the others, so it is drawn through the letters. */
  function partStyles(el, want) {
    var piece = want ? want.piece : {};
    var list = Array.isArray(piece.parts) ? piece.parts.slice(0, 24) : [];
    if (isMap(piece.colour) && !(el.ownerSVGElement && el.localName !== 'text' && el.localName !== 'tspan')) {
      list = [{ at: { by: 'letters', from: 0, to: -1 }, colour: piece.colour }].concat(list);
    }
    if (!list.length) return [];
    var family = drawnFirst(el).family;
    return list.map(function (part) {
      var css = {};
      if (!isMap(part)) return { at: null, css: css }; /* dropped below */
      var colour = part.colour ? paintOf(part.colour) : null;
      var face = faceOf(part.font, family);
      if (colour) css.colour = colour;
      if (face) css['font-family'] = face;
      if (number(part.size, 8, 600) !== null) css['font-size'] = part.size + 'px';
      if (number(part.weight, 100, 900) !== null) css['font-weight'] = String(part.weight);
      if (part.italic === true) css['font-style'] = 'italic';
      if (part.fill && colourCss(part.fill)) css.fill = colourCss(part.fill);
      if (number(part.dy, -400, 400)) css.top = part.dy + 'px';
      return { at: part.at, css: css };
    }).filter(function (part) { return Object.keys(part.css).length > 0; });
  }

  function newSpan(svg) {
    var span = svg ? document.createElementNS(SVG_NS, 'tspan') : document.createElement('span');
    span.setAttribute('data-vent-part', '');
    /* The design's own rules for a span are not meant for ours. */
    if (!svg) span.setAttribute('style', 'all: unset');
    return span;
  }

  function dressSpan(css, words, svg) {
    var span = newSpan(svg);
    var inner = span;
    function set(name, value) { inner.style.setProperty(name, value, 'important'); }
    ['font-family', 'font-size', 'font-weight', 'font-style'].forEach(function (name) {
      if (css[name]) set(name, css[name]);
    });
    if (css.top && !svg) { set('position', 'relative'); set('top', css.top); }
    if (css.fill && !svg) set('background-color', css.fill);
    var paint = css.colour;
    if (paint && svg) set('fill', svgPaint(paint));
    else if (paint && paint.solid) {
      set('color', paint.solid);
      set('-webkit-text-fill-color', paint.solid);
    } else if (paint) {
      /* Its own span when there is a ground too: clipping would take it. */
      if (css.fill) inner = span.appendChild(newSpan(false));
      set('background-image', paint.css);
      set('-webkit-background-clip', 'text');
      set('background-clip', 'text');
      set('color', 'transparent');
      set('-webkit-text-fill-color', 'transparent');
      set('text-shadow', 'none');
    }
    inner.appendChild(document.createTextNode(words));
    return span;
  }

  function textNodes(node, out) {
    Array.prototype.forEach.call(node.childNodes, function (n) {
      if (n.nodeType === 3) out.push(n);
      else if (n.nodeType === 1 && !isOwn(n) && !/^(script|style)$/.test(n.localName)) textNodes(n, out);
    });
    return out;
  }
  function textsIn(node) { return node.nodeType === 3 ? [node] : textNodes(node, []); }

  function unwrap(el) {
    var held = el.__ventParts;
    if (!held) return;
    held.made.forEach(function (m) {
      var there = m.nodes.filter(function (n) { return n.parentNode === m.parent; });
      /* A script that wrote into one of ours meant it for its own node. */
      m.chunks.forEach(function (c) {
        if (c[0].nodeValue !== c[1] && m.orig.nodeValue === m.value) m.orig.nodeValue = c[0].nodeValue;
      });
      if (there.length) m.parent.insertBefore(m.orig, there[0]);
      there.forEach(function (n) { m.parent.removeChild(n); });
      m.orig.__ventHome = null;
    });
    el.__ventParts = null;
    wrapped.splice(wrapped.indexOf(el), 1);
  }

  /* Still as we left it: same asking, same words, our nodes where we put them. */
  function standing(el, key) {
    var held = el.__ventParts;
    return Boolean(held) && held.key === key && el.textContent === held.text
      && held.made.every(function (m) {
        return m.orig.nodeValue === m.value
          && m.nodes.every(function (n) { return n.parentNode === m.parent; })
          && m.chunks.every(function (c) { return c[0].nodeValue === c[1]; });
      });
  }

  /* A piece's words belong to the nearest piece with parts. The wrapped ones
     round this one give its words up, then take what is left again. */
  function applyParts(el, want) {
    var styles = partStyles(el, want);
    if (!styles.length && !el.__ventParts) return;
    var key = JSON.stringify(styles);
    if (styles.length && standing(el, key)) return;
    var round = wrapped.filter(function (other) { return other !== el && other.contains(el); });
    round.forEach(unwrap);
    unwrap(el);
    if (styles.length) wrap(el, styles, key);
    round.forEach(function (other) { applyParts(other, other.__ventWant); });
  }

  function anothers(node, el) {
    for (var walk = node.parentNode; walk && walk !== el; walk = walk.parentNode) {
      if (walk.__ventParts) return true;
    }
    return false;
  }

  function holdsBoxes(node) {
    var look = computed(node);
    while (look && look.display === 'contents' && node.parentElement) {
      node = node.parentElement;
      look = computed(node);
    }
    return Boolean(look) && /flex|grid|table(?!-cell|-caption)/.test(look.display || '');
  }

  /* A script that writes `el.firstChild.nodeValue` meets our span where its
     text node stood, so the span hands the words on to the node set aside. */
  function writesThrough(span, orig) {
    ['nodeValue', 'data'].forEach(function (name) {
      Object.defineProperty(span, name, {
        configurable: true,
        get: function () { return orig.nodeValue; },
        set: function (value) { orig.nodeValue = value; }
      });
    });
  }

  function wrap(el, styles, key) {
    var nodes = textNodes(el, []);
    var all = graphemes(nodes.map(function (n) { return n.nodeValue; }).join(''));
    var wears = all.map(function () { return []; });
    styles.forEach(function (part, n) {
      reached(part.at, all).forEach(function (i) { wears[i].push(n); });
    });
    var made = [];
    var at = 0;
    var counted = 0;
    var end = 0;
    nodes.forEach(function (orig) {
      var parent = orig.parentNode;
      var value = orig.nodeValue;
      end += value.length;
      var runs = [];
      for (; at < all.length && counted < end; at += 1) {
        var mine = wears[at].join(',');
        if (!runs.length || runs[runs.length - 1].mine !== mine) {
          runs.push({ mine: mine, parts: wears[at], words: '' });
        }
        runs[runs.length - 1].words += all[at];
        counted += all[at].length;
      }
      if (!runs.some(function (run) { return run.mine; }) || anothers(orig, el)) return;
      /* The space between the items of a flex, grid or table box is no box at
         all, and a span round it would become one. */
      if (/^[ \t\r\n\f]*$/.test(value) && holdsBoxes(parent)) return;
      var svg = Boolean(parent.ownerSVGElement) || parent.localName === 'svg';
      var fresh = runs.map(function (run) {
        if (!run.mine) return document.createTextNode(run.words);
        var css = {};
        run.parts.forEach(function (n) {
          Object.keys(styles[n].css).forEach(function (k) { css[k] = styles[n].css[k]; });
        });
        return dressSpan(css, run.words, svg);
      });
      /* In a flex or grid box every span would be a column of its own. */
      var look = svg ? null : computed(parent);
      if (look && /flex|grid/.test(look.display || '')) {
        var holder = newSpan(false);
        fresh.forEach(function (n) { holder.appendChild(n); });
        fresh = [holder];
      }
      if (fresh[0].nodeType === 1) writesThrough(fresh[0], orig);
      fresh.forEach(function (n) { parent.insertBefore(n, orig); });
      parent.removeChild(orig);
      orig.__ventHome = el;
      if (observer) observer.observe(orig, { characterData: true });
      var chunks = fresh.reduce(function (out, n) { return out.concat(textsIn(n)); }, []);
      made.push({ orig: orig, value: value, parent: parent, nodes: fresh,
        chunks: chunks.map(function (c) { return [c, c.nodeValue]; }) });
    });
    if (!made.length) return;
    el.__ventParts = { key: key, text: el.textContent, made: made };
    wrapped.push(el);
  }

  /* -----------------------------------------------------------------------
     Added pieces (inbox 729): pictures, words and shapes the organiser put on
     a design, in layers of the runtime's own, above it or behind. Wired like
     any other piece; an empty or broken picture is nothing on screen.
     ----------------------------------------------------------------------- */
  var ADDED = {};       /* id to its node */
  var layers = {};
  var following = false;

  function fitsAdded(row) {
    return isMap(row) && /^a\d{1,6}$/.test(row.id) && /^(picture|words|shape)$/.test(row.kind)
      && Array.isArray(row.box) && row.box.length === 4
      && row.box.every(function (n, i) { return number(n, i < 2 ? -8000 : 1, 8000) !== null; });
  }
  function addedPath(id) { return '[data-vent-added="' + id + '"]'; }
  function addedRow(selector) {
    var m = ADDED_PATH.exec(selector || '');
    return m ? LOOKS.added.filter(function (row) { return row.id === m[1]; })[0] : null;
  }

  function layerFor(over) {
    var name = over ? 'added-over' : 'added-behind';
    var layer = layers[name];
    if (!layer) {
      layer = layers[name] = document.createElement('vent-added-layer');
      layer.setAttribute('data-vent-own', name);
      layer.setAttribute('style', 'position:absolute;left:0;top:0;width:0;height:0;pointer-events:none;'
        + 'z-index:' + (over ? '2147482000' : '-1'));
    }
    var home = document.getElementById('vent-sits') || document.body;
    if (!document.documentElement.contains(layer)) home.appendChild(layer);
    return layer;
  }

  function newAdded(row) {
    var node = document.createElement('div');
    node.setAttribute('data-vent-added', row.id);
    node.__ventKind = row.kind;
    if (row.kind === 'words') {
      node.appendChild(document.createElement('vent-words')).setAttribute('style', 'display:block');
    } else if (row.kind === 'picture') {
      var img = node.appendChild(document.createElement('img'));
      img.setAttribute('alt', '');
      img.__ventShowPicture = function () { showAdded(node); };
      img.addEventListener('load', function () { scheduleReport(); });
    }
    return node;
  }

  /* Gone when it has nothing to show, or the piece it goes with is. */
  function showAdded(node) {
    var img = node.__ventKind === 'picture' ? node.firstElementChild : null;
    var gone = node.__ventEmpty || node.__ventGone
      || (img && !img.__ventUrl);
    var next = gone ? 'none' : node.__ventKind === 'words' ? 'flex' : 'block';
    if (node.__ventShown !== next) {
      node.__ventShown = next;
      node.style.setProperty('display', next);
    }
  }

  function fillAdded(node, row) {
    var selector = addedPath(row.id);
    var piece = pieceOf(selector);
    var x = row.box[0];
    var y = row.box[1];
    var w = row.box[2];
    var h = row.box[3];
    var base = { position: 'absolute', left: x + 'px', top: y + 'px', width: w + 'px', height: h + 'px',
      'box-sizing': 'border-box' };
    if (row.shape === 'round') base['border-radius'] = '16px';
    if (row.shape === 'circle') base['border-radius'] = '50%';
    if (row.kind === 'shape') base['background-color'] = 'var(--kit-primary, #ED1C24)';
    if (row.kind === 'picture') base.overflow = 'hidden';
    if (row.kind === 'words') {
      base.color = 'var(--kit-text, #FFFFFF)';
      base['font-family'] = 'var(--kit-font-primary, "Vent Clash"), sans-serif';
      base['font-size'] = Math.max(8, Math.round(h * 0.6)) + 'px';
      base['font-weight'] = '700';
      base['line-height'] = '1.15';
      base['text-align'] = 'center';
      base['flex-direction'] = 'column';
      base['justify-content'] = 'center';
      base['white-space'] = 'pre-wrap';
    }
    /* Written only when it moved, so a look on it is not taken for new. */
    var spec = JSON.stringify(base);
    if (node.__ventSpec !== spec) {
      Object.keys(node.__ventBase || {}).forEach(function (name) {
        if (!(name in base)) node.style.removeProperty(name);
      });
      Object.keys(base).forEach(function (name) { node.style.setProperty(name, base[name]); });
      node.__ventSpec = spec;
      node.__ventBase = base;
    }

    var wired = BINDINGS.filter(function (b) { return b.selector === selector; })[0];
    var value = '';
    if (wired) {
      value = wired.field === 'own.words' ? String(wired.words || '')
        : lastData ? read(wired.field, null, lastData) : '';
    }
    var showing = wired && wired.kind === 'show';
    node.__ventEmpty = Boolean(showing && (!value || value === '0' || value === 'false'));
    if (!wired || showing) {
      value = row.kind === 'words' ? String(row.words || '')
        : row.kind === 'picture' ? pictureUrl(piece.picture === undefined ? row.picture : piece.picture) : '';
    }
    if (row.kind === 'words') {
      var words = node.firstElementChild;
      words.__ventWord = String(row.words || '');
      var said = words.textContent;
      setText(words, value);
      /* New words take the parts again here: nothing watches our own layer. */
      if (words.textContent !== said && node.__ventWant) applyParts(node, node.__ventWant);
      if (!words.textContent) node.__ventEmpty = true;
    } else if (row.kind === 'picture') {
      var img = node.firstElementChild;
      var url = String(value || '');
      showPicture(img, url, '');
      var fit = piece.fit === 'contain' || piece.fit === 'cover' ? piece.fit
        : wired && (wired.fit === 'contain' || wired.fit === 'cover') ? wired.fit : 'contain';
      var looks = 'display:block;width:100%;height:100%;object-fit:' + fit + ';object-position:'
        + (wired && wired.position === 'top' ? 'top' : 'center');
      if (img.__ventLooks !== looks) {
        img.__ventLooks = looks;
        img.setAttribute('style', looks);
      }
    }
    node.__ventGroup = typeof row.group === 'string' ? row.group : '';
    showAdded(node);
  }

  function drawAdded() {
    /* While the file is still arriving there is no page to add to. */
    if (!document.body || document.readyState === 'loading') return;
    var list = LOOKS.added.slice().sort(function (a, b) { return (a.order || 0) - (b.order || 0); });
    var keep = {};
    list.forEach(function (row) {
      var node = ADDED[row.id];
      if (node && node.__ventKind !== row.kind) { node.parentElement.removeChild(node); node = null; }
      if (!node) node = ADDED[row.id] = newAdded(row);
      keep[row.id] = true;
      var layer = layerFor(row.over !== false);
      var at = list.filter(function (r) { return (r.over !== false) === (row.over !== false); }).indexOf(row);
      if (layer.children[at] !== node) layer.insertBefore(node, layer.children[at] || null);
      fillAdded(node, row);
    });
    Object.keys(ADDED).forEach(function (id) {
      if (keep[id]) return;
      if (ADDED[id].parentElement) ADDED[id].parentElement.removeChild(ADDED[id]);
      delete ADDED[id];
    });
    if (!following && list.some(function (row) { return row.group; })) {
      following = true;
      setInterval(followGroups, 100);
    }
  }

  /* A grouped piece is hidden with its piece and enters and leaves with it:
     the same animations, at the same moment, played on it too. */
  function followGroups() {
    var ids = null;
    Object.keys(ADDED).forEach(function (id) {
      var node = ADDED[id];
      if (!node.__ventGroup && !node.__ventTwins) return;
      ids = ids || idCounts();
      var target = node.__ventGroup ? targetsOf(node.__ventGroup, ids)[0] : null;
      var gone = Boolean(node.__ventGroup) && !target;
      var opacity = 1;
      var moving = [];
      for (var walk = target; walk && walk !== document.body && walk !== document.documentElement;
        walk = walk.parentElement) {
        var look = computed(walk) || {};
        if (look.display === 'none' || (walk === target && look.visibility === 'hidden')) gone = true;
        var own = walk.getAnimations ? walk.getAnimations() : [];
        if (own.length) moving = own.concat(moving);
        else if (look.opacity !== undefined && look.opacity !== '') opacity *= Number(look.opacity);
      }
      var twins = (node.__ventTwins || []).filter(function (t) {
        if (moving.indexOf(t.of) !== -1) return true;
        t.twin.cancel();
        return false;
      });
      moving.forEach(function (a) {
        if (!node.animate || twins.some(function (t) { return t.of === a; })) return;
        try {
          var twin = node.animate(a.effect.getKeyframes(), a.effect.getTiming());
          twin.currentTime = a.currentTime;
          if (a.playState === 'paused') twin.pause();
          twins.push({ of: a, twin: twin });
        } catch (e) { /* an animation we cannot copy */ }
      });
      node.__ventTwins = twins.length ? twins : null;
      var next = opacity < 1 ? String(opacity) : '';
      if (node.style.getPropertyValue('opacity') !== next) node.style.setProperty('opacity', next);
      node.__ventGone = gone;
      showAdded(node);
    });
  }

  /* The added pieces as the screens list them: pictures and words with the
     page's elements, shapes with the shapes. */
  function addedEntries(list, wantShapes) {
    LOOKS.added.forEach(function (row) {
      var node = ADDED[row.id];
      if (!node || (row.kind === 'shape') !== wantShapes) return;
      var kind = row.kind === 'picture' ? 'src' : row.kind === 'words' ? 'text' : 'shape';
      var out = entryOf(node, addedPath(row.id), { kind: kind,
        sample: row.kind === 'words' ? node.textContent.slice(0, 60) : '' });
      out.added = true;
      out.name = String(row.name || '').slice(0, 60);
      /* So the editor can say why it is not seen. */
      if (row.group && !targetsOf(row.group, idCounts())[0]) out.lost_group = true;
      var img = row.kind === 'picture' ? node.firstElementChild : null;
      if (img) {
        var scale = pieceOf(addedPath(row.id)).scale || 1;
        stretchInto(out, img, row.box[2] * scale, row.box[3] * scale,
          /object-fit:cover/.test(img.getAttribute('style')) ? 'cover' : 'contain');
      }
      list.push({ el: node, out: out });
    });
    return list;
  }

  /* Every shape of an inline SVG is a piece of its own (the looks editor). */
  var shapes = [];
  var SHAPE = /^(svg|g|a|path|rect|circle|ellipse|line|polyline|polygon|text|tspan|use|image)$/;
  function shapeList() {
    var out = [];
    var ids = idCounts();
    function visit(node) {
      if (out.length >= 200 || !SHAPE.test(node.localName) || isOwn(node)) return;
      var selector = pathOf(node, null, ids);
      if (selector.length <= 300) out.push({ el: node, out: entryOf(node, selector, { kind: 'shape', sample: '' }) });
      childrenOf(node).forEach(visit);
    }
    Array.prototype.forEach.call(document.body ? document.body.querySelectorAll('svg') : [], function (svg) {
      if (!svg.ownerSVGElement) visit(svg);
    });
    return addedEntries(out, true);
  }
  function shapeLook(item, rules) {
    var out = {};
    Object.keys(item.out).forEach(function (k) { out[k] = item.out[k]; });
    var now = computed(item.el) || {};
    var own = cascade(item.el, rules, false, false);
    out.look = lookOf(item.el, rules);
    if (item.el.ownerSVGElement) {
      out.look.fill = kitName(own.fill) || hexOf(now.fill || own.fill || item.el.getAttribute('fill'));
      out.look.stroke = kitName(own.stroke) || hexOf(now.stroke || own.stroke || item.el.getAttribute('stroke'));
    }
    return out;
  }

  /* The colours and fonts of the chosen piece alone. */
  function paletteFor(selector) {
    var el = targetsOf(selector, idCounts())[0];
    return el ? paletteOf(sheetRules(), el) : { colours: [], fonts: [] };
  }

  /* ---------------------------------------------- an added piece, resized */

  function corners(box) {
    return [[box.left, box.top], [box.left + box.width, box.top],
      [box.left, box.top + box.height], [box.left + box.width, box.top + box.height]];
  }
  function placeHandles() {
    var row = editing ? addedRow(outlined) : null;
    var node = row ? ADDED[row.id] : null;
    var at = node ? corners(node.getBoundingClientRect()) : [];
    [0, 1, 2, 3].forEach(function (i) {
      var name = 'handle-' + i;
      var box = boxes[name];
      if (!at.length) {
        if (box && box.style.display !== 'none') box.style.display = 'none';
        return;
      }
      if (!box) {
        box = boxes[name] = document.createElement('div');
        box.setAttribute('data-vent-own', name);
        box.style.cssText = 'position:fixed;z-index:2147483647;width:16px;height:16px;border-radius:4px;'
          + 'background:rgb(255,255,255);cursor:' + (i === 0 || i === 3 ? 'nwse-resize' : 'nesw-resize') + ';';
        document.documentElement.appendChild(box);
      }
      box.style.display = 'block';
      box.style.left = (at[i][0] - 8) + 'px';
      box.style.top = (at[i][1] - 8) + 'px';
    });
  }
  function startSize(x, y) {
    var row = addedRow(outlined);
    var node = row ? ADDED[row.id] : null;
    if (!node) return false;
    var corner = -1;
    corners(node.getBoundingClientRect()).forEach(function (c, i) {
      if (Math.abs(x - c[0]) <= 12 && Math.abs(y - c[1]) <= 12) corner = i;
    });
    if (corner < 0) return false;
    drag = { selector: outlined, corner: corner, x: x, y: y, from: row.box.slice(),
      scale: scaleAround(node) * (pieceOf(outlined).scale || 1), moving: false };
    return true;
  }
  /* The corner moves, the one across from it stays. */
  function sizeTo(dx, dy) {
    var row = addedRow(drag.selector);
    if (!row) return;
    var left = drag.corner % 2 === 0;
    var top = drag.corner < 2;
    var w = Math.max(8, Math.min(8000, Math.round(drag.from[2] + (left ? -dx : dx))));
    var h = Math.max(8, Math.min(8000, Math.round(drag.from[3] + (top ? -dy : dy))));
    row.box = [left ? drag.from[0] + drag.from[2] - w : drag.from[0],
      top ? drag.from[1] + drag.from[3] - h : drag.from[1], w, h];
    previewing = true;
    wear();
    placeBoxes();
    tell({ type: 'vent-sized', selector: drag.selector, box: row.box });
  }

  /* -------------------------------------------------------- the whole pass */

  var wornBy = [];    /* elements holding a piece's look, remembered */

  function paintOne(el, swap) {
    if (isPart(el)) return;
    var mine = inAdded(el);
    if (!mine) for (var up = el; up; up = up.parentElement) if (isOwn(up)) return;
    /* The page's swap is keyed by the file's colours: not for an added piece. */
    paintElement(el, el.__ventWant, mine ? null : swap);
    applyParts(el, el.__ventWant);
  }

  /* `rules` false leaves the style sheets alone: they read as they did. */
  function paintLooks(rules) {
    drawAdded();
    if (rules) pieceRules = null;
    if (!painted.length && !wrapped.length && !dressed.length && !hasLooks()) return;
    var ids = idCounts();
    var swap = compileSwap();
    var wanted = [];
    wornBy.forEach(function (el) { el.__ventWant = null; });
    Object.keys(LOOKS.pieces).slice(0, 200).forEach(function (selector) {
      var piece = LOOKS.pieces[selector];
      if (!isMap(piece)) return;
      function wantOn(el) {
        if (!el.__ventWant) { el.__ventWant = { piece: {}, src: '', swaps: [] }; wanted.push(el); }
        return el.__ventWant;
      }
      var own = isMap(piece.swap) ? compileSwap(piece.swap) : null;
      targetsOf(selector, ids).forEach(function (el) {
        wantOn(el);
        if (own) {
          /* It and what is inside it. */
          [el].concat(Array.prototype.slice.call(el.querySelectorAll('*'))).forEach(function (one) {
            if (!isPart(one) && !isOwn(one)) wantOn(one).swaps.push({ swap: own, top: el });
          });
        }
        Object.keys(piece).forEach(function (k) { el.__ventWant.piece[k] = piece[k]; });
        if (piece.picture !== undefined && (el.localName === 'img' || el.localName === 'video')) {
          el.__ventWant.src = pictureUrl(piece.picture);
        }
      });
    });

    if (swap && rules) eachRule(function (r) { paint(styleBox(r.style), null, namesIn(r.style), {}, swap); });

    var elements = wanted.slice();
    function add(el) { if (el && elements.indexOf(el) === -1) elements.push(el); }
    painted.forEach(function (entry) { if (entry.node) add(entry.node); else if (!swap) paint(entry.box, null, [], {}, null); });
    if (swap) {
      ['[style]', '[fill]', '[stroke]', '[stop-color]'].forEach(function (what) {
        Array.prototype.forEach.call(document.querySelectorAll(what), function (el) { if (!el.closest('mask')) add(el); });
      });
    }
    wrapped.slice().forEach(add);
    dressed = dressed.filter(function (el) { return document.documentElement.contains(el); });
    dressed.forEach(add);
    elements.forEach(function (el) { paintOne(el, swap); });
    wornBy = wanted;
    prune();
    prunePaints();
    followGroups();
  }

  /* Only elements whose own style or picture was written: which element is
     which piece has not moved, and no sheet is read. */
  function repaint(elements) {
    var swap = compileSwap();
    elements.forEach(function (el) { paintOne(el, swap); });
  }

  function prune() {
    painted = painted.filter(function (entry) {
      var keep = entry.box.holder.__ventPaint
        && (!entry.node || document.documentElement.contains(entry.node));
      if (!keep) entry.box.holder.__ventListed = false;
      return keep;
    });
    wrapped = wrapped.filter(function (el) {
      return el.__ventParts && document.documentElement.contains(el);
    });
  }

  /* The designer's own values back under `root`, before it is copied as a
     row or remembered as the original. */
  function unpaint(root) {
    if (!painted.length && !wrapped.length && !dressed.length) return;
    dressed.slice().forEach(function (el) { if (root.contains(el)) dressPicture(el, ''); });
    wrapped.slice().forEach(function (el) { if (root.contains(el)) unwrap(el); }); /* parts first */
    [root].concat(Array.prototype.slice.call(root.querySelectorAll('*'))).forEach(function (el) {
      if (el.style && el.style.__ventPaint) paint(styleBox(el.style), el, [], {}, null);
      if (el.__ventPaint) paint(attrBox(el), el, [], {}, null);
    });
    prune();
  }

  /* Paint, and keep what we wrote from setting our own observer off. With
     nothing named, the whole pass. */
  function wear(work) {
    if (!work || work.all) paintLooks(!work || work.rules);
    else repaint(work.elements);
    if (observer) observer.takeRecords();
  }

  /* What of the page's own changes asks for paint again. Words alone change no
     look; a node put in or renamed may be a new piece; only a style sheet
     written asks for the rules again. */
  function isSheet(node) {
    return Boolean(node) && node.nodeType === 1 && (node.localName === 'style' || node.localName === 'link'
      || Boolean(node.querySelector && (node.querySelector('style') || node.querySelector('link'))));
  }
  var due = null;
  /* The piece with parts that a change of words belongs to. A script may hold
     the very text node we set aside, which names its element itself. */
  function partsHolder(node) {
    for (var walk = node.__ventHome || node; walk; walk = walk.parentNode) {
      var want = walk.__ventWant;
      if (walk.__ventParts || (want && (want.piece.parts || isMap(want.piece.colour)))) return walk;
    }
    return null;
  }
  function noteWork(records) {
    records.forEach(function (r) {
      var added = Array.prototype.slice.call(r.addedNodes || []);
      var rules = isSheet(r.target) && r.type === 'childList' || added.some(isSheet)
        || r.type === 'characterData' && isSheet(r.target.parentNode);
      var all = rules || r.attributeName === 'class' || r.attributeName === 'id'
        || added.some(function (n) { return n.nodeType === 1; });
      var one = r.type === 'attributes' && !all;
      var holder = !all && r.type !== 'attributes' ? partsHolder(r.target) : null;
      if (!all && !one && !holder) return;
      due = due || { all: false, rules: false, elements: [] };
      due.all = due.all || all;
      due.rules = due.rules || rules;
      var again = holder || (one ? r.target : null);
      if (again && due.elements.indexOf(again) === -1) due.elements.push(again);
    });
  }
  function wearDue() {
    var work = due;
    due = null;
    if (!work) return;
    wear(work);
  }

  var looksBurst = 0;
  var looksFrom = 0;
  var looksLater = null;
  function keepLooks(records) {
    if (!painted.length && !hasLooks()) return;
    noteWork(records);
    if (!due || looksLater) return;
    var now = Date.now();
    if (now - looksFrom > 1000) { looksFrom = now; looksBurst = 0; }
    looksBurst += 1;
    if (looksBurst > 120) {
      looksLater = setTimeout(function () { looksLater = null; wearDue(); }, 250);
      return;
    }
    wearDue();
  }

  /* New looks or kit, from the page's tag, the state or the looks screen. */
  function redress() {
    applyVars();
    writeFonts();
    watchPage();
    wear();
    scheduleReport();
  }

  function stateLooks(data) {
    if (previewing || (data.looks === undefined && data.kit === undefined)) return;
    if (data.looks !== undefined) useLooks(data.looks);
    if (data.kit !== undefined) useKit(data.kit);
    if (data.fonts !== undefined) useFonts(data.fonts);
    if (typeof data.looks_stamp === 'string') looksStamp = data.looks_stamp;
    redress();
  }

  /* The looks screen's unsaved work. Shapes and sizes are checked, as the
     server will check them, and anything off is ignored whole. */
  function previewLooks(msg) {
    var looks = msg.looks;
    var fits = isMap(looks) && JSON.stringify(looks).length <= 32768
      && (looks.pieces === undefined || (isMap(looks.pieces) && Object.keys(looks.pieces).length <= 200))
      && (looks.kit === undefined || isMap(looks.kit))
      && (looks.swap === undefined || isMap(looks.swap))
      && (looks.added === undefined || (Array.isArray(looks.added) && looks.added.length <= 40));
    if (fits && looks.swap) {
      var swaps = 0;
      ['colours', 'fonts'].forEach(function (k) {
        if (looks.swap[k] !== undefined && !isMap(looks.swap[k])) fits = false;
        else swaps += Object.keys(looks.swap[k] || {}).length;
      });
      if (swaps > 40) fits = false;
    }
    if (msg.kit !== undefined && !(isMap(msg.kit) && JSON.stringify(msg.kit).length <= 8192)) fits = false;
    if (msg.fonts !== undefined && !(Array.isArray(msg.fonts) && msg.fonts.length <= 40)) fits = false;
    if (!fits) return;
    previewing = true;
    useLooks(looks);
    if (msg.kit !== undefined) useKit(msg.kit);
    if (msg.fonts !== undefined) useFonts(msg.fonts);
    editing = msg.edit === true;
    if (!editing) endDrag();
    if (editing && lastData) listed = describe();
    redress();
  }

  /* ------------------------------------------------------------ the report */

  function kitName(value) {
    var m = /var\(\s*--kit-([a-z0-9-]+)/.exec(value || '');
    return m ? 'kit:' + m[1].replace(/-/g, '_') : '';
  }

  function specificity(selector) {
    var ids = (selector.match(/#[\w-]+/g) || []).length;
    var classes = (selector.match(/\.[\w-]+|\[[^\]]*\]|:(?!:)[\w-]+/g) || []).length;
    var types = (selector.match(/(^|[\s>+~])[a-z][\w-]*|::[\w-]+/gi) || []).length;
    return ids * 10000 + classes * 100 + types;
  }

  /* The page's rules, read once per report. */
  function sheetRules() {
    var out = [];
    eachRule(function (r) {
      if (!r.selectorText) return;
      splitTop(r.selectorText, ',').forEach(function (selector) {
        var bare = selector.replace(/::?(before|after)\s*$/i, '');
        out.push({ selector: bare || '*', pseudo: bare !== selector, weight: specificity(selector),
          order: out.length, now: declared(r.style, false), drawn: declared(r.style, true) });
      });
    });
    return out.sort(function (a, b) { return a.weight - b.weight || a.order - b.order; });
  }

  /* A style's declarations; `original` reads the designer's, under ours. */
  function declared(style, original) {
    var memory = style.__ventPaint || {};
    return declarations(style.cssText || '').map(function (d) {
      var m = original && memory[d.name];
      return m ? { name: d.name, value: m.base.v, priority: m.base.p } : d;
    }).filter(function (d) {
      return d.value !== '' && !(original && memory[d.name] && memory[d.name].base.v === '');
    });
  }

  /* What an element is given, by property: the rules it matches, then its own
     style attribute. `font` and `background` stand in for their longhands. */
  function cascade(el, rules, original, pseudo) {
    var out = {};
    var important = {};
    function put(d) {
      var name = d.name;
      var value = d.value;
      if (name === 'font') {
        var parts = FONT_SHORTHAND.exec(value);
        if (!parts) return;
        name = 'font-family';
        value = parts[2];
      }
      if (name === 'background') name = 'background-color';
      if (important[name] && !d.priority) return;
      important[name] = Boolean(d.priority);
      out[name] = value;
    }
    rules.forEach(function (r) {
      if (r.pseudo !== pseudo) return;
      var hit = false;
      try { hit = el.matches(r.selector); } catch (e) { /* a selector we cannot read */ }
      if (hit) (original ? r.drawn : r.now).forEach(put);
    });
    if (!pseudo && el.style) declared(el.style, original).forEach(put);
    return out;
  }

  function inherited(el, name, rules, original) {
    for (var walk = el; walk && walk.nodeType === 1; walk = walk.parentElement) {
      var value = cascade(walk, rules, original, false)[name];
      if (value && value !== 'inherit') return value;
    }
    return '';
  }

  function hexOf(value) {
    var colour = parseColour(String(value || '').trim());
    return colour && colour.a !== 0 ? colour.hex : '';
  }

  function lookOf(node, rules) {
    var now = computed(node) || {};
    var box = node.getBoundingClientRect();
    var own = cascade(node, rules, false, false);
    var family = splitTop(String(now.fontFamily || ''), ',')[0] || '';
    var align = now.textAlign === 'start' ? 'left' : now.textAlign === 'end' ? 'right' : now.textAlign || '';
    return {
      colour: kitName(inherited(node, 'color', rules, false)) || hexOf(now.color),
      fill: kitName(own['background-color']) || hexOf(now.backgroundColor),
      font: kitName(inherited(node, 'font-family', rules, false))
        || family.replace(/^(["'])([\s\S]*)\1$/, '$2'),
      size: Math.round(parseFloat(now.fontSize)) || 0,
      weight: Number(now.fontWeight) || 400,
      align: align,
      box: [Math.round(box.left), Math.round(box.top), Math.round(box.width), Math.round(box.height)]
    };
  }

  var PAINTS = /^(color|fill|stroke|stop-color|background-color|background-image|border(-\w+)?(-color)?|outline(-color)?|box-shadow|text-shadow)$/;

  function unseen(node) {
    for (var walk = node; walk && walk !== document.body; walk = walk.parentElement) {
      if (isOwn(walk)) return true;
      var look = computed(walk);
      if (look && (look.display === 'none' || look.visibility === 'hidden' || look.opacity === '0')) return true;
    }
    return false;
  }

  /* `var(--x[, fallback])` read as the designer declared --x, so a colour or a
     font held in a variable is counted. The kit's own stay named. */
  function resolveVars(value, lookup, depth) {
    var at = value.indexOf('var(');
    if (at < 0) return value;
    var end = at + 3;
    for (var open = 0; end < value.length; end += 1) {
      if (value.charAt(end) === '(') open += 1;
      else if (value.charAt(end) === ')') { open -= 1; if (!open) break; }
    }
    var inner = value.slice(at + 4, end);
    var comma = inner.indexOf(',');
    var name = (comma < 0 ? inner : inner.slice(0, comma)).trim();
    var found = value.slice(at, end + 1);
    if (name.indexOf('--kit-') !== 0) {
      var held = lookup(name) || (comma < 0 ? '' : inner.slice(comma + 1).trim());
      found = depth < 8 ? resolveVars(held, lookup, depth + 1) : '';
    }
    return value.slice(0, at) + found + resolveVars(value.slice(end + 1), lookup, depth);
  }

  /* The colours and fonts of the file, most used first. Named as the FILE
     writes them, under any swap, because a swap is keyed by those. */
  function paletteOf(rules, from) {
    var colours = {};
    var fonts = {};
    function count(into, key) { if (key) into[key] = (into[key] || 0) + 1; }
    var declaredOn = new Map(); /* element to what it is given, for var() */
    function variable(node, name) {
      for (var walk = node; walk && walk.nodeType === 1; walk = walk.parentElement) {
        var given = declaredOn.get(walk);
        if (!given) declaredOn.set(walk, given = cascade(walk, rules, true, false));
        if (given[name]) return given[name];
      }
      return '';
    }
    function colourIn(value) {
      var named = kitName(value);
      if (named) { count(colours, named); return; }
      (value.match(TOKEN) || []).forEach(function (token) { count(colours, hexOf(token)); });
    }
    var root = from || document.body;
    var all = root ? [root].concat(Array.prototype.slice.call(root.querySelectorAll('*'))) : [];
    var passes = rules.some(function (r) { return r.pseudo; }) ? [false, true] : [false];
    all.slice(0, 3000).forEach(function (node) {
      if (/^(script|style|template|noscript)$/.test(node.localName) || isPart(node) || unseen(node)) return;
      var words = ownText(node) !== '';
      passes.forEach(function (pseudo) {
        var given = cascade(node, rules, true, pseudo);
        if (!pseudo) {
          PAINTED_ATTRS.slice(0, 3).forEach(function (name) {
            var memory = node.__ventPaint && node.__ventPaint[name];
            var value = memory ? memory.base.v : node.getAttribute(name);
            if (value && !given[name]) given[name] = value;
          });
          if (words && !given.color) given.color = inherited(node, 'color', rules, true);
          if (words && !given['font-family']) given['font-family'] = inherited(node, 'font-family', rules, true);
        }
        function lookup(name) { return given[name] || variable(node, name); }
        Object.keys(given).forEach(function (name) {
          if (name !== 'color' && !PAINTS.test(name)) return;
          if (name === 'color' && !words && !pseudo) return;
          colourIn(resolveVars(given[name], lookup, 0));
        });
        var list = resolveVars(given['font-family'] || '', lookup, 0);
        if (list && (words || pseudo)) count(fonts, kitName(list) || bareName(splitTop(list, ',')[0] || ''));
      });
    });
    function most(map, key, limit) {
      return Object.keys(map).sort(function (a, b) { return map[b] - map[a] || (a < b ? -1 : 1); })
        .slice(0, limit).map(function (name) {
          var row = { count: map[name] };
          row[key] = name;
          return row;
        });
    }
    return { colours: most(colours, 'value', 24), fonts: most(fonts, 'name', 12) };
  }

  /* How each listed element looks, and each part of a list's row, which also
     carries the path that names it as a piece. */
  function withLooks(rules) {
    var ids = idCounts();
    return listed.map(function (e) {
      var out = {};
      Object.keys(e.out).forEach(function (k) { out[k] = e.out[k]; });
      out.look = lookOf(e.el, rules);
      if (out.row_fields) {
        var rows = rowsIn(e.el) || [];
        out.row_fields = out.row_fields.map(function (f) {
          var node = rows[0] && partOf(rows[0], f.selector);
          if (!node) return f;
          var part = {};
          Object.keys(f).forEach(function (k) { part[k] = f[k]; });
          part.piece = pathOf(node, null, ids);
          part.look = lookOf(node, rules);
          measureStretch(part, node, node.getBoundingClientRect());
          return part;
        });
      }
      return out;
    });
  }

  /* ------------------------------------------------------------------ drag */

  var drag = null;
  var dragged = false;

  /* In the looks editor a part of a row can be chosen too. */
  function rowParts() {
    var out = [];
    listed.forEach(function (entry) {
      if (!entry.out.row_fields) return;
      var rows = rowsIn(entry.el) || [];
      rows.forEach(function (row) {
        entry.out.row_fields.forEach(function (f) {
          var node = partOf(row, f.selector);
          var first = partOf(rows[0], f.selector);
          if (node && first) out.push({ el: node, first: first });
        });
      });
    });
    return out;
  }

  function pieceOf(selector) {
    var piece = LOOKS.pieces[selector];
    return isMap(piece) ? piece : {};
  }
  /* Kept in the page until the screen sends its own copy back. */
  function moveTo(selector, dx, dy) {
    var piece = {};
    var old = pieceOf(selector);
    Object.keys(old).forEach(function (k) { piece[k] = old[k]; });
    piece.dx = Math.max(-MOVED_MAX, Math.min(MOVED_MAX, Math.round(dx)));
    piece.dy = Math.max(-MOVED_MAX, Math.min(MOVED_MAX, Math.round(dy)));
    LOOKS.pieces[selector] = piece;
    previewing = true;
    wear();
    placeBoxes();
    tell({ type: 'vent-moved', selector: selector, dx: piece.dx, dy: piece.dy });
  }

  /* Design pixels per pointer pixel: a design may draw itself scaled. */
  function scaleAround(el) {
    var up = el.parentElement;
    while (up && isOwn(up)) up = up.parentElement; /* an added piece's layer */
    var width = up && up.offsetWidth;
    var drawn = width ? up.getBoundingClientRect().width / width : 0;
    return drawn > 0 ? drawn : 1;
  }

  function startDrag(event) {
    var x = event.clientX;
    var y = event.clientY;
    if (!editing || !outlined || typeof x !== 'number') return;
    if (startSize(x, y)) return;
    var hit = targetsOf(outlined, idCounts()).filter(function (el) {
      var r = el.getBoundingClientRect();
      return x >= r.left && y >= r.top && x <= r.left + r.width && y <= r.top + r.height;
    })[0];
    if (!hit) return;
    var piece = pieceOf(outlined);
    var box = hit.getBoundingClientRect();
    drag = { selector: outlined, x: x, y: y, dx: Number(piece.dx) || 0, dy: Number(piece.dy) || 0,
      box: { left: box.left, top: box.top, width: box.width, height: box.height },
      scale: scaleAround(hit), moving: false };
  }

  /* The nearest of the centre line and the safe margins (5 percent) that an
     edge or the middle of the box comes within reach of. */
  function snapped(start, size, frame, by) {
    var lines = [[frame / 2, size / 2], [frame * 0.05, 0], [frame * 0.95, size]];
    var best = null;
    lines.forEach(function (line) {
      var off = line[0] - (start + line[1] + by);
      if (Math.abs(off) <= 8 && (!best || Math.abs(off) < Math.abs(best.off))) best = { off: off, at: line[0] };
    });
    return best ? { by: by + best.off, at: best.at } : { by: by, at: null };
  }

  function guide(name, at) {
    var line = boxes[name];
    if (at === null) {
      if (line && line.style.display !== 'none') line.style.display = 'none';
      return;
    }
    if (!line) {
      line = boxes[name] = document.createElement('div');
      line.setAttribute('data-vent-own', name);
      line.style.cssText = 'position:fixed;pointer-events:none;z-index:2147483647;'
        + 'background:rgba(255,255,255,0.7);';
      document.documentElement.appendChild(line);
    }
    var upright = name === 'guide-x';
    line.style.display = 'block';
    line.style.left = upright ? at + 'px' : '0px';
    line.style.top = upright ? '0px' : at + 'px';
    line.style.width = upright ? '2px' : '100%';
    line.style.height = upright ? '100%' : '2px';
  }

  function onDrag(event) {
    if (!drag || typeof event.clientX !== 'number') return;
    if (event.buttons === 0) { endDrag(); return; } /* let go outside the page */
    var byX = event.clientX - drag.x;
    var byY = event.clientY - drag.y;
    if (!drag.moving && Math.abs(byX) < 3 && Math.abs(byY) < 3) return;
    drag.moving = true;
    if (drag.corner !== undefined) { sizeTo(byX / drag.scale, byY / drag.scale); return; }
    var x = snapped(drag.box.left, drag.box.width, window.innerWidth, byX);
    var y = snapped(drag.box.top, drag.box.height, window.innerHeight, byY);
    guide('guide-x', x.at);
    guide('guide-y', y.at);
    moveTo(drag.selector, drag.dx + x.by / drag.scale, drag.dy + y.by / drag.scale);
  }

  function endDrag() {
    if (drag && drag.moving) dragged = true;
    drag = null;
    guide('guide-x', null);
    guide('guide-y', null);
  }

  var ARROWS = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
  function onKey(event) {
    var by = ARROWS[event.key];
    if (!editing || !outlined || !by) return;
    event.preventDefault();
    event.stopPropagation();
    var step = event.shiftKey ? 10 : 1;
    var piece = pieceOf(outlined);
    moveTo(outlined, (Number(piece.dx) || 0) + by[0] * step, (Number(piece.dy) || 0) + by[1] * step);
  }

  /* On the page as early as it can be: variables now, the rest once there is a
     document to dress. */
  function initLooks() {
    useLooks(readJson('data-looks', {}));
    useKit(readJson('data-kit', {}));
    useFonts(readJson('data-fonts', []));
    /* Served with looks or kit: a stamp nothing matches, so the first answer
       sends them, emptied ones included. */
    if (tag && (tag.getAttribute('data-looks') || tag.getAttribute('data-kit'))) looksStamp = '-';
    if (!Object.keys(LOOKS.pieces).length && !Object.keys(LOOKS.swap).length && !LOOKS.added.length
        && !Object.keys(LOOKS.kit).length && !Object.keys(KIT).length) return;
    applyVars();
    if (Object.keys(ASSET_FONTS).length) writeFonts();
    whenReady(function () { watchPage(); wear(); });
  }

  /* -----------------------------------------------------------------------
     The wiring screen's side (framed only): what the page holds, a press that
     chooses, a box round the chosen one, and what each field reads now.
     ----------------------------------------------------------------------- */
  var picking = false;
  var outlined = null;
  var hovered = null;
  var fieldKeys = null;
  var listed = [];
  var reportTimer = null;
  var reportedAt = 0;
  var reported = '';
  var boxes = {};

  function tell(message) {
    if (!framed) return;
    try { window.parent.postMessage(message, '*'); } catch (e) { /* no parent to tell */ }
  }

  function scheduleReport() {
    if (!framed || !lastData || reportTimer) return;
    reportTimer = setTimeout(report, Math.max(0, 300 - (Date.now() - reportedAt)));
  }

  function report() {
    reportTimer = null;
    reportedAt = Date.now();
    listed = describe();
    var rules = sheetRules();
    /* Taken off air hides the whole page, which is not the design hiding a
       node: lifted for the reading, put back before anything is drawn. */
    var root = document.documentElement.style;
    var off = root.visibility;
    if (off === 'hidden') root.visibility = '';
    var message = { type: 'vent-elements', elements: withLooks(rules), palette: paletteOf(rules) };
    if (editing) {
      shapes = shapeList();
      message.shapes = shapes.map(function (s) { return shapeLook(s, rules); });
    }
    if (off === 'hidden') {
      root.visibility = off;
      if (observer) observer.takeRecords();
    }
    var text = JSON.stringify(message);
    if (text !== reported) {
      reported = text;
      tell(message);
    }
    placeBoxes();
  }

  /* Drawn over the page, never part of it: no press lands on a box. */
  function placeBox(name, el, fill) {
    var box = boxes[name];
    if (!el) {
      if (box && box.style.display !== 'none') box.style.display = 'none';
      return;
    }
    if (!box) {
      box = boxes[name] = document.createElement('div');
      box.setAttribute('data-vent-own', name);
      box.style.cssText = 'position:fixed;pointer-events:none;z-index:2147483647;border-radius:4px;'
        + 'background:' + fill + ';';
      document.documentElement.appendChild(box);
    }
    var at = el.getBoundingClientRect();
    box.style.display = 'block';
    box.style.left = at.left + 'px';
    box.style.top = at.top + 'px';
    box.style.width = at.width + 'px';
    box.style.height = at.height + 'px';
  }

  function placeBoxes() {
    if (!framed) return;
    placeBox('hover', (picking || editing) && !drag ? hovered : null, 'rgba(255,255,255,0.22)');
    placeBox('chosen', outlined ? find(outlined) : null, 'rgba(76,175,80,0.45)');
    placeHandles();
  }

  function listedAt(target) {
    for (var node = target; node; node = node.parentElement) {
      for (var i = 0; i < listed.length; i += 1) {
        if (listed[i].el === node) return listed[i];
      }
    }
    return null;
  }

  /* What was pressed, by where it was pressed. Overlay designs switch pointer
     events off and lay see-through layers over their text (all 41 Cup pages do),
     so the browser's own target is often the bare page. The smallest listed
     piece under the pointer is the one a person means; the target is only the
     answer when there is no position to go by. */
  function pressedAt(event) {
    var x = event.clientX;
    var y = event.clientY;
    if (typeof x !== 'number' || typeof y !== 'number') return listedAt(event.target);
    var best = null;
    var least = Infinity;
    (editing ? listed.concat(rowParts(), shapes) : listed).forEach(function (item) {
      var r = item.el.getBoundingClientRect();
      if (!r.width || !r.height) return;
      if (x < r.left || y < r.top || x > r.left + r.width || y > r.top + r.height) return;
      if (r.width * r.height < least) { best = item; least = r.width * r.height; }
    });
    return best || listedAt(event.target);
  }

  function onPress(event) {
    if (!picking && !editing) return;
    if (event.type === 'pointerdown') {
      dragged = false;
      /* The arrow keys come to the page that was pressed. */
      if (editing && typeof window.focus === 'function') window.focus();
      startDrag(event);
    } else if (event.type === 'pointerup') {
      endDrag();
    }
    /* A touch is only kept from the page: cancelling it would cancel the click. */
    if (event.type.indexOf('touch') !== 0) event.preventDefault();
    event.stopPropagation(); /* pick */
    if (event.stopImmediatePropagation) event.stopImmediatePropagation();
    if (event.type !== 'click') return;
    if (dragged) { dragged = false; return; }
    listed = describe();
    shapes = editing ? shapeList() : [];
    var hit = pressedAt(event);
    if (!hit) return;
    outlined = hit.out ? hit.out.selector : pathOf(hit.first, null, idCounts());
    placeBoxes();
    var picked = { type: 'vent-picked', selector: outlined };
    if (editing) picked.palette = paletteFor(outlined);
    tell(picked);
  }

  function onHover(event) {
    if (!picking && !editing) return;
    var hit = pressedAt(event);
    var now = hit ? hit.el : null;
    if (now === hovered) return;
    hovered = now;
    placeBoxes();
  }

  function sendValues() {
    if (!fieldKeys || !lastData) return;
    var values = {};
    fieldKeys.forEach(function (key) {
      var name = String(key);
      /* `standings.0.name`: a part of the first row, for a wired list. */
      var part = /^([a-z_]+)\.(\d+)\.(.+)$/.exec(name);
      var value;
      if (part) {
        var row = rowsFor(part[1], null, lastData)[Number(part[2])];
        value = row ? read(part[3], row_of(row), lastData) : '';
      } else {
        value = name === 'standings' || name === 'players'
          ? rowsFor(name, null, lastData) : read(name, null, lastData);
      }
      values[name] = Array.isArray(value) ? String(value.length)
        : value && typeof value === 'object' ? '' : String(value);
    });
    tell({ type: 'vent-values', values: values });
  }

  /* A new, unsaved wiring from the screen: put back what it no longer wires, or
     wires as another kind of thing, then draw it. Anything else is drawn over,
     so the nodes the design's own script holds stay the same ones. */
  function rewire(bindings) {
    function look(b) { return [b.kind, b.fit || '', b.position || ''].join('|'); }
    var next = {};
    bindings.forEach(function (b) { next[b.selector] = look(b); });
    BINDINGS.forEach(function (b) {
      if (next[b.selector] !== look(b)) restoreOriginal(b.selector);
    });
    BINDINGS = bindings;
    lastSignature = null;
    if (lastData) reapply();
    scheduleReport();
  }

  /* Registered before any script of the design, so a press chosen here never
     reaches its handlers. Only a framed page listens at all. */
  if (framed && window.addEventListener) {
    ['pointerdown', 'pointerup', 'mousedown', 'mouseup', 'click', 'dblclick', 'contextmenu',
      'touchstart', 'touchend'].forEach(function (type) { window.addEventListener(type, onPress, true); });
    /* Moves, not enters: a design with pointer events off never enters anything. */
    window.addEventListener('mousemove', onHover, true);
    /* A cancelled pointerdown sends no mouse moves, so a drag reads pointers. */
    window.addEventListener('pointermove', onDrag, true);
    window.addEventListener('pointercancel', endDrag, true);
    window.addEventListener('keydown', onKey, true);
    /* A finger dragging a piece must not scroll the page under it. */
    window.addEventListener('touchmove', function (event) { if (drag) event.preventDefault(); },
      { capture: true, passive: false });
    window.addEventListener('message', function (event) {
      /* Only the page that framed us may rewire us or ask. */
      if (event.source !== window.parent) return;
      var msg = event.data;
      if (!msg) return;
      if (msg.type === 'vent-bindings' && Array.isArray(msg.bindings)) {
        rewire(msg.bindings);
      } else if (msg.type === 'vent-pick') {
        picking = Boolean(msg.on);
        hovered = null;
        if (picking && lastData) listed = describe();
        placeBoxes();
        /* A screen that missed the first list gets it now. */
        reported = '';
        scheduleReport();
      } else if (msg.type === 'vent-outline') {
        outlined = msg.selector ? String(msg.selector) : null;
        placeBoxes();
        if (editing && outlined) {
          tell({ type: 'vent-palette', selector: outlined, palette: paletteFor(outlined) });
        }
      } else if (msg.type === 'vent-fields' && Array.isArray(msg.keys)) {
        fieldKeys = msg.keys.slice(0, 500);
        sendValues();
      } else if (msg.type === 'vent-looks') {
        previewLooks(msg);
      } else if (msg.type === 'vent-sample' && msg.data && typeof msg.data === 'object') {
        sample = msg.data;
        if (lastData) apply(lastData);
      }
    });
    tell({ type: 'vent-bindings-ready' });
  }
  initLooks();
  watchPage();
  /* The design's own animation, played again from the start: every CSS
     animation and transition on the page is cancelled and played. */
  function replay() {
    if (document.getAnimations) {
      document.getAnimations().forEach(function (a) {
        try { a.cancel(); a.play(); } catch (e) { /* a finished one may refuse */ }
      });
      return;
    }
    var html = document.body.innerHTML;
    document.body.innerHTML = html;
  }

  /* Taken off the screen. A design that knows how to leave says how long it
     takes, `<html data-vent-exit="450">`, and is given the class `vent-out` for
     that long first; every other design goes at once, as it always has. */
  var leaving = null;
  function hide(off, atOnce) {
    var html = document.documentElement;
    if (!off) {
      clearTimeout(leaving);
      leaving = null;
      if (html.classList) html.classList.remove('vent-out');
      html.style.visibility = '';
      return;
    }
    if (leaving !== null || html.style.visibility === 'hidden') return;
    var ms = Math.min(Number(html.getAttribute('data-vent-exit')) || 0, 2000);
    if (atOnce || ms <= 0 || !html.classList) { html.style.visibility = 'hidden'; return; }
    html.classList.add('vent-out');
    leaving = setTimeout(function () {
      leaving = null;
      html.style.visibility = 'hidden';
    }, ms);
  }

  function applyState(next) {
    if (!next) return;
    hide(next.hidden && !ALWAYS, animation.play === null);
    if (animation.play !== null && next.play !== animation.play && !next.hidden) replay();
    animation = next;
  }

  /* The page reloads itself when what it was served with is out of date: the
     file, the runtime, the wiring, a text layer or the position (the server's
     `stamp`). At most once a minute, and never twice for the same stamp, so two
     servers answering differently cannot become a loop. A page that cannot
     remember having reloaded does not reload at all. */
  var STAMP = tag && tag.getAttribute('data-stamp');
  var reloading = false;
  function remember(stamp) {
    var key = 'vent-stamp:' + location.pathname;
    try {
      var last = String(window.sessionStorage.getItem(key) || '').split(' ');
      if (last[1] === stamp || Date.now() - Number(last[0] || 0) < 60000) return false;
      window.sessionStorage.setItem(key, Date.now() + ' ' + stamp);
      return true;
    } catch (e) {
      return false;
    }
  }
  function reloadIfStale(stamp) {
    if (reloading || !STAMP || !stamp || stamp === STAMP) return;
    if (!remember(stamp)) return;
    reloading = true;
    location.reload();
  }

  /* Every 2 seconds on every page, wired or not: "Take off" has to leave the
     screen in front of an audience at once. Overlay addresses have their own
     lane at nginx (100 a second an address), so forty sources fit. */
  function pollState() {
    if (!STATE) return;
    fetch(STATE + (STATE.indexOf('?') === -1 ? '?' : '&') + 'looks=' + encodeURIComponent(looksStamp),
      { cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (body) {
        if (!body || !body.data) return;
        applyState(body.data.animation);
        stateLooks(body.data);
        reloadIfStale(body.data.stamp);
      })
      .catch(function () { /* the venue's line dropped; the design stays as it is */ });
  }
  if (STATE) { pollState(); setInterval(pollState, 2000); }

  /* The clock ticks every second for a wired element and a marked one. The
     marked ones are looked for on each tick, because this script runs before
     the document it decorates exists. */
  setInterval(function () {
    retryPictures();
    if (!lastData) return;
    if (lastData.clock) {
      document.querySelectorAll('[data-vent]').forEach(function (el) {
        if (el.getAttribute('data-vent') !== 'clock.text') return;
        var time = clockText(lastData);
        if (el.textContent !== time) el.textContent = time;
      });
    }
    if (!hasClock && !framed) return;
    BINDINGS.forEach(function (b) {
      if (String(b.field).indexOf('clock') !== 0) return;
      if (ADDED_PATH.test(b.selector)) drawAdded();
      else setValue(find(b.selector), b.kind, read(b.field, null, lastData));
    });
    placeBoxes();
  }, 1000);

  /* Before there is a match the studio's preview borrows one, so there is
     something to press. Sent by the page that framed us, never by a feed, and
     a page nobody framed (OBS) does not listen: a stream cannot show it. */
  var sample = null;
  function blank(v) {
    if (v && typeof v === 'object') {
      if (v.enabled === false) return true;
      return Object.keys(v).every(function (k) { return blank(v[k]); });
    }
    return !v;
  }
  function borrow(data) {
    if (!framed || !sample) return;
    Object.keys(sample).forEach(function (key) {
      if (blank(data[key])) data[key] = sample[key];
      else if (typeof data[key] === 'object' && !Array.isArray(data[key])) {
        Object.keys(sample[key]).forEach(function (k) {
          if (blank(data[key][k])) data[key][k] = sample[key][k];
        });
      }
    });
  }

  function apply(data) {
    firstAnswer();
    borrow(data);
    data.__fetchedAt = Date.now();
    var want = wantedTag();
    writeFonts(data.fonts);
    var teams = data.teams || [];
    data.__team = teams.filter(function (t) {
      return String(t.tag).toUpperCase() === want;
    /* Asked for somebody who is not here: nobody, never whoever is first. */
    })[0] || (want ? {} : teams[0]) || {};
    data.__asked = want;

    /* What a scripted overlay reads. Published before `build()` is called,
       because a file that reads it at the top of its own script runs first. */
    window.VENT = data;

    fill(document, null, data);
    repeat(document, null, data);
    applyBindings(data);

    /* Kept, so a layer built after the first feed arrived still gets its text.
       Filled before `build()` is called, because an overlay that throws must
       not be the reason a caption is left saying the wrong thing. */
    lastData = data;
    fillLayers(data);

    if (typeof window.build === 'function') {
      try {
        window.build(data);
      } catch (err) {
        /* An overlay that throws must not take the page down: the rest of it is
           still on screen in front of an audience. */
        if (window.console) console.warn('V-ENT overlay: build() threw', err);
      }
    }

    if (BINDINGS.length) {
      watchPage();
      applyBindings(data, true); /* after build */
    }
    /* After the wiring, the rules read again: a sheet build() just wrote carries
       the designer's own colours, and its records are dropped below. */
    paintLooks(true);

    /* What this draw wrote is ours, not the page fighting the wiring. */
    if (observer) observer.takeRecords();

    document.documentElement.setAttribute('data-vent-ready', '1');
    sendValues();
    scheduleReport();
    /* Once more when the design's entrance is over, for where things ended up. */
    if (framed && !settled) {
      settled = true;
      setTimeout(scheduleReport, 1500);
    }
  }
  var settled = false;

  /* One request in flight at a time, and a pause after a refusal.

     On 3 September 2026 an overlay open in OBS asked for the feed about
     twenty-five times a second for six seconds, three times in an hour. A
     four-second timer cannot do that on its own; whatever OBS's browser did
     (a burst of queued timer callbacks on becoming visible is the likeliest),
     the page must not let it through. Every one of those requests counted
     against the organiser's own address at the API, so for a minute
     afterwards their console read "Could not reach the server". */
  var inFlight = false;
  var pausedUntil = 0;
  var failures = 0;

  function poll() {
    if (inFlight) return;
    if (Date.now() < pausedUntil) return;
    inFlight = true;
    fetch(FEED_URL, { cache: 'no-store' })
      .then(function (r) {
        if (r.status === 429 || r.status >= 500) {
          /* Asked to slow down, or the server is struggling: wait longer each
             time, up to a minute, then try again. Nothing on screen changes. */
          failures += 1;
          pausedUntil = Date.now() + Math.min(60000, EVERY * Math.pow(2, failures));
          return null;
        }
        return r.json();
      })
      .then(function (body) {
        if (!body || body.status !== 'success') return;
        failures = 0;
        var data = body.data;
        if (followMoved(data)) return;
        /* Redraw only when something moved. A browser source runs for six hours
           at a venue, often on a hotspot, and re-rendering an animation every
           four seconds is how an overlay ends up stuttering on air. */
        if (data.version === lastVersion) {
          /* The version counts the studio's files, it does not name them: a
             look that draws one must hear of one swapped for another. */
          if (lastData && hasLooks()
              && JSON.stringify(data.assets || []) !== JSON.stringify(lastData.assets || [])) {
            lastData.assets = data.assets;
            wear();
          }
          return;
        }
        lastVersion = data.version;
        apply(data);
      })
      .catch(function () {
        /* Keep whatever is on screen. A scoreboard that freezes at the last
           good numbers is recoverable; one that blanks is not. */
        failures += 1;
        pausedUntil = Date.now() + Math.min(60000, EVERY * Math.pow(2, failures));
      })
      .then(function () { inFlight = false; });
  }


  /* -------------------------------------------------- where the file sits

     CEO, 4 September 2026: "should be able to change position even for the
     overlays you upload". The Sits control reached V-ENT's own graphics only,
     and what I had told them, that an uploaded file is moved by editing its
     own CSS, is true and is not an answer: the person holding the file at a
     venue is an operator, not its designer.

     An uploaded file positions itself however its designer chose, so moving it
     means measuring what it actually drew and translating that. The drawn box
     is the union of every visible element's rectangle, not the body's own,
     because a body that fills the frame while its content sits bottom left is
     the normal case and its rectangle says nothing.

     Then the box is moved so it sits at the requested anchor inside a 5%
     safe area, which is 96px across and 54px down at 1920x1080, the same
     margin the studio's own graphics use.

     Three things this deliberately does NOT do:

     - it never runs when nobody has moved the overlay. No attribute, no
       measurement, no transform, and the file is byte for byte what its
       designer wrote
     - it does not scale. Only translation, so nothing is ever drawn above its
       own resolution by a control meant to nudge it
     - it does not fight the file. A design that animates its own position
       keeps animating: the transform is on a wrapper the runtime owns, and the
       file's own transforms are untouched underneath. */

  function readSits() {
    var raw = tag && tag.getAttribute('data-sits');
    if (!raw) return null;
    try {
      var value = JSON.parse(raw);
      return value && value.position ? value : null;
    } catch (err) {
      if (window.console) console.warn('V-ENT overlay: position unreadable', err);
      return null;
    }
  }

  var SITS = readSits();

  /* The union of what the document actually painted. Elements with no size,
     and the wrapper itself, are skipped: an empty container that stretches to
     the frame would otherwise make the box the whole frame and the move a
     no-op, which reads as the control being broken. */
  function drawnBox() {
    var nodes = document.body ? document.body.querySelectorAll('*') : [];
    var left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
    for (var i = 0; i < nodes.length; i += 1) {
      var el = nodes[i];
      if (el.id === 'vent-sits' || el.id === 'vent-layers') continue;
      if (el.localName === 'vent-added-layer' || inAdded(el)) continue;
      var style = window.getComputedStyle(el);
      if (style.display === 'none' || style.visibility === 'hidden'
          || Number(style.opacity) === 0) continue;
      var box = el.getBoundingClientRect();
      if (box.width < 2 || box.height < 2) continue;
      if (box.width >= window.innerWidth && box.height >= window.innerHeight) continue;
      left = Math.min(left, box.left);
      top = Math.min(top, box.top);
      right = Math.max(right, box.right);
      bottom = Math.max(bottom, box.bottom);
    }
    if (!isFinite(left) || right <= left) return null;
    return { left: left, top: top, width: right - left, height: bottom - top };
  }

  function placeFile() {
    if (!SITS || !document.body) return;

    var wrap = document.getElementById('vent-sits');
    if (!wrap) {
      /* A wrapper the runtime owns, so the file's own transforms are left
         alone. Everything the document drew moves into it once. */
      wrap = document.createElement('div');
      wrap.id = 'vent-sits';
      wrap.style.cssText = 'position:absolute;left:0;top:0;width:100%;'
        + 'height:100%;transform-origin:top left';
      while (document.body.firstChild) {
        wrap.appendChild(document.body.firstChild);
      }
      document.body.appendChild(wrap);
    }

    /* Measured with the wrapper back at zero, or the second call would move it
       again by the amount of the first. */
    wrap.style.transform = 'none';
    var box = drawnBox();
    if (!box) return;

    var frameW = window.innerWidth;
    var frameH = window.innerHeight;
    var safeX = frameW * 0.05;
    var safeY = frameH * 0.05;

    var wantLeft = box.left;
    var wantTop = box.top;
    var where = String(SITS.position || '');

    if (where.indexOf('left') !== -1) wantLeft = safeX;
    else if (where.indexOf('right') !== -1) wantLeft = frameW - safeX - box.width;
    else if (where.indexOf('centre') !== -1 || where === 'centre') {
      wantLeft = (frameW - box.width) / 2;
    }

    if (where.indexOf('top') === 0) wantTop = safeY;
    else if (where.indexOf('bottom') === 0) wantTop = frameH - safeY - box.height;
    else if (where.indexOf('middle') === 0 || where === 'centre') {
      wantTop = (frameH - box.height) / 2;
    }

    /* The nudge is in pixels at 1920x1080, so it scales with the frame the
       same way every other measurement on a broadcast graphic does. */
    var unit = frameW / 1920;
    var dx = wantLeft - box.left + (Number(SITS.offset_x) || 0) * unit;
    var dy = wantTop - box.top + (Number(SITS.offset_y) || 0) * unit;

    wrap.style.transform = 'translate(' + Math.round(dx) + 'px,'
      + Math.round(dy) + 'px)';
  }

  /* Re-measured after the fonts land, because a headline in the fallback face
     is a different width and the box would be wrong by exactly that. */
  function watchPlacement() {
    if (!SITS) return;
    placeFile();
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(placeFile).catch(function () {});
    }
    /* Once more after the first paint settles, and on resize, which is what a
       browser source does when somebody changes its size in OBS. */
    setTimeout(placeFile, 400);
    window.addEventListener('resize', placeFile);
  }

  /* The runtime is injected into the head, ahead of the document it decorates,
     so there is usually no body to append a layer to yet. */
  function whenReady(fn) {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', fn);
    } else {
      fn();
    }
  }

  /* A window cut in a page's background goes where its box goes (moved, sized or
     hidden). The page draws the cut as a black shape inside a mask and names
     the box: `<path data-vent-cut="<box id>">`. Opened alone, the page keeps the
     cut as drawn. */
  function followCuts() {
    Array.prototype.forEach.call(document.querySelectorAll('[data-vent-cut]'), function (shape) {
      var box = document.getElementById(shape.getAttribute('data-vent-cut'));
      if (!box) return;
      var svg = shape.ownerSVGElement;
      function cut() {
        var now = box.getBoundingClientRect(), w = box.offsetWidth, h = box.offsetHeight;
        /* The box's own state only: off air hides the whole page, not the box. */
        if (box.style.visibility === 'hidden' || (computed(box) || {}).display === 'none') {
          shape.setAttribute('transform', 'scale(0)');
          return;
        }
        /* Measured from the drawing the cut belongs to, not from the window: a
           chosen position moves the drawing and the box together. */
        var s = svg.getBoundingClientRect();
        var k = s.width / ((svg.viewBox.baseVal || {}).width || s.width);
        /* Laid out with no size (a collapsed preview): the cut stays as drawn
           until the box has one. */
        if (!w || !h || !k) {
          shape.removeAttribute('transform');
          return;
        }
        shape.setAttribute('transform', 'translate(' + (now.left - s.left) / k + ' ' + (now.top - s.top) / k + ') scale('
          + now.width / w / k + ' ' + now.height / h / k + ') translate(' + -box.offsetLeft + ' ' + -box.offsetTop + ')');
      }
      new MutationObserver(cut).observe(box, { attributes: true, attributeFilter: ['style'] });
      if (window.ResizeObserver) new ResizeObserver(cut).observe(box);
      cut();
    });
  }
  whenReady(followCuts);

  whenReady(buildLayers);
  whenReady(drawAdded);
  whenReady(watchPlacement);
  /* A wired list left alone while the file was still being read. */
  whenReady(function () {
    if (lastData && BINDINGS.length) reapply();
  });

  poll();
  if (EVERY > 0) setInterval(poll, EVERY);

  /* So an organiser can prove the link works before it goes on air. */
  window.VENTOverlay = { refresh: poll, feed: FEED_URL };
})();
