export function profileModalLayout() {
    let dialog, observer, viewport, update;

    return {
        init() {
            const panel = this.$el;
            dialog = panel.closest('dialog');
            if (!dialog) return;

            viewport = window.visualViewport;
            update = () => {
                const height = Math.min(viewport?.height ?? window.innerHeight, window.innerHeight);
                dialog.style.setProperty('--profile-viewport-height', `${height}px`);
                dialog.style.setProperty('--profile-viewport-top', `${viewport?.offsetTop ?? 0}px`);
                // Keep the content width the same in both modes so switching cannot change the fit test.
                dialog.classList.toggle('profile-sheet', panel.offsetHeight + 32 > height);
            };
            dialog.setAttribute('aria-labelledby', 'profile-modal-title');
            dialog.addEventListener('close', this.resetScroll);
            observer = new ResizeObserver(update);
            observer.observe(panel);
            window.addEventListener('resize', update);
            viewport?.addEventListener('resize', update);
            viewport?.addEventListener('scroll', update);
            update();
        },
        resetScroll(event) {
            const box = event.currentTarget.querySelector('.modal-box');
            if (box) box.scrollTop = 0;
        },
        destroy() {
            if (!dialog) return;
            observer.disconnect();
            window.removeEventListener('resize', update);
            viewport?.removeEventListener('resize', update);
            viewport?.removeEventListener('scroll', update);
            dialog.removeEventListener('close', this.resetScroll);
            // HTMX can remove the previous panel and insert a new one in the same swap.
            if (dialog.querySelector('[data-profile-panel]')) return;
            dialog.classList.remove('profile-sheet');
            dialog.style.removeProperty('--profile-viewport-height');
            dialog.style.removeProperty('--profile-viewport-top');
            dialog.removeAttribute('aria-labelledby');
        },
    };
}
