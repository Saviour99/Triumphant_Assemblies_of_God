/* Public /gallery: photo lightbox + click-to-load YouTube players.
   Without JS the photo links open the image and the play buttons open the
   video on YouTube, so nothing depends on this file. */
(function () {
    'use strict';

    /* ================= Lightbox ================= */
    var items = Array.prototype.slice.call(document.querySelectorAll('[data-lightbox-item]'));
    if (items.length) {
        var box = null, img, caption, counter, btnPrev, btnNext, btnClose;
        var index = 0;
        var opener = null;

        var build = function () {
            box = document.createElement('div');
            box.className = 'lightbox';
            box.setAttribute('role', 'dialog');
            box.setAttribute('aria-modal', 'true');
            box.setAttribute('aria-label', 'Photo viewer');
            box.hidden = true;
            box.innerHTML =
                '<p class="lightbox-counter" aria-live="polite"></p>' +
                '<figure class="lightbox-figure">' +
                '<img class="lightbox-img" alt="">' +
                '<figcaption class="lightbox-caption"></figcaption>' +
                '</figure>' +
                '<button type="button" class="lightbox-btn lightbox-prev" aria-label="Previous photo"><i class="fa-solid fa-chevron-left" aria-hidden="true"></i></button>' +
                '<button type="button" class="lightbox-btn lightbox-next" aria-label="Next photo"><i class="fa-solid fa-chevron-right" aria-hidden="true"></i></button>' +
                '<button type="button" class="lightbox-btn lightbox-close" aria-label="Close photo viewer"><i class="fa-solid fa-xmark" aria-hidden="true"></i></button>';
            document.body.appendChild(box);
            img = box.querySelector('.lightbox-img');
            caption = box.querySelector('.lightbox-caption');
            counter = box.querySelector('.lightbox-counter');
            btnPrev = box.querySelector('.lightbox-prev');
            btnNext = box.querySelector('.lightbox-next');
            btnClose = box.querySelector('.lightbox-close');

            btnPrev.addEventListener('click', function () { show(index - 1); });
            btnNext.addEventListener('click', function () { show(index + 1); });
            btnClose.addEventListener('click', close);
            // Click on the dark backdrop (not the photo or a button) closes.
            box.addEventListener('click', function (e) {
                if (e.target === box) { close(); }
            });
            // On document, so keys still work after a click on the photo
            // itself moved focus off the buttons.
            document.addEventListener('keydown', function (e) {
                if (box && !box.hidden) { onKey(e); }
            });
        };

        var show = function (i) {
            var n = items.length;
            index = (i + n) % n;
            var a = items[index];
            img.src = a.getAttribute('href');
            img.alt = a.getAttribute('data-alt') || '';
            caption.textContent = '';
            var text = a.getAttribute('data-caption');
            var date = a.getAttribute('data-date');
            if (text) { caption.appendChild(document.createTextNode(text)); }
            if (date) {
                var d = document.createElement('span');
                d.className = 'lightbox-date';
                d.textContent = date;
                caption.appendChild(d);
            }
            caption.hidden = !text && !date;
            counter.textContent = 'Photo ' + (index + 1) + ' of ' + n;
            btnPrev.hidden = btnNext.hidden = n < 2;
        };

        var focusables = function () {
            return Array.prototype.filter.call(box.querySelectorAll('button'), function (b) { return !b.hidden; });
        };

        var onKey = function (e) {
            if (e.key === 'Escape') { e.preventDefault(); close(); return; }
            if (e.key === 'ArrowLeft') { e.preventDefault(); show(index - 1); return; }
            if (e.key === 'ArrowRight') { e.preventDefault(); show(index + 1); return; }
            if (e.key === 'Tab') {
                // Focus trap: cycle between the viewer's buttons.
                var f = focusables();
                if (!f.length) { return; }
                var first = f[0], last = f[f.length - 1];
                if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
                else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
                else if (f.indexOf(document.activeElement) === -1) { e.preventDefault(); first.focus(); }
            }
        };

        var open = function (i, trigger) {
            if (!box) { build(); }
            opener = trigger || null;
            show(i);
            box.hidden = false;
            document.documentElement.classList.add('lightbox-open');
            document.body.classList.add('lightbox-open');
            btnClose.focus();
        };

        function close() {
            if (!box || box.hidden) { return; }
            box.hidden = true;
            img.removeAttribute('src');
            document.documentElement.classList.remove('lightbox-open');
            document.body.classList.remove('lightbox-open');
            if (opener) { opener.focus(); }
        }

        items.forEach(function (a, i) {
            a.addEventListener('click', function (e) {
                if (e.metaKey || e.ctrlKey || e.shiftKey || e.button === 1) { return; } // new tab: let it be
                e.preventDefault();
                open(i, a);
            });
        });
    }

    /* ================= YouTube facade ================= */
    document.querySelectorAll('[data-youtube-id]').forEach(function (link) {
        link.addEventListener('click', function (e) {
            var id = link.getAttribute('data-youtube-id') || '';
            if (!/^[A-Za-z0-9_-]{11}$/.test(id)) { return; } // fall back to opening YouTube
            e.preventDefault();
            var frame = link.closest('[data-youtube-facade]');
            var iframe = document.createElement('iframe');
            iframe.src = 'https://www.youtube.com/embed/' + id + '?autoplay=1&rel=0';
            iframe.title = link.getAttribute('data-title') || 'YouTube video';
            iframe.setAttribute('allow', 'accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; fullscreen');
            iframe.setAttribute('allowfullscreen', '');
            iframe.setAttribute('referrerpolicy', 'strict-origin-when-cross-origin');
            frame.innerHTML = '';
            frame.appendChild(iframe);
            iframe.focus();
        });
    });
})();
