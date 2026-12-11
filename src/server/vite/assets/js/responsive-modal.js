const COMPACT_HEIGHT = 560;

export function showResponsiveModal(dialog, win = window) {
    if (!dialog || dialog.open) return;
    const box = dialog.querySelector(':scope > .modal-box');
    if (!box) return dialog.showModal();

    const viewport = win.visualViewport;
    const update = () => {
        const height = Math.min(viewport?.height ?? win.innerHeight, win.innerHeight);
        const offset = viewport?.offsetTop ?? 0;
        // Measure at its centered width on open; DaisyUI handles bottom placement and shape.
        dialog.style.setProperty('--dialog-viewport-height', `${height}px`);
        dialog.style.setProperty('--dialog-viewport-top', `${offset}px`);
        const profile = box.querySelector('[data-profile-panel]');
        const contentHeight = profile?.offsetHeight ?? box.scrollHeight;
        dialog.classList.toggle('modal-bottom', height <= COMPACT_HEIGHT || contentHeight + 32 > height);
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
