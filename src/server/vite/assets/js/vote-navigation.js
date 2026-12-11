// Leave native links usable without JS and for modified clicks. For the ordinary
// click, adopt only the home body and logo overlay, never the animated logo node.
export function installVoteNavigation(doc = document, win = window, htmx = win.htmx) {
    let navigating = false;
    let softHome = false;
    const root = doc.documentElement;
    const delay = (ms) => new Promise((resolve) => win.setTimeout(resolve, ms));

    win.addEventListener('popstate', () => {
        if (softHome) win.location.reload();
    });
    win.addEventListener('pageshow', (event) => {
        navigating = false;
        root.classList.remove('vote-leaving');
        if (event.persisted && softHome && win.location.href !== softHome) {
            win.location.reload();
        }
    });

    doc.addEventListener('click', async (event) => {
        const link = event.target.closest?.('a[data-vote-navigation]');
        if (!link || !htmx || event.defaultPrevented || event.button !== 0 ||
            event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;

        const header = doc.querySelector('#vote-header');
        const overlay = header?.querySelector('[data-core-logo-overlay]');
        const stage = doc.querySelector('[data-vote-stage]');
        const status = doc.querySelector('[data-vote-navigation-status]');
        if (!overlay || !stage || !status) return;

        event.preventDefault();
        if (navigating) return;
        navigating = true;
        root.classList.add('vote-leaving');
        const reduceMotion = win.matchMedia('(prefers-reduced-motion: reduce)').matches;
        const spinner = reduceMotion ? null : win.setTimeout(() => {
            stage.hidden = true;
            status.hidden = false;
        }, 180);

        try {
            const [home] = await Promise.all([
                win.fetch(link.dataset.voteNavigation, {
                    headers: { 'HX-Request': 'true' },
                    signal: win.AbortSignal.timeout(8000),
                }).then(async (response) => {
                    if (!response.ok) throw new Error('Home was unavailable');
                    return new win.DOMParser().parseFromString(await response.text(), 'text/html');
                }),
                delay(reduceMotion ? 0 : 1000),
            ]);
            const intro = home.querySelector('[data-home-intro]');
            const body = home.querySelector('[data-home-stage]');
            const homeOverlay = home.querySelector('#core-header [data-core-logo-overlay]');
            if (!intro || !body || !homeOverlay) throw new Error('Home content was missing');
            if (!reduceMotion) {
                status.classList.add('htmx-swapping');
                await delay(300);
            }

            homeOverlay.querySelector('[data-core-avatar-pop]')?.classList.add(
                'motion-safe:motion-preset-pop', 'motion-duration-300', 'motion-delay-700'
            );

            // Keep the middle grid track and the logo itself in place. Only the
            // auth overlay and the content below the header are replaced.
            win.history.pushState(null, '', link.href);
            softHome = win.location.href;
            header.id = 'core-header';
            const nav = header.querySelector('[role=navigation]');
            nav?.removeAttribute('role');
            nav?.removeAttribute('aria-label');
            header.querySelectorAll('[data-vote-header-action], [data-vote-welcome]')
                .forEach((el) => htmx.swap(el, '', { swapStyle: 'delete' }));
            doc.querySelector('#vote-help')?.remove();
            htmx.swap(overlay, homeOverlay.innerHTML, { swapStyle: 'innerHTML' });
            stage.removeAttribute('data-vote-stage');
            stage.className = `w-full ${intro.dataset.homeIntro}`;
            htmx.swap(stage, body.outerHTML, { swapStyle: 'innerHTML' });
            doc.title = 'Home | Cosound';
            win.scrollTo(0, 0);
            const tab = stage.querySelector('#home-tab-about');
            tab?.focus({ preventScroll: true });
        } catch {
            // If partial navigation fails, the same link still works normally.
            win.location.assign(link.href);
        } finally {
            win.clearTimeout(spinner);
            stage.hidden = false;
            status.hidden = true;
            status.classList.remove('htmx-swapping');
            root.classList.remove('vote-leaving');
            navigating = false;
        }
    });
}
