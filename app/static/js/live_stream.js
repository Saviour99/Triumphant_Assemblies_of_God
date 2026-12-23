/* Admin > Live stream: show only the URL field for the selected platform.
   Same data-attribute convention as admin_gallery.js's video-source toggle. */
(function () {
    'use strict';

    var radios = document.querySelectorAll('[data-live-platform]');
    if (!radios.length) { return; }
    var panels = document.querySelectorAll('[data-platform-panel]');
    var sync = function () {
        var chosen = 'youtube';
        radios.forEach(function (r) { if (r.checked) { chosen = r.value; } });
        panels.forEach(function (p) {
            p.hidden = p.getAttribute('data-platform-panel') !== chosen;
        });
    };
    radios.forEach(function (r) { r.addEventListener('change', sync); });
    sync();
})();
