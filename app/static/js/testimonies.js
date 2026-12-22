/* Testimonies: read-more toggles, scroll-snap rail controls, quiet reveal,
   and the photo preview on the share form. No inline handlers (CSP). */
(function () {
    'use strict';

    var reduceMotion = window.matchMedia &&
        window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    /* ---------- Read more (only where the text actually overflows) ---------- */
    function setupReadMore(card) {
        var text = card.querySelector('.tm-card__text');
        var btn = card.querySelector('.tm-card__more');
        if (!text || !btn || card.dataset.tmReady) return;

        card.classList.add('is-clampable');
        // Measure after clamping: overflow means there is more to show.
        if (text.scrollHeight - text.clientHeight < 2) {
            card.classList.remove('is-clampable');
            return;
        }
        card.dataset.tmReady = '1';
        btn.hidden = false;
        var label = btn.querySelector('.tm-card__more-label') || btn;
        btn.addEventListener('click', function () {
            var open = btn.getAttribute('aria-expanded') === 'true';
            btn.setAttribute('aria-expanded', open ? 'false' : 'true');
            card.classList.toggle('is-open', !open);
            label.textContent = open ? 'Read more' : 'Show less';
        });
    }

    function setupAllReadMore() {
        document.querySelectorAll('.tm-card').forEach(setupReadMore);
    }
    setupAllReadMore();
    // Re-measure once styles/fonts have settled (first visits on slow links).
    window.addEventListener('load', setupAllReadMore);
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(setupAllReadMore);

    /* ---------- Rail: prev/next + arrow keys ---------- */
    document.querySelectorAll('[data-tm-rail]').forEach(function (rail) {
        var section = rail.closest('section') || document;
        var nav = section.querySelector('[data-tm-nav]');
        var prev = section.querySelector('[data-tm-prev]');
        var next = section.querySelector('[data-tm-next]');
        var behavior = reduceMotion ? 'auto' : 'smooth';

        function step() {
            var item = rail.querySelector('.tm-rail__item');
            if (!item) return rail.clientWidth;
            var gap = parseFloat(getComputedStyle(rail).columnGap) || 0;
            return item.getBoundingClientRect().width + gap;
        }

        function update() {
            var max = rail.scrollWidth - rail.clientWidth;
            var scrollable = max > 4;
            if (nav) nav.hidden = !scrollable;
            if (prev) prev.disabled = rail.scrollLeft <= 4;
            if (next) next.disabled = rail.scrollLeft >= max - 4;
        }

        function go(dir) {
            rail.scrollBy({ left: dir * step(), behavior: behavior });
        }

        if (prev) prev.addEventListener('click', function () { go(-1); });
        if (next) next.addEventListener('click', function () { go(1); });

        rail.addEventListener('keydown', function (e) {
            if (e.target !== rail) return;
            if (e.key === 'ArrowRight') { e.preventDefault(); go(1); }
            else if (e.key === 'ArrowLeft') { e.preventDefault(); go(-1); }
        });

        var ticking = false;
        rail.addEventListener('scroll', function () {
            if (ticking) return;
            ticking = true;
            requestAnimationFrame(function () { ticking = false; update(); });
        }, { passive: true });
        window.addEventListener('resize', update);
        window.addEventListener('load', update);
        update();
    });

    /* ---------- Reveal: fade + 10px rise, staggered, once ---------- */
    if (!reduceMotion && 'IntersectionObserver' in window) {
        document.querySelectorAll('[data-tm-reveal]').forEach(function (group) {
            var items = Array.prototype.slice.call(group.children);
            if (!items.length) return;
            group.classList.add('tm-reveal-ready');
            var observer = new IntersectionObserver(function (entries) {
                var batch = entries.filter(function (en) { return en.isIntersecting; });
                batch.forEach(function (en, i) {
                    en.target.style.setProperty('--tm-delay', Math.min(i, 4) * 80 + 'ms');
                    en.target.classList.add('is-in');
                    observer.unobserve(en.target);
                });
            }, { root: null, rootMargin: '0px 0px -8% 0px', threshold: 0.12 });
            items.forEach(function (el) { observer.observe(el); });
        });
    }

    /* ---------- Share form: local photo preview ---------- */
    var file = document.querySelector('.tm-form__file');
    var preview = document.querySelector('[data-tm-preview]');
    if (file && preview && window.URL && URL.createObjectURL) {
        var img = preview.querySelector('img');
        var lastUrl = null;
        file.addEventListener('change', function () {
            if (lastUrl) { URL.revokeObjectURL(lastUrl); lastUrl = null; }
            var f = file.files && file.files[0];
            if (!f || !/^image\/(jpeg|png|webp)$/.test(f.type)) {
                preview.hidden = true;
                return;
            }
            lastUrl = URL.createObjectURL(f);
            img.src = lastUrl;
            img.alt = 'Preview of your photo';
            preview.hidden = false;
        });
    }
})();
