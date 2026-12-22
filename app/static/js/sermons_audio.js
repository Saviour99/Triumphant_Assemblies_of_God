// Audio archive on the public sermons page (public/sermons.html).
//
// - Pages the audio cards client-side, 6 per page (3 rows of 2), with
//   Previous / Next buttons and a "Page X of Y" live status. Without JS every
//   card stays visible and the pager stays hidden (it ships with [hidden]).
// - Changing page pauses any track on the page being left, so nothing keeps
//   playing with its controls out of sight. main.js's single-track rule
//   (starting one track pauses the others) still applies, since every
//   <audio> stays in the DOM and only the card's [hidden] attribute changes.
// - Fills in each card's length once the browser has read the file's metadata.
(function () {
    'use strict';

    function formatDuration(seconds) {
        var total = Math.floor(seconds); // floor, to match the native player's clock
        var h = Math.floor(total / 3600);
        var m = Math.floor((total % 3600) / 60);
        var s = total % 60;
        var pad = function (n) { return (n < 10 ? '0' : '') + n; };
        return h > 0 ? h + ':' + pad(m) + ':' + pad(s) : m + ':' + pad(s);
    }

    function initDurations(grid) {
        grid.querySelectorAll('[data-audio-card]').forEach(function (card) {
            var audio = card.querySelector('audio');
            var wrap = card.querySelector('[data-audio-duration]');
            var value = card.querySelector('[data-audio-duration-value]');
            if (!audio || !wrap || !value) return;
            var show = function () {
                if (isFinite(audio.duration) && audio.duration > 0) {
                    value.textContent = formatDuration(audio.duration);
                    wrap.hidden = false;
                }
            };
            if (audio.readyState >= 1) show();
            audio.addEventListener('loadedmetadata', show);
        });
    }

    function initPager(section, grid) {
        var pager = section.querySelector('[data-audio-pager]');
        var prev = section.querySelector('[data-audio-prev]');
        var next = section.querySelector('[data-audio-next]');
        var status = section.querySelector('[data-audio-status]');
        var cards = Array.prototype.slice.call(grid.querySelectorAll('[data-audio-card]'));
        var perPage = parseInt(grid.getAttribute('data-per-page'), 10) || 6;
        if (!pager || !prev || !next || !status || cards.length <= perPage) return;

        var totalPages = Math.ceil(cards.length / perPage);
        var page = 1;
        var reduceMotion = window.matchMedia &&
            window.matchMedia('(prefers-reduced-motion: reduce)').matches;

        function render() {
            var start = (page - 1) * perPage;
            cards.forEach(function (card, i) {
                var visible = i >= start && i < start + perPage;
                if (!visible) {
                    var audio = card.querySelector('audio');
                    if (audio && !audio.paused) audio.pause();
                }
                card.hidden = !visible;
            });
            prev.disabled = page === 1;
            next.disabled = page === totalPages;
            status.textContent = 'Page ' + page + ' of ' + totalPages;
        }

        function go(delta, fromButton) {
            var target = Math.min(totalPages, Math.max(1, page + delta));
            if (target === page) return;
            page = target;
            render();
            // A disabled button drops keyboard focus; hand it to the other one.
            if (fromButton.disabled) (fromButton === next ? prev : next).focus();
            section.scrollIntoView({ behavior: reduceMotion ? 'auto' : 'smooth', block: 'start' });
        }

        prev.addEventListener('click', function () { go(-1, prev); });
        next.addEventListener('click', function () { go(1, next); });

        pager.hidden = false;
        render();
    }

    function init() {
        var section = document.getElementById('audio-archive');
        var grid = section && section.querySelector('[data-audio-grid]');
        if (!grid) return;
        initDurations(grid);
        initPager(section, grid);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
