/* Password show/hide toggle, shared by every password field across the
 * public site and the admin dashboard.
 *
 * The project's CSP has no 'unsafe-inline' on script-src (see
 * tests/test_csp.py), so this is wired up generically here rather than
 * with an inline onclick on each button. Any password field's wrapper
 * just needs a <button data-password-toggle data-target="<input id>">
 * containing a single <i> icon; this script finds every one of them on
 * DOMContentLoaded and wires the click handler.
 */
(function () {
    'use strict';

    function wireToggle(button) {
        var targetId = button.getAttribute('data-target');
        if (!targetId) {
            return;
        }
        var input = document.getElementById(targetId);
        if (!input) {
            return;
        }
        var icon = button.querySelector('i');

        button.addEventListener('click', function () {
            var showing = input.type === 'text';
            input.type = showing ? 'password' : 'text';

            var nowShowing = !showing;
            button.setAttribute('aria-pressed', nowShowing ? 'true' : 'false');
            button.setAttribute('aria-label', nowShowing ? 'Hide password' : 'Show password');

            if (icon) {
                icon.classList.toggle('fa-eye', !nowShowing);
                icon.classList.toggle('fa-eye-slash', nowShowing);
            }
        });
    }

    function init() {
        var buttons = document.querySelectorAll('[data-password-toggle]');
        for (var i = 0; i < buttons.length; i++) {
            wireToggle(buttons[i]);
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
