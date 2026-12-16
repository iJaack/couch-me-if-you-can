'use strict';

window.lettoIcon = (function () {
  var tenSeconds = '<path d="m8.8 12.2 1.5-1.1v5.6" stroke-width="1.35"/>' +
    '<rect x="13" y="11.1" width="3.4" height="5.6" rx="1.7" stroke-width="1.35"/>';
  var icons = {
    home: '<path d="m3 10 9-7 9 7v11h-7v-7h-4v7H3z"/>',
    library: '<path d="M5 4h14v17l-7-5-7 5z"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-8v.1"/>',
    apps: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
    airplay: '<path d="M7 17H4V4h16v13h-3M12 14l5 7H7z"/>',
    search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
    offline: '<path d="M12 3v12m-5-5 5 5 5-5M4 17v4h16v-4"/>',
    corner: '<rect x="2.5" y="4.5" width="19" height="15" rx="2"/><rect x="12.5" y="11.5" width="6" height="4.5" rx=".7"/>',
    play: '<path fill="currentColor" d="m8 4 13 8L8 20z"/>',
    pause: '<path d="M8 5v14m8-14v14" stroke-width="3"/>',
    backTen: '<path d="M4 10a8.5 8.5 0 1 1 2.4 8.2M4 5v5h5"/>' + tenSeconds,
    forwardTen: '<path d="M20 10a8.5 8.5 0 1 0-2.4 8.2M20 5v5h-5"/>' + tenSeconds,
    captions: '<rect x="2.5" y="4.5" width="19" height="15" rx="2"/><path d="M10 10a2.3 2.3 0 1 0 0 4m7-4a2.3 2.3 0 1 0 0 4"/>',
    next: '<path fill="currentColor" d="m4 5 11 7-11 7z"/><path d="M20 5v14"/>'
  };
  return function (name) {
    return '<svg class="controlIcon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
      'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">' + icons[name] + '</svg>';
  };
})();
