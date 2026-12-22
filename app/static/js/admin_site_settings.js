// Site settings: add/remove service-time rows. "Add a service" clones
// <template id="serviceRowTemplate">, replacing __i__ with the next free
// index; [data-remove-row] buttons remove their .service-row.
(function () {
    const rows = document.getElementById('serviceRows');
    const tpl = document.getElementById('serviceRowTemplate');
    const addBtn = document.getElementById('addServiceRow');
    if (!rows || !tpl || !addBtn) return;
    const max = parseInt(rows.dataset.max, 10) || 20;
    let next = 0;
    rows.querySelectorAll('[name^="service_times-"]').forEach((el) => {
        const m = el.name.match(/^service_times-(\d+)-/);
        if (m) next = Math.max(next, parseInt(m[1], 10) + 1);
    });
    function sync() { addBtn.disabled = rows.querySelectorAll('.service-row').length >= max; }
    addBtn.addEventListener('click', () => {
        if (rows.querySelectorAll('.service-row').length >= max) return;
        const html = tpl.innerHTML.replace(/__i__/g, String(next++));
        rows.insertAdjacentHTML('beforeend', html);
        const added = rows.lastElementChild;
        const first = added && added.querySelector('select, input');
        if (first) first.focus();
        sync();
    });
    rows.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-remove-row]');
        if (!btn) return;
        const row = btn.closest('.service-row');
        if (row) row.remove();
        addBtn.focus();
        sync();
    });
    sync();
})();
