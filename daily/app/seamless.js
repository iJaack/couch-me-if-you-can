// Home can load behind webOS's splash. Gate motion on visibility, not script load.
(function () {
  'use strict';
  var body = document.body, phase = 'idle', frame, timer, focusTimer, lastWake, trace;
  var holdTimer, earliest = 0;
  var reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  function params(event) {
    try {
      var raw = (event && event.detail && (event.detail.params || event.detail)) ||
        (window.webOSSystem && window.webOSSystem.launchParams) ||
        (window.PalmSystem && window.PalmSystem.launchParams);
      return (typeof raw === 'string' ? JSON.parse(raw) : raw) || {};
    } catch (e) { return {}; }
  }
  function record(label) {
    trace[label] = Date.now();
    // Only the most recent attempt. Never store input, app history or launch parameters.
    try { localStorage.setItem('tvhome.lastReveal', JSON.stringify(trace)); } catch (e) {}
    console.info('LettoHome', label, trace[label]);
  }
  function finish(reason) {
    if (phase === 'idle') return;
    clearTimeout(timer);
    clearTimeout(holdTimer);
    clearTimeout(focusTimer);
    cancelAnimationFrame(frame);
    body.classList.remove('waitingReveal', 'seamless');
    phase = 'idle';
    record(reason);
  }
  function visible() {
    return !document.hidden && document.visibilityState !== 'hidden';
  }
  function schedule(allowUnfocused) {
    if (phase !== 'waiting' || !visible()) return;
    // A cold web view may already be painting underneath the LG splash.
    var remaining = earliest - performance.now();
    if (remaining > 0) {
      clearTimeout(holdTimer);
      holdTimer = setTimeout(function () { schedule(false); }, Math.ceil(remaining));
      return;
    }
    if (!allowUnfocused && !document.hasFocus()) {
      // Some TV versions do not send focus for a foreground web app.
      if (!focusTimer) focusTimer = setTimeout(function () { schedule(true); }, 450);
      return;
    }
    clearTimeout(focusTimer);
    phase = 'painting';
    frame = requestAnimationFrame(function () {
      frame = requestAnimationFrame(function () {
        if (phase !== 'painting') return;
        if (!visible()) { phase = 'waiting'; return; }
        phase = 'playing';
        body.classList.remove('waitingReveal');
        body.classList.add('seamless');
        record('started');
        timer = setTimeout(function () { finish('timeout'); }, 1750);
      });
    });
  }
  function holdForSplash(stamp, event) {
    // Measured launch to visible was 3.26–3.32 s. BusyBox rounds
    // the launch clock down to whole seconds. Cap any clock drift.
    var age = Date.now() - Number(stamp);
    if (stamp && age >= 0 && age < 10000) {
      return Math.min(1900, Math.max(0, 4550 - age));
    }
    return event ? 0 : 1550;
  }
  function start(event) {
    var p = params(event);
    if (p.lettoWake && lastWake === p.lettoWake) return;
    if (event && !p.lettoWake) return;
    if (phase !== 'idle') {
      if (p.lettoWake && phase === 'waiting') {
        lastWake = p.lettoWake;
        earliest = performance.now() + holdForSplash(lastWake, event);
        schedule(false);
      }
      return;
    }
    if (!p.lettoWake && (!window.PalmSystem && !window.webOSSystem || p.lettoShortcut)) {
      if (!reduced) body.classList.add('normalEntry');
      return;
    }
    lastWake = p.lettoWake;
    trace = {trigger: lastWake ? 'wake' : 'cold'};
    earliest = performance.now() + holdForSplash(lastWake, event);
    phase = 'waiting';
    record('requested');
    if (reduced) { finish('reduced'); return; }
    body.classList.remove('normalEntry');
    body.classList.add('waitingReveal');
    focusTimer = null;
    schedule(false);
  }
  function visibility() {
    if (visible()) schedule(false);
    else if (phase === 'playing') finish('hidden');
    else if (phase !== 'idle') {
      cancelAnimationFrame(frame);
      clearTimeout(focusTimer);
      focusTimer = null;
      phase = 'waiting';
    }
  }
  ['keydown', 'pointerdown', 'mousedown', 'touchstart', 'wheel', 'click'].forEach(function (name) {
    document.addEventListener(name, function () { finish('input'); }, true);
  });
  document.getElementById('glass').addEventListener('animationend', function (e) {
    if (phase === 'playing' && e.animationName === 'wakeFade') finish('completed');
  });
  document.addEventListener('visibilitychange', visibility);
  window.addEventListener('focus', visibility);
  document.addEventListener('webOSLaunch', start);
  document.addEventListener('webOSRelaunch', start);
  window.addEventListener('webOSLaunch', start);
  window.addEventListener('webOSRelaunch', start);
  start();
})();
