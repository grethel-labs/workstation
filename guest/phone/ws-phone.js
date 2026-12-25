/* The browser desktop on a phone (installed by the workstation service). It runs before KasmVNC's client.
 * On a phone a finger pans and zooms the desktop and a bar offers the keys a phone lacks. With the mode
 * "format" the page also tells the workstation the phone's size, the desktop takes that shape, and the
 * finger works as on a phone: it scrolls, holding drags, and the bar has back, home, windows and close.
 * Computers and large tablets are left as they are. */
(function () {
  'use strict';

  /* the arithmetic, also run by the tests (guest/phone_format.py computes the same) */
  function formatSize(w, h) { // CSS pixels of the phone -> pixels of the desktop, at least
    var width = Math.min(w, 1400), height = Math.min(h, 1400);
    var factor = Math.max(1, 540 / width, 380 / height); // programs must fit (phone_format.py: MIN_WIDTH, MIN_HEIGHT)
    factor = Math.max(1, Math.min(factor, 1400 / width, 1400 / height));
    return { w: Math.ceil(width * factor * 2 / 8 - 1e-9) * 8, h: Math.ceil(height * factor - 1e-9) * 2 };
  }
  function formatActive(canvas, css) { // has the desktop taken our shape? It may be larger (a program needed it).
    var want = formatSize(css.w, css.h);
    return canvas.width >= want.w && canvas.height >= want.h && Math.abs(canvas.width / canvas.height - want.w / want.h) < 0.02;
  }
  function formatQuery(css) { return css.w + 'x' + css.h; }
  /* The gestures: a state machine without a browser. It gets the touches and the time and returns what to do.
   * In the phone format a finger scrolls, and holding it first drags; else (controls) a finger moves the view. */
  var HOLD_MS = 500;
  // The desktop only knows wheel notches. One per this many desktop pixels of finger travel moves the content
  // about as far as the finger (a notch is 240 pixels in Chrome at the phone's scaling); KasmVNC makes one
  // notch of every WHEEL pixels of a wheel event.
  var NOTCH = 200, WHEEL = 50;
  var SLOP = 10, DOUBLE_MS = 350, DOUBLE_PX = 40, REST_MS = 80, FLING_MIN = 0.1, FRICTION_MS = 300;
  function middle(p) { return { x: (p[0].x + p[1].x) / 2, y: (p[0].y + p[1].y) / 2 }; }
  function apart(p) { return Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y); }
  function far(a, b) { return Math.hypot(a.x - b.x, a.y - b.y) > SLOP; }

  function coast(vx, vy, ms) { // one step of the momentum after a swipe (px per ms); null when it is over
    if (Math.hypot(vx, vy) < 0.05) return null;
    var keep = Math.exp(-ms / FRICTION_MS), way = FRICTION_MS * (1 - keep);
    return { dx: vx * way, dy: vy * way, vx: vx * keep, vy: vy * keep };
  }

  function notches(size) { // finger travel -> whole notches; a little hysteresis against a trembling finger
    var left = 0;
    return function (d) {
      left += d;
      var n = Math.sign(left) * Math.max(0, Math.floor((Math.abs(left) - size * 0.6) / size) + 1);
      left -= n * size;
      return n || 0;
    };
  }

  function swallowed() { // KasmVNC drops the first notch in a new direction: send one more
    var way = 0;
    return function (n) {
      var now = Math.sign(n);
      if (now && way && now !== way) n += now;
      way = now || way;
      return n;
    };
  }

  function gestures() {
    var g = null, tap = null; // the gesture in progress, the last tap

    function speed(t) { // of the last tenth of a second; a finger that rested does not fling
      var s = g.samples, last = s[s.length - 1];
      if (t - last.t > REST_MS) return null;
      var first = s.filter(function (e) { return last.t - e.t <= 100; })[0];
      var ms = last.t - first.t;
      if (!ms) return null;
      var v = { x: (last.p.x - first.p.x) / ms, y: (last.p.y - first.p.y) / ms };
      return Math.hypot(v.x, v.y) < FLING_MIN ? null : v;
    }

    function drop(out) { // end what holds a button or shows a mark
      if (g.kind === 'drag') out.push(['up', g.last]);
      if (g.kind === 'held') out.push(['unheld']);
    }

    function start(p, t, context, out) {
      if (p.length === 1) {
        if (context.flinging) out.push(['stop']);
        g = { fingers: 1, context: context, start: p[0], last: p[0], samples: [{ t: t, p: p[0] }],
          kind: context.flinging ? 'spent' : null };
      } else if (p.length === 2 && g && g.fingers === 1) {
        drop(out);
        g = { fingers: 2, context: g.context, start: middle(p), last: middle(p), span: apart(p), startSpan: apart(p), kind: null };
      }
    }

    function one(p, t, out) {
      var c = g.context;
      g.samples.push({ t: t, p: p });
      if (g.samples.length > 20) g.samples.shift();
      if (!g.kind && far(g.start, p)) {
        g.kind = c.drag ? 'drag' : c.format || c.scroll ? 'scroll' : 'pan';
        if (g.kind === 'drag') out.push(['down', g.start]);
      } else if (g.kind === 'held' && c.format && far(g.start, p)) {
        g.kind = 'drag';
        out.push(['unheld'], ['down', g.start]);
      }
      if (g.kind === 'drag') out.push(['drag', p]);
      else if (g.kind === 'scroll') out.push(['scroll', g.start, p.x - g.last.x, p.y - g.last.y]);
      else if (g.kind === 'pan') out.push(['pan', p.x - g.last.x, p.y - g.last.y]);
      else return; // still within the slop: the first scroll step counts from the start
      g.last = p;
    }

    function both(p, out) {
      var m = middle(p), span = apart(p);
      if (!g.kind) {
        if (Math.abs(span - g.startSpan) > 30) g.kind = 'pinch';
        else if (far(g.start, m)) g.kind = g.context.format && g.context.zoomed ? 'move' : 'scroll';
      }
      if (!g.kind) return;
      if (g.kind === 'pinch') out.push(['zoom', span / g.span, m], ['pan', m.x - g.last.x, m.y - g.last.y]);
      else if (g.kind === 'move') out.push(['pan', m.x - g.last.x, m.y - g.last.y]);
      else out.push(['scroll', g.start, m.x - g.last.x, m.y - g.last.y]);
      g.span = span;
      g.last = m;
    }

    function click(t, button, out) {
      var p = g.start;
      if (button === 0 && tap && t - tap.t < DOUBLE_MS && Math.hypot(p.x - tap.p.x, p.y - tap.p.y) < DOUBLE_PX) p = tap.p;
      tap = button === 0 ? { t: t, p: p } : null;
      out.push(['click', p, button]);
    }

    function end(cancelled, t, out) {
      if (g.kind === 'drag') out.push(['up', g.last]);
      else if (g.kind === 'held' && g.context.format) {
        out.push(['unheld']);
        if (!cancelled) click(t, 2, out);
      } else if (cancelled) return;
      else if (!g.kind) click(t, g.fingers === 2 || g.context.right ? 2 : 0, out);
      else if (g.kind === 'pinch') out.push(['snap']);
      else if (g.kind === 'scroll' && g.fingers === 1 && g.context.format) {
        var v = speed(t);
        if (v) out.push(['fling', g.start, v.x, v.y]);
      }
    }

    return {
      touch: function (type, p, t, context) {
        var out = [];
        if (type === 'start') start(p, t, context || {}, out);
        else if (!g) return out;
        else if (type === 'move') {
          if (g.fingers === 1 && p.length === 1) one(p[0], t, out);
          else if (g.fingers === 2 && p.length === 2) both(p, out);
        } else if (type === 'hold') {
          if (g.fingers === 1 && !g.kind) {
            g.kind = 'held';
            if (g.context.format) out.push(['held', g.start]);
            else click(t, 2, out);
          }
        } else if (!p.length) { // end or cancel: once the last finger is gone
          end(type === 'cancel', t, out);
          g = null;
        }
        return out;
      }
    };
  }

  // KasmVNC draws the pointer at the desktop's pixel size over a picture that is shown much smaller. Scaled like
  // the picture it is as large as on a computer; `at` is where the pointer points, left/top where it is drawn.
  function cursorFit(at, left, top, k) {
    var round = function (v) { return Math.round(v * 1000) / 1000; };
    return { origin: round(at.x - left) + 'px ' + round(at.y - top) + 'px', transform: 'scale(' + round(k) + ')' };
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { formatSize: formatSize, formatActive: formatActive, formatQuery: formatQuery,
      gestures: gestures, coast: coast, notches: notches, swallowed: swallowed, cursorFit: cursorFit };
    return;
  }

  var phoneMode = window.wsPhoneMode || 'controls';
  function tell(query) { // the request itself is the message: the workstation reads it in its web log
    if (phoneMode === 'format') fetch('./ws-format/' + query + '-' + Date.now(), { cache: 'no-store', credentials: 'include' })
      .catch(function () {});
  }
  var phone = window.matchMedia('(pointer: coarse)').matches && Math.min(screen.width, screen.height) < 600;
  if (!phone) { tell('desktop'); return; } // a computer gets the normal desktop back
  var store = window.localStorage;
  var german = (navigator.language || '').toLowerCase().indexOf('de') === 0;
  var text = function (de, en) { return german ? de : en; };
  var KEPT = ['resize', 'view_clip', 'enable_ime'];

  function button(parent, label, title, action) {
    var b = document.createElement('button');
    b.type = 'button';
    b.textContent = label;
    b.title = title;
    b.setAttribute('aria-label', title);
    b.addEventListener('mousedown', function (e) { e.preventDefault(); }); // the on-screen keyboard stays open
    b.addEventListener('click', function () { action(b); });
    parent.appendChild(b);
    return b;
  }

  function ready(run) {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', run);
    else run();
  }

  if (store.getItem('ws_phone') === 'off') { // the person chose the desktop view: only offer the way back
    tell('desktop');
    ready(function () {
      var back = document.createElement('div');
      back.id = 'ws-back';
      button(back, text('📱 Handy-Ansicht', '📱 Phone view'), text('Zur Handy-Ansicht', 'Back to the phone view'), function () {
        store.removeItem('ws_phone');
        location.reload();
      });
      document.body.appendChild(back);
    });
    return;
  }

  /* settings, before the client reads them */
  var url = new URL(location.href);
  if (url.searchParams.has('resize')) { // the address wins over the stored setting
    url.searchParams.delete('resize');
    history.replaceState(null, '', url.href);
  }
  if (store.getItem('ws_phone_saved') === null) {
    var saved = {};
    KEPT.forEach(function (k) { saved[k] = store.getItem(k); });
    store.setItem('ws_phone_saved', JSON.stringify(saved));
  }
  store.setItem('resize', 'scale'); // the client fits the picture into its box; we size the box
  store.setItem('view_clip', 'false');
  store.setItem('enable_ime', 'true');
  if (store.getItem('ws_phone_profile') !== '1') { // once: what the person changes later stays
    var profile = window.wsPhoneProfile || {};
    Object.keys(profile).forEach(function (k) { store.setItem(k, profile[k]); });
    store.setItem('ws_phone_profile', '1');
  }
  document.documentElement.classList.add('ws-phone');
  var manifest = document.createElement('link');
  manifest.rel = 'manifest';
  manifest.href = './ws-manifest.webmanifest';
  manifest.crossOrigin = 'use-credentials'; // the sign-in protects it like every other file
  document.head.appendChild(manifest);

  function desktopView() {
    var saved = JSON.parse(store.getItem('ws_phone_saved') || '{}');
    KEPT.forEach(function (k) {
      if (saved[k] === null || saved[k] === undefined) store.removeItem(k);
      else store.setItem(k, saved[k]);
    });
    store.removeItem('ws_phone_saved');
    store.setItem('ws_phone', 'off');
    location.reload();
  }

  ready(function () {
    var box = document.getElementById('noVNC_container');
    if (!box) return;
    var view = { scale: 0, x: 0, y: 0, w: 0, h: 0, manual: false };
    var armed = { right: false, scroll: false, drag: false };
    var bar = document.createElement('div');
    var pad = document.createElement('div');
    bar.id = 'ws-bar';
    pad.id = 'ws-touch';

    function canvas() {
      var c = box.querySelector('canvas');
      return c && c.width > 0 && c.clientWidth > 0 ? c : null;
    }

    function area() { // what the person sees above the bar and the on-screen keyboard
      var v = window.visualViewport;
      return { w: v ? v.width : innerWidth, h: (v ? v.height : innerHeight) - bar.offsetHeight };
    }

    function fitScale() {
      var a = area();
      return Math.min(a.w / view.w, a.h / view.h);
    }

    var asked = null; // the size last sent (mode "format")
    var formatted = false;

    function ask(force) {
      var safe = parseFloat(getComputedStyle(bar).paddingBottom) || 4;
      var css = { w: Math.round(innerWidth), h: Math.round(innerHeight - 52 - safe) }; // one row of the bar
      // the height alone changes with the on-screen keyboard: only the width (turning the phone) counts
      if (phoneMode !== 'format' || (!force && asked && asked.w === css.w)) return;
      asked = css;
      view.manual = false;
      tell(formatQuery(css));
    }

    var pointedAt = null, pointer = null; // the last mouse event and KasmVNC's cursor picture
    var wrote = ''; // what we last set: a browser reads a style back rounded its own way, so never compare with that
    function fitCursor() {
      var c = canvas();
      if (!pointer || !pointedAt || !c) return;
      var fit = cursorFit(pointedAt, parseFloat(pointer.style.left) || 0, parseFloat(pointer.style.top) || 0,
        c.clientWidth / c.width);
      if (wrote === fit.origin + fit.transform) return; // writing calls the observer again
      wrote = fit.origin + fit.transform;
      pointer.style.transformOrigin = fit.origin;
      pointer.style.transform = fit.transform;
    }

    function findCursor() { // the client adds it to the body once it is connected
      var found = Array.prototype.filter.call(document.body.children, function (e) {
        return e.tagName === 'CANVAS' && e.style.zIndex === '65535';
      })[0];
      if (!found || found === pointer) return;
      pointer = found; // moved or given another shape: fitted again
      wrote = '';
      new MutationObserver(fitCursor).observe(pointer, { attributes: true, attributeFilter: ['style', 'width', 'height'] });
    }

    function place() {
      var a = area();
      var w = view.w * view.scale, h = view.h * view.scale;
      view.x = w <= a.w ? (a.w - w) / 2 : Math.min(0, Math.max(a.w - w, view.x));
      view.y = h <= a.h ? 0 : Math.min(0, Math.max(a.h - h, view.y));
      box.style.setProperty('left', view.x + 'px', 'important');
      box.style.setProperty('top', view.y + 'px', 'important');
      if (box.dataset.size !== w + 'x' + h) {
        box.dataset.size = w + 'x' + h;
        box.style.setProperty('width', w + 'px', 'important');
        box.style.setProperty('height', h + 'px', 'important');
        window.dispatchEvent(new Event('resize')); // the client rescales the picture to the box
      }
    }

    function layout() {
      findCursor();
      var v = window.visualViewport;
      bar.style.bottom = (v ? Math.max(0, innerHeight - v.height - v.offsetTop) : 0) + 'px';
      var c = canvas();
      if (!c) return;
      view.w = c.width;
      view.h = c.height;
      document.documentElement.classList.add('ws-fit');
      var fits = !!asked && formatActive(c, asked);
      if (fits !== formatted) {
        formatted = fits;
        view.manual = false;
        document.documentElement.classList.toggle('ws-format', fits);
      }
      // in the phone's shape the whole desktop is shown; else readable first: never smaller than half size
      if (!view.manual) view.scale = fits ? fitScale() : Math.min(1, Math.max(0.5, area().h / view.h));
      place();
      fitCursor();
    }

    function zoom(factor, cx, cy) {
      var next = Math.min(2, Math.max(fitScale(), view.scale * factor));
      view.x = cx - (cx - view.x) * next / view.scale;
      view.y = cy - (cy - view.y) * next / view.scale;
      view.scale = next;
      view.manual = true;
      place();
    }

    function pan(dx, dy) {
      view.x += dx;
      view.y += dy;
      place();
    }

    /* the pointer: fingers become the mouse events the client already understands */
    function mouse(type, p, button, buttons) {
      var c = canvas();
      // while a button is held the client listens on its own capture layer, not on the picture
      var held = document.getElementById('noVNC_mouse_capture_elem');
      pointedAt = p;
      if (c && type !== 'mousedown' && held && held.style.display !== 'none') c = held;
      if (c) c.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, view: window,
        clientX: p.x, clientY: p.y, button: button, buttons: buttons }));
    }

    function click(p, button) {
      var held = button === 2 ? 2 : 1;
      mouse('mousemove', p, 0, 0);
      mouse('mousedown', p, button, held);
      setTimeout(function () { mouse('mouseup', p, button, 0); }, 40);
    }

    function wheel(p, dx, dy) {
      var c = canvas();
      if (c) c.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, clientX: p.x, clientY: p.y,
        deltaX: dx, deltaY: dy, deltaMode: 0 }));
    }

    function points(touches) {
      return Array.prototype.map.call(touches, function (t) { return { x: t.clientX, y: t.clientY }; });
    }

    var rec = gestures();
    var holding, flight = null; // the hold timer, the momentum after a swipe
    var mark = document.createElement('div'); // shows that a held finger now drags or right clicks
    mark.id = 'ws-held';

    function arm(name, on) {
      armed[name] = on;
      var b = bar.querySelector('[data-mode="' + name + '"]');
      if (b) b.classList.toggle('ws-on', on);
    }

    var across = notches(NOTCH), along = notches(NOTCH);
    var turnX = swallowed(), turnY = swallowed();

    function scroll(at, dx, dy) { // the content follows the finger
      var c = canvas();
      mouse('mousemove', at, 0, 0); // the wheel turns where the pointer is, not where the event says
      if (!formatted || !c) { wheel(at, -dx * 2, -dy * 2); return; }
      var k = c.width / c.clientWidth; // page pixels -> desktop pixels
      var x = turnX(across(-dx * k)), y = turnY(along(-dy * k));
      if (x || y) wheel(at, x * WHEEL, y * WHEEL);
    }

    function stop() {
      if (flight) cancelAnimationFrame(flight);
      flight = null;
    }

    function fling(at, vx, vy) {
      var before = performance.now();
      (function frame() {
        flight = requestAnimationFrame(function (now) {
          var step = coast(vx, vy, Math.min(50, Math.max(0, now - before)));
          if (!step) { flight = null; return; }
          before = now;
          vx = step.vx;
          vy = step.vy;
          scroll(at, step.dx, step.dy);
          frame();
        });
      })();
    }

    var does = {
      stop: stop,
      fling: fling,
      scroll: scroll,
      pan: pan,
      zoom: function (factor, at) { zoom(factor, at.x, at.y); },
      snap: function () { // pinched nearly all the way out: the whole desktop, and it stays fitted
        if (!formatted || view.scale > fitScale() * 1.15) return;
        view.manual = false;
        view.scale = fitScale();
        place();
      },
      click: function (at, button) {
        click(at, button);
        if (button !== 2) return;
        arm('right', false);
        if (navigator.vibrate) navigator.vibrate(30);
      },
      down: function (at) { mouse('mousemove', at, 0, 0); mouse('mousedown', at, 0, 1); },
      drag: function (at) { mouse('mousemove', at, 0, 1); },
      up: function (at) { mouse('mouseup', at, 0, 0); },
      held: function (at) {
        mark.style.left = at.x + 'px';
        mark.style.top = at.y + 'px';
        mark.classList.add('ws-on');
        if (navigator.vibrate) navigator.vibrate(30); // not on iOS: hence the mark
      },
      unheld: function () { mark.classList.remove('ws-on'); }
    };

    function touch(type, e) {
      e.preventDefault();
      var p = e.touches ? points(e.touches) : [];
      if (type !== 'move') clearTimeout(holding); // the state machine ignores a hold that is too late
      if (type === 'start') {
        release();
        if (!flight) { across = notches(NOTCH); along = notches(NOTCH); }
        if (p.length === 1) holding = setTimeout(function () { run(rec.touch('hold', [], performance.now())); }, HOLD_MS);
      }
      run(rec.touch(type, p, performance.now(), type === 'start' ? {
        format: formatted, drag: armed.drag, scroll: armed.scroll, right: armed.right,
        zoomed: view.scale > fitScale() * 1.02, flinging: !!flight } : undefined));
    }

    function run(steps) { steps.forEach(function (a) { does[a[0]].apply(null, a.slice(1)); }); }

    ['start', 'move', 'end', 'cancel'].forEach(function (type) {
      pad.addEventListener('touch' + type, function (e) { touch(type, e); }, { passive: false });
    });

    /* the bar */
    function press(id) {
      var b = document.getElementById(id);
      if (b) b.click();
    }

    var SHIFT = ['ShiftLeft', 'Shift'], TAB = ['Tab', 'Tab'];
    var ALT = 'noVNC_toggle_alt_button', CTRL = 'noVNC_toggle_ctrl_button';

    function send(type, k) {
      document.getElementById('noVNC_keyboardinput').dispatchEvent(
        new KeyboardEvent(type, { bubbles: true, cancelable: true, code: k[0], key: k[1] }));
    }

    // Alt and Ctrl go through KasmVNC's own switches: typed keys it would turn into a Mac's on an iPhone.
    function hold(id) { // press it unless the person already holds it; returns how to let it go again
      var b = document.getElementById(id);
      if (!b || b.classList.contains('noVNC_selected')) return function () {};
      b.click();
      return function () { if (b.classList.contains('noVNC_selected')) b.click(); };
    }

    function chord(modifiers, key) {
      release();
      var up = modifiers.map(hold);
      send('keydown', key);
      send('keyup', key);
      // KasmVNC queues typed keys but sends its switches at once: let go after the key went out
      setTimeout(function () { up.reverse().forEach(function (let_go) { let_go(); }); }, 120);
    }

    var switching = null, letGo; // Alt stays down for a moment: the window list stays open, each tap goes on
    function release() {
      if (switching === null) return;
      clearTimeout(switching);
      switching = null;
      letGo();
    }

    function switchWindow(back) {
      if (switching === null) letGo = hold(ALT);
      else clearTimeout(switching);
      if (back) send('keydown', SHIFT);
      send('keydown', TAB);
      send('keyup', TAB);
      if (back) send('keyup', SHIFT);
      switching = setTimeout(release, 1200);
    }

    function phoneKey(label, title, action) {
      button(bar, label, title, action).classList.add('ws-key', 'ws-shape');
    }

    function sticky(label, title, id) {
      button(bar, label, title, function (b) {
        press(id);
        b.classList.toggle('ws-on');
      }).classList.add('ws-more');
    }

    function mode(label, title, name) {
      var b = button(bar, label, title, function () { arm(name, !armed[name]); });
      b.dataset.mode = name;
      b.classList.add('ws-more');
    }

    button(bar, '▾', text('Leiste ein- und ausklappen', 'Show or hide the bar'), function (b) {
      b.textContent = bar.classList.toggle('ws-closed') ? '⌨' : '▾';
      layout();
    }).className = 'ws-handle';
    // Not "has the input the focus?": the client focuses it by itself, without a keyboard on the screen.
    button(bar, text('⌨ Tastatur', '⌨ Keys'), text('Bildschirmtastatur', 'On-screen keyboard'), function (b) {
      var input = document.getElementById('noVNC_keyboardinput');
      var open = b.classList.toggle('ws-on');
      input.blur();
      if (!open) return;
      input.addEventListener('blur', function () { b.classList.remove('ws-on'); }, { once: true });
      input.focus(); // inside the tap, or the phone shows no keyboard
    }).classList.add('ws-key');
    // the phone's keys, with Xfce's own shortcuts
    phoneKey(text('‹ Zurück', '‹ Back'), text('Zurück (Alt+Links)', 'Back (Alt+Left)'), function () { chord([ALT], ['ArrowLeft', 'ArrowLeft']); });
    phoneKey('⌂ Home', text('Startseite', 'Start page'), function () { chord([CTRL, ALT], ['KeyH', 'h']); });
    phoneKey(text('❐ Fenster', '❐ Windows'), text('Offene Fenster', 'Open windows'), function () { chord([CTRL, ALT], ['KeyS', 's']); });
    phoneKey(text('✕ Schließen', '✕ Close'), text('Fenster schließen', 'Close the window'), function () { chord([CTRL, ALT], ['KeyW', 'w']); });
    button(bar, 'Esc', 'Esc', function () { press('noVNC_send_esc_button'); }).classList.add('ws-more');
    button(bar, 'Tab', 'Tab', function () { press('noVNC_send_tab_button'); }).classList.add('ws-more');
    sticky(text('Strg', 'Ctrl'), text('Strg halten', 'Hold Ctrl'), 'noVNC_toggle_ctrl_button');
    sticky('Alt', text('Alt halten', 'Hold Alt'), 'noVNC_toggle_alt_button');
    [['←', 'ArrowLeft'], ['↑', 'ArrowUp'], ['↓', 'ArrowDown'], ['→', 'ArrowRight']].forEach(function (a) {
      button(bar, a[0], a[1], function () { chord([], [a[1], a[1]]); }).classList.add('ws-more');
    });
    mode(text('Rechtsklick', 'Right'), text('Nächstes Tippen ist ein Rechtsklick', 'The next tap is a right click'), 'right');
    mode(text('Scrollen', 'Scroll'), text('Ein Finger scrollt', 'One finger scrolls'), 'scroll');
    mode(text('Ziehen', 'Drag'), text('Ein Finger zieht mit gedrückter Maustaste', 'One finger drags with the button held'), 'drag');
    button(bar, text('Mehr', 'More'), text('Weitere Tasten', 'More keys'), function (b) {
      b.classList.toggle('ws-on', bar.classList.toggle('ws-open'));
      layout();
    }).className = 'ws-toggle';
    button(bar, '−', text('Verkleinern', 'Zoom out'), function () { var a = area(); zoom(0.8, a.w / 2, a.h / 2); }).classList.add('ws-zoom');
    button(bar, '+', text('Vergrößern', 'Zoom in'), function () { var a = area(); zoom(1.25, a.w / 2, a.h / 2); }).classList.add('ws-zoom');
    button(bar, text('Ganz', 'Fit'), text('Ganzen Desktop zeigen', 'Show the whole desktop'), function () {
      view.manual = true;
      view.scale = fitScale();
      place();
    }).classList.add('ws-zoom');
    // KasmVNC's own handle at the left edge is out of the way in the phone's shape; this brings it back
    button(bar, text('Anzeige', 'Display'), text('Einstellungen der Anzeige', 'Display settings'), function (b) {
      b.classList.toggle('ws-on', document.documentElement.classList.toggle('ws-kasm'));
    }).className = 'ws-more ws-display';
    button(bar, text('Desktop-Ansicht', 'Desktop view'), text('Ohne Handy-Bedienung', 'Without the phone controls'), desktopView)
      .classList.add('ws-more');

    var swipe = null;
    bar.addEventListener('touchstart', function (e) {
      stop(); // a key ends the momentum
      swipe = formatted && e.touches.length === 1 ? points(e.touches)[0] : null;
    }, { passive: true });
    bar.addEventListener('touchend', function (e) {
      if (!swipe) return;
      var p = points(e.changedTouches)[0], dx = p.x - swipe.x;
      if (Math.abs(dx) > 60 && Math.abs(p.y - swipe.y) < 30) {
        e.preventDefault(); // not a tap on the button under the finger
        switchWindow(dx < 0);
      }
      swipe = null;
    }, { passive: false });

    document.body.appendChild(pad);
    document.body.appendChild(mark);
    document.body.appendChild(bar);
    window.addEventListener('orientationchange', function () { view.manual = false; });
    if (window.visualViewport) window.visualViewport.addEventListener('resize', layout);
    var turned;
    window.addEventListener('resize', function () { clearTimeout(turned); turned = setTimeout(function () { ask(false); }, 600); });
    // coming back to the page: a computer may have taken the desktop in between
    document.addEventListener('visibilitychange', function () { if (!document.hidden) ask(true); });
    ask(true);
    setInterval(layout, 500); // the picture appears late and changes size with the console
  });
})();
