// Section-permission checkbox grids (admin/_permissions.html macro).
// Works for every [data-perm-grid] on the page (zero, one or many).
// Each grid's "Select all" box per group mirrors its items; when the grid
// names a role <select> (data-role-select), Developer/Pastor tick and lock
// every box, and switching back to Admin restores the earlier ticks.
(function () {
    function initGrid(grid) {
        const groups = Array.from(grid.querySelectorAll('[data-perm-group]'));
        const note = grid.querySelector('[data-perm-full-note]');
        const roleSelect = grid.dataset.roleSelect ? document.getElementById(grid.dataset.roleSelect) : null;

        function syncGroup(group) {
            const items = Array.from(group.querySelectorAll('[data-perm-item]'));
            const all = group.querySelector('[data-perm-all]');
            if (!all) return;
            const checked = items.filter(i => i.checked).length;
            all.checked = items.length > 0 && checked === items.length;
            all.indeterminate = checked > 0 && checked < items.length;
        }

        groups.forEach(group => {
            const all = group.querySelector('[data-perm-all]');
            if (all) {
                all.addEventListener('change', () => {
                    group.querySelectorAll('[data-perm-item]').forEach(i => {
                        i.checked = all.checked;
                        i.dataset.wasChecked = i.checked ? '1' : '';
                    });
                    syncGroup(group);
                });
            }
            group.querySelectorAll('[data-perm-item]').forEach(i => {
                i.addEventListener('change', () => {
                    i.dataset.wasChecked = i.checked ? '1' : '';
                    syncGroup(group);
                });
            });
            syncGroup(group);
        });

        function applyRole() {
            const full = roleSelect.value === 'developer' || roleSelect.value === 'pastor';
            if (note) note.hidden = !full;
            grid.querySelectorAll('[data-perm-item]').forEach(i => {
                i.disabled = full;
                i.checked = full ? true : i.dataset.wasChecked === '1';
            });
            grid.querySelectorAll('[data-perm-all]').forEach(a => { a.disabled = full; });
            groups.forEach(syncGroup);
        }
        if (roleSelect) {
            roleSelect.addEventListener('change', applyRole);
            applyRole();
        }
    }

    document.querySelectorAll('[data-perm-grid]').forEach(initGrid);
})();
