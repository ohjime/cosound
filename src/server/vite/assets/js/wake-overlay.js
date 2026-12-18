// Start the request immediately, but keep the sleeping card through the
// entrance. The incoming controls get one entrance during the long exit.
const COVER_MS = 260;
const EXIT_MS = 1080;

export function showWakeOverlay(overlay) {
    const motion = !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const root = overlay.parentElement;
    const placeholders = root.querySelectorAll('[data-sleep-mark]').length;
    overlay.dataset.preparing = '';
    overlay.hidden = false;
    const entrance = motion && overlay.animate([{ opacity: 0 }, { opacity: 1 }], {
        duration: COVER_MS, easing: 'ease-out',
    });
    const covered = entrance ? entrance.finished.catch(() => {}) : Promise.resolve();
    const minimum = new Promise(resolve => setTimeout(resolve, 880));

    return {
        covered,
        // HTMX owns the Vote swap. Add only the unelapsed part of the
        // entrance to a fast response, keeping its normal swap lifecycle.
        get swapDelay() {
            return entrance ? Math.max(0, Math.ceil(COVER_MS - entrance.currentTime)) : 0;
        },
        async finish(onReveal) {
            await Promise.all([covered, minimum]);
            if (motion && overlay.isConnected) {
                // For a slow response the deck and its measured dock can
                // still be mounting on the same tick as the response.
                await window.Alpine.nextTick();
                revealIndicators(root, placeholders, 135);
                onReveal?.();
                delete overlay.dataset.preparing;
                // Clear the spinner and its text before the fader comes into
                // view, letting the darker backdrop lift more gradually.
                const opacity = [{ opacity: 1 }, { opacity: 0 }];
                const status = overlay.firstElementChild.animate(opacity, {
                    duration: 480, easing: 'ease-in-out', fill: 'forwards',
                });
                const fade = overlay.animate(opacity, {
                    duration: EXIT_MS, easing: 'cubic-bezier(.36,0,.52,1)', fill: 'forwards',
                });
                // A tab swap can cancel the effect during its last frames.
                await fade.finished.catch(() => {});
                overlay.hidden = true;
                status.cancel();
                fade.cancel();
            } else {
                overlay.hidden = true;
                delete overlay.dataset.preparing;
            }
        },
    };
}

// Pop the labels without shrinking their backgrounds or hit targets.
// The mix still owns the number of slots and their gain-dependent opacity.
export function revealIndicators(root, previousCount, delay = 0) {
    if (!root?.isConnected || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const dock = root.querySelector('[data-layer-dock]');
    if (!dock) return;
    const labels = dock.querySelectorAll('[data-layer-label]');
    if (!labels.length) return;
    const stagger = 75;
    // The dock clips its contents. Let it grow beyond the reserved spaces
    // as the extra buttons arrive, leaving each button at its native width.
    if (previousCount > 0 && previousCount < labels.length) {
        const duration = 180 + (labels.length - previousCount - 1) * stagger;
        const start = delay + (previousCount - 1) * stagger;
        dock.animate([
            { maxWidth: previousCount * labels[0].parentElement.offsetWidth + 'px' },
            { maxWidth: dock.offsetWidth + 'px' },
        ], { duration, delay: start, easing: 'ease-out', fill: 'backwards' });
        // Seven numbers and the add button still belong at the left. Only
        // move a full row once its last number has entered.
        if (dock.dataset.centered === 'true') {
            dock.animate([{ left: '16px' }, {}], {
                duration: 300, delay: start + duration, easing: 'ease-in-out', fill: 'backwards',
            });
        }
    }
    labels.forEach((label, index) => label.animate([
        { transform: 'scale(.25)', opacity: 0 },
        { transform: 'scale(1.24)', opacity: 1, offset: .58 },
        { transform: 'scale(1)', opacity: 1 },
    ], { duration: 350, delay: delay + index * stagger, easing: 'ease-out', fill: 'backwards' }));
}
