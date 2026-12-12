/** Metadata for the venue's current prediction, scoped to this card. */
export function voteDisplay(initialLayers = [], initialSleeping = false) {
    return {
        layers: initialLayers.map((layer) => ({ ...layer })),
        currentIndex: 0,
        title: "",
        pleasant: null,
        showVoteHint: false,
        voteHintTimer: null,
        playerSleeping: Boolean(initialSleeping),
        activationMode: Boolean(initialSleeping),
        renderedActivationCard: Boolean(initialSleeping),
        activationComplete: false,
        activationError: "",
        voteError: "",
        voteSubmitting: false,
        secondsLeft: 0,
        timer: null,
        deadline: 0,

        init() {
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
            this.activationMode = this.playerSleeping;
            this.renderedActivationCard = this.activationMode;
            this.secondsLeft = Number(this.$el?.dataset.throttleSecondsLeft) || 0;
            this.startCooldown(this.secondsLeft);
        },

        destroy() {
            if (this.timer) clearInterval(this.timer);
            this.clearVoteHint();
        },

        get carouselSlides() {
            if (this.activationMode) return [];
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

        handlePlayerActivated(detail) {
            if (Array.isArray(detail?.layers)) {
                this.layers = detail.layers.map((layer) => ({ ...layer }));
            }
            this.playerSleeping = false;
            // A scheduler can put the room to sleep after an active card was
            // rendered but before its vote is submitted. The backend wakes it
            // instead of recording that stale vote. Keep that already-rendered
            // card in normal mode so its carousel can display the fresh layer;
            // only the dedicated activation card owns the confirmation view.
            this.activationMode = this.renderedActivationCard;
            this.activationComplete = this.renderedActivationCard;
            this.activationError = "";
            this.currentIndex = Math.min(
                this.currentIndex,
                Math.max(0, this.carouselSlides.length - 1),
            );
            this.startCooldown(0);
        },

        handleActivationUnavailable(detail) {
            if (!this.renderedActivationCard) {
                this.reloadForActivation();
                return;
            }
            this.activationMode = true;
            this.activationComplete = false;
            this.activationError = detail?.message || "This room has no sounds available yet.";
        },

        handleVoteAuthUnavailable(detail) {
            this.voteError = detail?.message || "Could not vote anonymously. Please try again.";
        },

        reloadForActivation() {
            globalThis.location?.reload?.();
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
