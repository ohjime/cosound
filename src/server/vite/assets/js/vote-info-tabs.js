const FADE_OUT_MS = 85;
const LOADER_DELAY_MS = 140;

export function voteInfoTabs(initial = 'description', discussionId = '', win = window) {
    let switchTimer = null;
    let loaderTimer = null;

    return {
        active: initial,
        selected: initial,
        tabs: ['description', 'comments', 'about'],
        panelPhase: 'shown',
        fetching: false,
        votersLoaded: false,
        showLoader: false,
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
            if (!this.votersLoaded) this.showLoader = true;
            else loaderTimer = win.setTimeout(() => { this.showLoader = this.fetching; }, LOADER_DELAY_MS);
        },

        finishVoters(ok) {
            win.clearTimeout(loaderTimer);
            this.fetching = this.showLoader = false;
            this.failed = !ok;
            if (ok) this.votersLoaded = true;
        },

        destroy() {
            win.clearTimeout(switchTimer);
            win.clearTimeout(loaderTimer);
        },
    };
}
