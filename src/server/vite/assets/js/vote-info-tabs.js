const FADE_OUT_MS = 85;
const LOADER_DELAY_MS = 140;
const MIN_SKELETON_MS = 260;

export function voteInfoTabs(initial = 'description', discussionId = '', win = window) {
    let switchTimer = null;
    let loaderTimer = null;
    let loaderShownAt = null;
    const now = () => win.performance.now();

    return {
        active: initial,
        selected: initial,
        tabs: ['description', 'comments', 'about'],
        panelPhase: 'shown',
        fetching: false,
        votersLoaded: false,
        showLoader: false,
        animateVoters: false,
        failed: false,

        init() {
            if (discussionId && win.location.hash === `#${discussionId}`) {
                this.selected = this.active = 'comments';
                this.$nextTick(() => {
                    this.refreshVoters();
                    win.document.getElementById(discussionId)?.scrollIntoView();
                });
            }
        },

        openTab(tab, focus = false) {
            this.selected = tab;
            if (focus) this.$nextTick(() => this.$refs[tab]?.focus());

            if (tab === this.active) {
                win.clearTimeout(switchTimer);
                switchTimer = null;
                this.panelPhase = 'shown';
                if (tab === 'comments') this.refreshVoters();
                return;
            }

            const commit = () => {
                switchTimer = null;
                this.active = this.selected;
                if (this.active === 'comments') this.refreshVoters();
                this.$nextTick(() => {
                    if (switchTimer === null) this.panelPhase = 'shown';
                });
            };

            if (win.matchMedia('(prefers-reduced-motion: reduce)').matches) {
                win.clearTimeout(switchTimer);
                commit();
            } else if (switchTimer === null) {
                // Let the current panel clear, then reveal only the latest selection.
                this.panelPhase = 'leaving';
                switchTimer = win.setTimeout(commit, FADE_OUT_MS);
            }
        },

        moveTab(direction) {
            const next = (this.tabs.indexOf(this.selected) + direction + this.tabs.length) % this.tabs.length;
            this.openTab(this.tabs[next], true);
        },

        refreshVoters() {
            if (this.$refs.voterList) win.htmx?.trigger(this.$refs.voterList, 'refresh-voters');
        },

        startVoters() {
            win.clearTimeout(loaderTimer);
            this.fetching = true;
            this.failed = false;
            if (this.showLoader) return;
            this.animateVoters = false;

            const show = () => {
                loaderShownAt = now();
                this.animateVoters = true;
                this.showLoader = true;
            };
            if (!this.votersLoaded) show();
            else loaderTimer = win.setTimeout(show, LOADER_DELAY_MS);
        },

        finishVoters(ok) {
            win.clearTimeout(loaderTimer);
            this.fetching = false;
            if (ok) this.votersLoaded = true;

            const reveal = () => {
                this.showLoader = false;
                loaderShownAt = null;
                this.failed = !ok;
            };
            const remaining = loaderShownAt === null ? 0 : MIN_SKELETON_MS - (now() - loaderShownAt);
            if (remaining > 0) loaderTimer = win.setTimeout(reveal, remaining);
            else reveal();
        },

        destroy() {
            win.clearTimeout(switchTimer);
            win.clearTimeout(loaderTimer);
        },
    };
}
