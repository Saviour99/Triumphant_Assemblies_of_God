// Admin newsletter pages: the email preview panel (Desktop/Mobile width,
// Light/Dark simulation, live updates on the compose page), and
// one-click-only submit buttons. The server enforces send-once on its own
// (conditional status UPDATE); disabling the button just avoids confusion.

(function () {
    // ---- Email preview panel (compose + review pages) -------------------
    // The email lives in a sandboxed iframe (no scripts, opaque origin), so
    // everything here works on the srcdoc string, never inside the frame.
    const DARK_QUERY = '@media (prefers-color-scheme: dark)';
    const SNIPPET_MAX = 140;

    // Light/Dark: rewrite the email's own dark-mode media query so it always
    // applies (dark) or never applies (light), whatever the OS setting is.
    // That's how Apple Mail / iOS Mail / Outlook.com show it to a reader.
    function withScheme(html, scheme) {
        const target = scheme === 'dark' ? '@media all' : '@media not all';
        return html.split(DARK_QUERY).join(target);
    }

    function snippetOf(text) {
        const flat = (text || '').replace(/\*\*/g, '').replace(/\s+/g, ' ').trim();
        if (flat.length <= SNIPPET_MAX) return flat;
        const cut = flat.slice(0, SNIPPET_MAX);
        const space = cut.lastIndexOf(' ');
        return (space > 0 ? cut.slice(0, space) : cut) + '...';
    }

    function setupPanel(panel) {
        const frame = panel.querySelector('iframe');
        const stage = panel.querySelector('[data-pv-stage]');
        const controls = panel.querySelector('[data-pv-controls]');
        if (!frame || !stage) return null;

        let rawHtml = frame.getAttribute('srcdoc') || '';
        let scheme = 'light';

        const device = panel.querySelector('.nl-device');
        const box = panel.querySelector('.nl-device-box');
        const paint = () => { frame.srcdoc = withScheme(rawHtml, scheme); };

        // Desktop emulates a roomy inbox window, so the email sits at its
        // real 600px width inside it and its own narrow-screen rules stay
        // off; Mobile is a 375px phone, where those rules take over.
        // Either way the frame is scaled down to fit the panel.
        function layout() {
            if (!device || !box) return;
            const target = stage.dataset.width === 'mobile' ? 375 : 760;
            const cs = getComputedStyle(stage);
            const avail = stage.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
            const scale = Math.min(1, avail / target);
            const visible = Math.max(420, Math.min(780, window.innerHeight - 260));
            device.style.width = target + 'px';
            device.style.height = Math.round(visible / scale) + 'px';
            device.style.transform = scale < 1 ? 'scale(' + scale.toFixed(4) + ')' : '';
            box.style.width = Math.round(target * scale) + 'px';
            box.style.height = Math.round(visible) + 'px';
            stage.classList.add('is-measured');
        }
        layout();
        if (window.ResizeObserver) new ResizeObserver(layout).observe(stage);
        else window.addEventListener('resize', layout);

        function press(attr, value) {
            panel.querySelectorAll('[' + attr + ']').forEach(btn => {
                btn.setAttribute('aria-pressed', String(btn.getAttribute(attr) === value));
            });
        }

        if (controls) {
            controls.hidden = false;
            controls.addEventListener('click', (e) => {
                const btn = e.target.closest('button');
                if (!btn) return;
                if (btn.dataset.pvWidth) {
                    stage.dataset.width = btn.dataset.pvWidth;
                    press('data-pv-width', btn.dataset.pvWidth);
                    layout();
                } else if (btn.dataset.pvScheme) {
                    scheme = btn.dataset.pvScheme;
                    stage.dataset.scheme = scheme;
                    press('data-pv-scheme', scheme);
                    paint();
                }
            });
        }
        paint();

        return {
            setHtml(html) { rawHtml = html; paint(); },
            setBusy(busy) {
                stage.classList.toggle('is-loading', busy);
                stage.setAttribute('aria-busy', String(busy));
            },
        };
    }

    const panel = document.querySelector('[data-email-preview]');
    const preview = panel ? setupPanel(panel) : null;

    // ---- Live updates while typing (compose page only) -------------------
    const form = document.getElementById('newsletterForm');
    const state = document.getElementById('previewState');

    if (form && preview && window.fetch && window.FormData) {
        // JS is on: the preview follows typing, so the manual button is noise.
        form.querySelectorAll('.nl-nojs-preview').forEach(b => { b.hidden = true; });

        const url = form.dataset.previewUrl;
        const subjectOut = panel.querySelector('[data-pv-subject]');
        const snippetOut = panel.querySelector('[data-pv-snippet]');
        const field = (name) => form.elements.namedItem(name);
        let timer = null;
        let inFlight = null;
        let seq = 0;

        const setState = (text) => { if (state) state.textContent = text; };

        // The inbox header copies the fields straight away (as text, never HTML).
        function syncHeader() {
            const subject = (field('subject') && field('subject').value.trim()) || '';
            const pre = (field('preview_text') && field('preview_text').value.trim()) || '';
            const body = (field('body_text') && field('body_text').value) || '';
            if (subjectOut) subjectOut.textContent = subject || subjectOut.dataset.empty || '';
            if (snippetOut) snippetOut.textContent = pre || snippetOf(body);
        }

        async function refresh() {
            const mine = ++seq;
            if (inFlight) inFlight.abort();
            inFlight = new AbortController();
            setState('Updating');
            preview.setBusy(true);
            try {
                // FormData carries the form's csrf_token field.
                const res = await fetch(url, {
                    method: 'POST',
                    body: new FormData(form),
                    credentials: 'same-origin',
                    signal: inFlight.signal,
                    headers: { 'X-Requested-With': 'fetch' },
                });
                if (mine !== seq) return;
                if (res.redirected || !res.ok) {
                    setState(res.status === 429 ? 'Preview paused: typing too fast' : 'Preview unavailable. Are you still signed in?');
                    return;
                }
                preview.setHtml(await res.text());
                setState('Up to date');
            } catch (err) {
                if (err.name !== 'AbortError' && mine === seq) setState('Preview unavailable');
            } finally {
                if (mine === seq) preview.setBusy(false);
            }
        }

        form.addEventListener('input', () => {
            syncHeader();
            clearTimeout(timer);
            setState('Editing');
            timer = setTimeout(refresh, 600);
        });
    }

    document.querySelectorAll('button[data-once]').forEach(btn => {
        const owner = btn.form;
        if (!owner) return;
        owner.addEventListener('submit', (e) => {
            if (btn.dataset.sent) { e.preventDefault(); return; }
            btn.dataset.sent = '1';
            // Disable after the submit is dispatched so the value still posts.
            setTimeout(() => {
                btn.disabled = true;
                btn.setAttribute('aria-busy', 'true');
            }, 0);
        });
    });
})();
