/* Admin > E-books add/edit: show the price field only when "Free to
   download" is unchecked. Same data-attribute toggle convention as
   live_stream.js's platform switch. */
(function () {
    'use strict';

    var toggle = document.querySelector('[data-ebook-free-toggle]');
    if (!toggle) { return; }
    var panel = document.querySelector('[data-price-panel="paid"]');
    if (!panel) { return; }
    var sync = function () {
        panel.hidden = toggle.checked;
    };
    toggle.addEventListener('change', sync);
    sync();
})();
