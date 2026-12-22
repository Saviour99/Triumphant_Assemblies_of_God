/* Admin > Gallery: client-side helpers. The server re-checks everything
   (type by magic bytes, size, count); this only gives early feedback so an
   admin doesn't wait for a big upload just to be told it is too large. */
(function () {
    'use strict';

    function mb(bytes) {
        return (bytes / 1048576).toFixed(1).replace(/\.0$/, '') + ' MB';
    }

    /* ---- Photo batch: count, per-file size and request total ---- */
    var photoInput = document.querySelector('[data-gallery-files]');
    if (photoInput) {
        var summary = document.querySelector('[data-gallery-files-summary]');
        var form = photoInput.form;
        var submit = form ? form.querySelector('[data-gallery-submit]') : null;
        var maxFile = parseInt(photoInput.getAttribute('data-max-file'), 10) || 0;
        var maxTotal = parseInt(photoInput.getAttribute('data-max-total'), 10) || 0;
        var maxCount = parseInt(photoInput.getAttribute('data-max-count'), 10) || 0;
        // Leave room for the other form fields in the request.
        var budget = maxTotal ? maxTotal - 64 * 1024 : 0;

        var check = function () {
            var files = Array.prototype.slice.call(photoInput.files || []);
            var total = 0;
            var tooBig = [];
            files.forEach(function (f) {
                total += f.size;
                if (maxFile && f.size > maxFile) { tooBig.push(f.name); }
            });
            var problems = [];
            if (maxCount && files.length > maxCount) {
                problems.push('Choose ' + maxCount + ' photos or fewer at a time.');
            }
            if (tooBig.length) {
                problems.push('Over 8 MB: ' + tooBig.join(', ') + '.');
            }
            if (budget && total > budget) {
                problems.push('Together these are ' + mb(total) + ', more than one upload can carry (' +
                    mb(maxTotal) + '). Upload them in smaller batches.');
            }
            var msg = files.length
                ? files.length + ' photo' + (files.length === 1 ? '' : 's') + ' selected, ' + mb(total) + '.'
                : '';
            if (summary) {
                summary.textContent = problems.length ? problems.join(' ') : msg;
                summary.classList.toggle('is-problem', problems.length > 0);
            }
            photoInput.setCustomValidity(problems.join(' '));
            photoInput.classList.toggle('is-invalid', problems.length > 0);
            if (submit) { submit.disabled = problems.length > 0; }
        };
        photoInput.addEventListener('change', check);
        check();
    }

    /* ---- Video form: show the fields for the chosen source ---- */
    var radios = document.querySelectorAll('[data-gallery-source]');
    if (radios.length) {
        var panels = document.querySelectorAll('[data-source-panel]');
        var sync = function () {
            var chosen = 'youtube';
            radios.forEach(function (r) { if (r.checked) { chosen = r.value; } });
            panels.forEach(function (p) {
                p.hidden = p.getAttribute('data-source-panel') !== chosen;
            });
        };
        radios.forEach(function (r) { r.addEventListener('change', sync); });
        sync();
    }

    /* ---- Video file size ---- */
    var videoInput = document.querySelector('[data-gallery-video]');
    if (videoInput) {
        var vMax = parseInt(videoInput.getAttribute('data-max-file'), 10) || 0;
        videoInput.addEventListener('change', function () {
            var f = videoInput.files && videoInput.files[0];
            var problem = (f && vMax && f.size > vMax)
                ? 'This video is ' + mb(f.size) + '; the limit is ' + mb(vMax) +
                  '. For longer videos, upload to YouTube and add the link instead.'
                : '';
            videoInput.setCustomValidity(problem);
            videoInput.classList.toggle('is-invalid', !!problem);
            var help = document.getElementById(videoInput.id + '-help');
            if (help) {
                if (!help.hasAttribute('data-default')) { help.setAttribute('data-default', help.textContent); }
                help.textContent = problem || help.getAttribute('data-default');
                help.classList.toggle('is-problem', !!problem);
            }
            var btn = videoInput.form && videoInput.form.querySelector('button[type="submit"]');
            if (btn) { btn.disabled = !!problem; }
        });
    }
})();
