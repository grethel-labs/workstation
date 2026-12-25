/* The browser desktop on a phone (installed by the workstation service). It runs before KasmVNC's client.
 * On a phone a finger pans and zooms the desktop and a bar offers the keys a phone lacks. With the mode
 * "format" the page also tells the workstation the phone's size, and the desktop takes that shape.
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
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { formatSize: formatSize, formatActive: formatActive, formatQuery: formatQuery };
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

    function middle(p) { return { x: (p[0].x + p[1].x) / 2, y: (p[0].y + p[1].y) / 2 }; }
    function apart(p) { return Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y); }
    function far(a, b) { return Math.hypot(a.x - b.x, a.y - b.y) > 10; }

    var g = null; // the gesture in progress
    function arm(name, on) {
      armed[name] = on;
      var b = bar.querySelector('[data-mode="' + name + '"]');
      if (b) b.classList.toggle('ws-on', on);
    }

    function rightClick(p) {
      click(p, 2);
      arm('right', false);
      if (navigator.vibrate) navigator.vibrate(30);
    }

    pad.addEventListener('touchstart', function (e) {
      e.preventDefault();
      var p = points(e.touches);
      if (p.length === 1) {
        g = { fingers: 1, start: p[0], last: p[0], kind: null };
        var mine = g;
        g.hold = setTimeout(function () {
          if (g === mine && !g.kind) { g.kind = 'held'; rightClick(g.start); }
        }, 500);
      } else if (p.length === 2 && g) {
        clearTimeout(g.hold);
        if (g.kind === 'drag') mouse('mouseup', g.last, 0, 0);
        g = { fingers: 2, start: middle(p), last: middle(p), span: apart(p), startSpan: apart(p), kind: null };
      }
    }, { passive: false });

    pad.addEventListener('touchmove', function (e) {
      e.preventDefault();
      var p = points(e.touches);
      if (!g) return;
      if (g.fingers === 1 && p.length === 1) {
        if (!g.kind && far(g.start, p[0])) {
          clearTimeout(g.hold);
          g.kind = armed.drag ? 'drag' : armed.scroll ? 'scroll' : 'pan';
          if (g.kind === 'drag') { mouse('mousemove', g.start, 0, 0); mouse('mousedown', g.start, 0, 1); }
        }
        if (g.kind === 'drag') mouse('mousemove', p[0], 0, 1);
        else if (g.kind === 'scroll') wheel(g.start, (g.last.x - p[0].x) * 2, (g.last.y - p[0].y) * 2);
        else if (g.kind === 'pan') pan(p[0].x - g.last.x, p[0].y - g.last.y);
        g.last = p[0];
      } else if (g.fingers === 2 && p.length === 2) {
        var m = middle(p), span = apart(p);
        if (!g.kind) {
          if (Math.abs(span - g.startSpan) > 30) g.kind = 'pinch';
          else if (far(g.start, m)) g.kind = 'scroll';
        }
        if (g.kind === 'pinch') { zoom(span / g.span, m.x, m.y); pan(m.x - g.last.x, m.y - g.last.y); }
        else if (g.kind === 'scroll') wheel(g.start, (g.last.x - m.x) * 2, (g.last.y - m.y) * 2);
        g.span = span;
        g.last = m;
      }
    }, { passive: false });

    function end(e) {
      e.preventDefault();
      if (!g || e.touches.length) return;
      clearTimeout(g.hold);
      if (e.type === 'touchend' && !g.kind) {
        if (g.fingers === 2 || armed.right) rightClick(g.start);
        else click(g.start, 0);
      }
      if (g.kind === 'drag') mouse('mouseup', g.last, 0, 0);
      g = null;
    }
    pad.addEventListener('touchend', end, { passive: false });
    pad.addEventListener('touchcancel', end, { passive: false });

    /* the bar */
    function press(id) {
      var b = document.getElementById(id);
      if (b) b.click();
    }

    function key(name) {
      var target = document.getElementById('noVNC_keyboardinput');
      ['keydown', 'keyup'].forEach(function (type) {
        target.dispatchEvent(new KeyboardEvent(type, { bubbles: true, cancelable: true, key: name, code: name }));
      });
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
      if (name !== 'right') b.classList.add('ws-more');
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
    });
    button(bar, 'Esc', 'Esc', function () { press('noVNC_send_esc_button'); });
    button(bar, 'Tab', 'Tab', function () { press('noVNC_send_tab_button'); });
    sticky(text('Strg', 'Ctrl'), text('Strg halten', 'Hold Ctrl'), 'noVNC_toggle_ctrl_button');
    sticky('Alt', text('Alt halten', 'Hold Alt'), 'noVNC_toggle_alt_button');
    [['←', 'ArrowLeft'], ['↑', 'ArrowUp'], ['↓', 'ArrowDown'], ['→', 'ArrowRight']].forEach(function (a) {
      button(bar, a[0], a[1], function () { key(a[1]); }).classList.add('ws-more');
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
    button(bar, text('Desktop-Ansicht', 'Desktop view'), text('Ohne Handy-Bedienung', 'Without the phone controls'), desktopView)
      .classList.add('ws-more');

    document.body.appendChild(pad);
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
