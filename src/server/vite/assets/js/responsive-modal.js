const DIALOG_GUTTER = 32;

export function showResponsiveModal(dialog, win = window) {
    if (!dialog || dialog.open) return;
    const box = dialog.querySelector(':scope > .modal-box');
    if (!box) return dialog.showModal();

    const viewport = win.visualViewport;
    const update = () => {
        const height = Math.min(viewport?.height ?? win.innerHeight, win.innerHeight);
        const offset = viewport?.offsetTop ?? 0;
        dialog.style.setProperty('--dialog-viewport-height', `${height}px`);
        dialog.style.setProperty('--dialog-viewport-top', `${offset}px`);
        const profile = box.querySelector('[data-profile-panel]');
        if (profile) {
            // The profile observes its own content and keeps its inner width the same in both modes.
            dialog.classList.remove('modal-bottom');
            dialog.classList.toggle('profile-sheet', profile.offsetHeight + DIALOG_GUTTER > height);
        } else {
            // Use the overflowing content height, not the visible box height capped by CSS.
            dialog.classList.toggle('modal-bottom', box.scrollHeight + DIALOG_GUTTER > height);
        }
    };
    dialog.classList.remove('modal-bottom');
    update();
    dialog.showModal();
    win.addEventListener('resize', update);
    viewport?.addEventListener('resize', update);
    viewport?.addEventListener('scroll', update);
    dialog.addEventListener('close', () => {
        win.removeEventListener('resize', update);
        viewport?.removeEventListener('resize', update);
        viewport?.removeEventListener('scroll', update);
    }, { once: true });
}
