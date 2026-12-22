import { revealIndicators, showWakeOverlay } from './wake-overlay.js';

// Read only while the listener is here. Back off after failed reads.
export function followNextMix(url, receive, doc = document, initialDelay = 0, continuous = false) {
    const controller = new AbortController();
    const { signal } = controller;
    let timer, inFlight = false, interval = 5000;

    function stop() {
        clearTimeout(timer);
        controller.abort();
    }

    async function check() {
        clearTimeout(timer);
        if (signal.aborted || doc.hidden || inFlight) return;
        inFlight = true;
        try {
            const response = await fetch(url, {
                mode: 'same-origin', cache: 'no-store', redirect: 'error',
                signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]),
            });
            if (response.status === 404) return stop();
            const data = response.ok && await response.json();
            if (!signal.aborted && !doc.hidden && Array.isArray(data?.layers)) {
                if (await receive(data)) return stop();
                if (continuous) interval = 5000;
            }
        } catch {
            // A lost refresh never resubmits the vote or resets its cooldown.
        } finally {
            inFlight = false;
        }
        if (!signal.aborted && !doc.hidden) {
            timer = setTimeout(check, interval);
            interval = Math.min(15000, interval + 5000);
        }
    }

    doc.addEventListener('visibilitychange', check, { signal });
    if (initialDelay) timer = setTimeout(check, initialDelay);
    else check();
    return stop;
}

/** Metadata for the venue's current prediction, scoped to this card. */
export function voteDisplay(initialLayers = [], initialSleeping = false) {
    let root, wake, stopFollowing, refreshAfterWake;
    return {
        layers: initialLayers.map((layer) => ({ ...layer })),
        currentIndex: 0,
        title: "",
        pleasant: null,
        showVoteHint: false,
        voteHintTimer: null,
        playerSleeping: Boolean(initialSleeping),
        waking: false,
        activationError: "",
        voteError: "",
        voteSubmitting: false,
        secondsLeft: 0,
        timer: null,
        deadline: 0,

        init() {
            root = this.$el;
            const payload = this.$el?.querySelector("[data-vote-layers] script");
            if (payload) {
                try {
                    const layers = JSON.parse(payload.textContent);
                    this.layers = Array.isArray(layers) ? layers : [];
                } catch {
                    this.layers = [];
                }
            }
            this.title = this.$el?.dataset.postTitle || "";
            this.playerSleeping = this.$el?.dataset.playerSleeping === "true";
            this.secondsLeft = Number(this.$el?.dataset.throttleSecondsLeft) || 0;
            this.startCooldown(this.secondsLeft);
            this.followRoom(5000);
        },

        followRoom(delay = 0) {
            stopFollowing?.();
            if (!root?.dataset.layersUrl) return;
            stopFollowing = followNextMix(root.dataset.layersUrl, async data => {
                // Don't replace the card mid-submission or during its wake animation.
                if (this.voteSubmitting || this.waking) return false;
                const sleeping = Boolean(data.sleeping);
                const disabled = Boolean(root.querySelector("[data-wake-disabled]"));
                if (sleeping !== this.playerSleeping ||
                    (sleeping && Boolean(data.wake_disabled) !== disabled)) {
                    return this.reloadForActivation();
                }
                if (!sleeping) this.applyMix(data);
                return false;
            }, document, delay, true);
        },

        destroy() {
            stopFollowing?.();
            if (this.timer) clearInterval(this.timer);
            this.clearVoteHint();
        },

        get carouselSlides() {
            if (this.playerSleeping) return [];
            const soundSlides = this.layers.map((layer, index) => ({
                ...layer,
                kind: "layer",
                key: `layer:${layer.sound_id}`,
                indicatorLabel: String(index + 1),
                ariaLabel: `Show sound layer ${index + 1}`,
            }));
            return soundSlides;
        },
        get currentSlide() { return this.carouselSlides[this.currentIndex] ?? null; },
        get currentLayer() { return this.currentSlide?.kind === "layer" ? this.currentSlide : null; },
        get isEmpty() { return this.layers.length === 0; },
        get hasVoteChoice() { return this.pleasant === 0 || this.pleasant === 1; },
        get voteTone() { return this.pleasant === 1 ? "like" : this.pleasant === 0 ? "dislike" : "neutral"; },
        get submissionPayload() { return JSON.stringify({ pleasant: this.pleasant }); },
        get minutes() { return Math.floor(this.secondsLeft / 60); },
        get seconds() { return this.secondsLeft % 60; },
        get isFirst() { return this.currentIndex === 0; },
        get isLast() { return this.currentIndex >= this.carouselSlides.length - 1; },
        layerIndicatorOpacity(slide) {
            const gain = Math.max(0, Math.min(1, Number(slide.sound_gain) || 0));
            return 0.5 + gain * 0.5;
        },

        startCooldown(seconds) {
            if (this.timer) clearInterval(this.timer);
            this.timer = null;
            this.secondsLeft = Math.max(0, Math.ceil(Number(seconds) || 0));
            this.deadline = Date.now() + this.secondsLeft * 1000;
            if (this.secondsLeft) this.timer = setInterval(() => this.tickCooldown(), 250);
        },

        tickCooldown() {
            this.secondsLeft = Math.max(0, Math.ceil((this.deadline - Date.now()) / 1000));
            if (this.secondsLeft) return;
            clearInterval(this.timer);
            this.timer = null;
        },

        handleVoteSuccess(detail) {
            this.voteError = "";
            this.pleasant = null;
            this.clearVoteHint();
            this.startCooldown(detail?.seconds_left);
            this.followRoom();
        },

        applyMix({ sleeping, layers }) {
            if (sleeping) return this.reloadForActivation();
            const previous = this.layers;
            if (layers.length === previous.length && layers.every((layer, i) =>
                Object.keys(layer).every(key => layer[key] === previous[i][key]) &&
                Object.keys(previous[i]).length === Object.keys(layer).length
            )) return false;

            // Show the new sound first. For gain-only updates preserve the
            // listener's selection and keep the artwork aligned with it.
            const current = this.currentLayer?.sound_id;
            const added = layers.findIndex(next => !previous.some(old => old.sound_id === next.sound_id));
            const index = added >= 0 ? added : Math.max(0, layers.findIndex(layer => layer.sound_id === current));
            this.layers = layers.map(layer => ({ ...layer }));
            this.currentIndex = index;
            this.$nextTick?.(() => {
                this.select(index);
                revealIndicators(root, previous.length);
            });
            return true;
        },

        setVoteChoice(value, button) {
            if (!this.voteSubmitting && !this.playerSleeping && !this.secondsLeft && (value === 0 || value === 1)) {
                this.pleasant = value;
                this.clearVoteHint();
                if (button?.animate && !globalThis.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
                    button.getAnimations().forEach((animation) => animation.cancel());
                    button.animate(
                        [{ scale: "0.91" }, { scale: "1.10", offset: 0.45 }, { scale: "1" }],
                        { duration: 220, easing: "ease-out" },
                    );
                }
            }
        },

        beginVoteSubmission() {
            this.voteError = "";
            this.voteSubmitting = true;
        },

        finishVoteSubmission(successful) {
            this.voteSubmitting = false;
            if (!successful) this.voteError = "Couldn’t confirm your vote. Please try again.";
        },

        requestVote() {
            if (this.voteSubmitting || this.playerSleeping || this.secondsLeft) return false;
            if (this.hasVoteChoice) return true;
            this.clearVoteHint();
            this.showVoteHint = true;
            this.voteHintTimer = setTimeout(() => this.clearVoteHint(), 1900);
            return false;
        },

        clearVoteHint() {
            clearTimeout(this.voteHintTimer);
            this.voteHintTimer = null;
            this.showVoteHint = false;
        },

        beginActivation() {
            this.activationError = "";
            this.waking = true;
            root.querySelector('#deck').inert = true;
            wake = showWakeOverlay(root.querySelector("[data-wake-overlay]"));
        },

        beforeActivationSwap(detail) {
            if (wake?.swapDelay && detail.target === root.querySelector('#deck') && detail.swapOverride === 'innerHTML') {
                detail.swapOverride += ` swap:${wake.swapDelay}ms`;
            }
        },

        async finishActivation(successful) {
            if (!wake) return;
            const current = wake;
            wake = null;
            await current.finish();
            if (!root.isConnected) return;
            this.waking = false;
            root.querySelector('#deck').inert = false;
            if (refreshAfterWake) this.reloadForActivation();
            if (!successful) this.activationError = "Couldn’t confirm activation. Please try again.";
        },

        handlePlayerActivated(detail) {
            this.layers = Array.isArray(detail?.layers) ? detail.layers.map(layer => ({ ...layer })) : [];
            this.playerSleeping = false;
            this.activationError = "";
            this.currentIndex = 0;
            this.pleasant = null;
            this.clearVoteHint();
            this.startCooldown(detail?.seconds_left);
            // Stale live submissions reuse the carousel already on screen.
            if (!this.waking) this.$nextTick?.(() => this.select(0));
        },

        handleActivationUnavailable(detail) {
            if (!this.playerSleeping || detail?.disabled) {
                // A manager can take control while a listener still has an
                // older Wake up button. Finish its overlay before replacing it.
                if (this.waking) refreshAfterWake = true;
                else this.reloadForActivation();
                return;
            }
            this.activationError = detail?.message || "This room has no sounds available yet.";
        },

        handleVoteAuthUnavailable(detail) {
            this.voteError = detail?.message || "Could not vote anonymously. Please try again.";
        },

        async reloadForActivation() {
            // A failed swap leaves the original card mounted. Keep the
            // visible-page checks running until its replacement takes over.
            if (!root.isConnected) return true;
            try {
                await window.htmx.ajax("GET", root.dataset.cardUrl, { target: root, swap: "outerHTML" });
            } catch {
                return false;
            }
            return !root.isConnected;
        },

        handleThrottle(seconds) {
            this.startCooldown(seconds ?? 60);
        },

        select(index) {
            this.currentIndex = Math.max(0, Math.min(this.carouselSlides.length - 1, index));
            const carousel = this.$refs?.carousel;
            const item = carousel?.querySelectorAll("[data-vote-layer]")[this.currentIndex];
            if (item) carousel.scrollTo({ left: item.offsetLeft, behavior: "instant" });
        },

        move(delta) { this.select(this.currentIndex + delta); },

        updateActive() {
            const carousel = this.$refs?.carousel;
            if (!carousel) return;
            const items = carousel.querySelectorAll("[data-vote-layer]");
            let distance = Infinity;
            for (let index = 0; index < items.length; index += 1) {
                const candidate = Math.abs(items[index].offsetLeft - carousel.scrollLeft);
                if (candidate < distance) {
                    distance = candidate;
                    this.currentIndex = index;
                }
            }
        },

        onLayerSaved(detail) {
            if (!detail || typeof detail.saved !== "boolean") return;
            for (const layer of this.layers) {
                if (String(layer.sound_id) === String(detail.soundId)) layer.saved = detail.saved;
            }
        },

        savePayload() {
            return JSON.stringify({
                title: this.title,
                layers: JSON.stringify(this.layers.map(({ sound_id, sound_gain }) => ({ sound_id, sound_gain }))),
            });
        },
    };
}
