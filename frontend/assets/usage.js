/* Page views and active time for the site usage report. See usage.py for what
   is stored. Every page loads this; the home page also calls dsUsage.page()
   when it switches sections. Nothing here may ever break a page. */
(function () {
  "use strict";
  var IDLE_MS = 60000, SEND_MS = 30000;
  var current = null, lastInput = Date.now(), lastTick = Date.now(), lastSend = 0;

  function id() {
    var bytes = new Uint8Array(12);
    crypto.getRandomValues(bytes);
    return Array.prototype.map.call(bytes, function (b) { return ('0' + b.toString(16)).slice(-2); }).join('');
  }

  // Kept only until this tab closes.
  var visit = '';
  try { visit = sessionStorage.getItem('ds-visit') || ''; } catch (e) {}
  if (!visit) {
    visit = id();
    try { sessionStorage.setItem('ds-visit', visit); } catch (e) {}
  }

  function send() {
    if (!current) return;
    var seconds = Math.floor(current.ms / 1000);
    if (seconds === current.sent) return;
    current.sent = seconds;
    lastSend = Date.now();
    var body = JSON.stringify({ view: current.view, visit: visit, page: current.page, seconds: seconds });
    try {
      if (navigator.sendBeacon && navigator.sendBeacon('/api/usage', new Blob([body], { type: 'application/json' }))) return;
      fetch('/api/usage', { method: 'POST', body: body, keepalive: true, credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' } }).catch(function () {});
    } catch (e) {}
  }

  function tick() {
    var now = Date.now(), step = Math.min(now - lastTick, 2000);
    lastTick = now;
    if (!current || document.visibilityState !== 'visible') return;
    if (step > 0 && now - lastInput < IDLE_MS) current.ms += step;
    if (now - lastSend >= SEND_MS) send();
  }

  function start(page) {
    if (current && current.page === page) return;
    tick();
    send();
    current = { view: id(), page: page, ms: 0, sent: -1 };
    lastInput = Date.now();
    send();
  }

  ['pointerdown', 'pointermove', 'keydown', 'wheel', 'touchstart', 'touchmove', 'scroll'].forEach(function (type) {
    window.addEventListener(type, function () { lastInput = Date.now(); }, { capture: true, passive: true });
  });
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'hidden') { send(); } else { lastTick = lastInput = Date.now(); }
  });
  window.addEventListener('pagehide', function () { tick(); send(); });
  window.addEventListener('pageshow', function (e) {
    // Back button: the browser revived the old page, which is a new view.
    if (e.persisted && current) { var page = current.page; current = null; lastTick = Date.now(); start(page); }
  });
  setInterval(tick, 1000);

  window.dsUsage = { page: start };
  // The home page reports its own sections. The report itself is not counted.
  if (location.pathname !== '/' && location.pathname.indexOf('/admin/') !== 0) start(location.pathname);
})();
