// Admin account add/edit: "Generate a strong password" button.
// Any [data-generate-password] button fills the fields named by its
// data-password-target / data-confirm-target ids and un-hides the element
// named by data-note-target. No-op when the button isn't on the page.
(function () {
    const CHARS = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789!@#$%';

    function generate(length) {
        const array = new Uint32Array(length);
        window.crypto.getRandomValues(array);
        return Array.from(array, n => CHARS[n % CHARS.length]).join('');
    }

    document.querySelectorAll('[data-generate-password]').forEach(btn => {
        btn.addEventListener('click', () => {
            const passwordField = document.getElementById(btn.dataset.passwordTarget || 'newPasswordField');
            const confirmField = document.getElementById(btn.dataset.confirmTarget || 'confirmPasswordField');
            const note = document.getElementById(btn.dataset.noteTarget || 'generatedPasswordNote');
            if (!passwordField) return;
            const password = generate(14);
            [passwordField, confirmField].forEach(f => {
                if (!f) return;
                f.type = 'text';
                f.value = password;
            });
            if (note) note.hidden = false;
            passwordField.select();
        });
    });
})();
