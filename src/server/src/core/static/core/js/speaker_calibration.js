(() => {
    const RATE = 8000;
    const LENGTH = Math.round(0.065 * RATE);

    function findArrivals(recording, plan, walk = false) {
        const tone = Float64Array.from({length: LENGTH}, (_, i) => {
            const t = i / RATE;
            return Math.sin(2 * Math.PI * (800 * t + 800 / 0.065 * t * t))
                * (0.5 - 0.5 * Math.cos(2 * Math.PI * i / (LENGTH - 1)));
        });
        const energy = tone.reduce((sum, v) => sum + v * v, 0);
        const accumulated = new Float64Array(recording.length + 1);
        for (let i = 0; i < recording.length; i++) {
            accumulated[i + 1] = accumulated[i] + recording[i] ** 2;
        }
        const score = (position) => {
            let dot = 0;
            const e = accumulated[position + LENGTH] - accumulated[position];
            if (e < LENGTH * 0.0004 ** 2) return 0;
            for (let i = 0; i < LENGTH; i++) dot += recording[position + i] * tone[i];
            return Math.abs(dot) / Math.sqrt(e * energy);
        };
        const peaks = [];
        const stride = 4;
        for (let i = 0; i + LENGTH < recording.length; i += stride) {
            if (score(i) < 0.24) continue;
            // Collapse each cluster of reflections into one candidate chirp.
            const last = peaks.at(-1);
            if (last && i - last.first < (walk ? 0.012 : 0.16) * RATE) {
                const value = score(i);
                if (value > last.value) Object.assign(last, {at: i, value});
            } else {
                peaks.push({first: i, at: i, value: score(i)});
            }
        }
        let best = null;
        if (walk) {
            // A real burst is a train on one clock, not five independently
            // plausible sounds. Try each peak against each scheduled position,
            // so one missed chirp (even the first) cannot skew the result.
            const offsets = plan.map(p => p.when_ms * RATE / 1000);
            for (const peak of peaks) for (const offset of offsets) {
                const zero = peak.at - offset;
                const picked = offsets.map(target => peaks.reduce((match, candidate) => {
                    if (Math.abs(candidate.at - zero - target) > .005 * RATE) return match;
                    return !match || candidate.value > match.value ? candidate : match;
                }, null));
                const found = picked.filter(Boolean);
                if (found.length < 4) continue;
                const strength = found.reduce((sum, p) => sum + p.value, 0);
                if (!best || found.length > best.count || (found.length === best.count &&
                    (strength > best.strength * 1.25 ||
                     (strength >= best.strength * .8 && zero < best.zero)))) {
                    best = {picked, strength, zero, count: found.length};
                }
            }
        } else {
            for (const anchor of peaks) {
                const picked = [anchor];
                for (const pulse of plan.slice(1)) {
                    const expected = anchor.at + (pulse.when_ms - plan[0].when_ms) * RATE / 1000;
                    const candidates = peaks.filter(p => Math.abs(p.at - expected) <= 0.19 * RATE);
                    if (candidates.length !== 1) break;
                    picked.push(candidates[0]);
                }
                if (picked.length !== plan.length) continue;
                const strength = picked.reduce((sum, p) => sum + p.value, 0);
                if (!best || strength > best.strength) best = {picked, strength};
            }
        }
        if (!best) throw Error("Not all chirps were heard. Move the microphone closer, quiet the room, and retry.");
        const arrivals = best.picked.map(p => {
            if (!p) return null;
            let position = p.at;
            let value = p.value;
            for (let i = Math.max(0, p.at - stride); i <= p.at + stride && i + LENGTH < recording.length; i++) {
                const found = score(i);
                if (found > value) { position = i; value = found; }
            }
            return position * 1000 / RATE;
        });
        return arrivals;
    }

    function estimate(recording, plan) {
        const arrivals = findArrivals(recording, plan);
        const offsets = [];
        for (let i = 0; i < plan.length; i += 2) {
            const pairDelta = arrivals[i + 1] - arrivals[i] - (plan[i + 1].when_ms - plan[i].when_ms);
            offsets.push(plan[i].receiver === 0 ? pairDelta : -pairDelta);
        }
        offsets.sort((a, b) => a - b);
        const spread = offsets.at(-1) - offsets[0];
        const delta = (offsets[1] + offsets[2]) / 2;
        if (spread > 12 || Math.abs(delta) > 150) {
            throw Error("The chirps did not give a consistent offset. No delay was saved.");
        }
        return {delta, spread};
    }

    function walkArrivals(samples, windowMs, gaps) {
        const first = Math.max(0, Math.floor(windowMs * RATE / 1000));
        const last = Math.min(samples.length, first + 7 * RATE);
        const plan = gaps.map(when_ms => ({when_ms}));
        return findArrivals(samples.subarray(first, last), plan, true)
            .map(ms => ms === null ? null : ms + first * 1000 / RATE);
    }

    function capturedArrivals(chunks, nativeRate, zeroFrame, gaps) {
        const first = chunks[0]?.frame;
        if (!Number.isSafeInteger(first) || first < zeroFrame) throw Error("No microphone samples were captured.");
        let total = 0;
        for (const chunk of chunks) {
            if (chunk.frame !== first + total) throw Error("The microphone paused during this test.");
            total += chunk.samples.length;
        }
        const raw = new Float32Array(total);
        let write = 0;
        for (const {samples} of chunks) {
            raw.set(samples, write);
            write += samples.length;
        }
        const stride = nativeRate / RATE;
        const samples = Float32Array.from({length: Math.floor(raw.length / stride)}, (_, i) => {
            const at = i * stride;
            const lo = Math.floor(at);
            return raw[lo] * (1 - (at - lo)) + (raw[lo + 1] || 0) * (at - lo);
        });
        const plan = gaps.map(when_ms => ({when_ms}));
        const base = (first - zeroFrame) * 1000 / nativeRate;
        return findArrivals(samples, plan, true).map(ms => ms === null ? null : ms + base);
    }

    if (typeof module !== "undefined") module.exports = {estimate, walkArrivals, capturedArrivals, RATE};
    if (typeof document === "undefined") return;
    const panel = document.querySelector("[data-calibration-url]");
    if (!panel) return;
    const start = panel.querySelector("[data-calibration-start]");
    const stepButton = panel.querySelector("[data-calibration-step]");
    const cancel = panel.querySelector("[data-calibration-cancel]");
    const apply = panel.querySelector("[data-calibration-apply]");
    const status = panel.querySelector("[data-calibration-status]");
    const choices = panel.querySelector("[data-calibration-speakers]");
    const token = panel.closest("[data-room-layout]").querySelector("[name=csrfmiddlewaretoken]").value;
    const url = panel.dataset.calibrationUrl;
    let walk = null;
    let result = null;

    async function post(data) {
        const response = await fetch(url, {
            method: "POST", credentials: "same-origin", signal: AbortSignal.timeout(8000),
            headers: {"Content-Type": "application/json", "X-CSRFToken": token},
            body: JSON.stringify(data),
        });
        const payload = await response.json();
        if (!response.ok) throw Error(payload.error || "Calibration request failed.");
        return payload;
    }

    async function loadSpeakers() {
        const response = await fetch(url, {credentials: "same-origin"});
        if (!response.ok) throw Error("Could not load the room’s speakers.");
        const {speakers} = await response.json();
        const seen = new Set();
        choices.replaceChildren(...speakers.map(s => {
            const label = document.createElement("label");
            const box = document.createElement("input");
            box.type = "checkbox";
            box.value = s.id;
            const receiver = s.id.split(":")[0];
            box.checked = !seen.has(receiver);
            seen.add(receiver);
            box.dataset.name = s.name;
            label.append(box, " " + s.name);
            return label;
        }));
        start.disabled = speakers.length < 2;
        if (start.disabled) status.textContent = "At least two online speakers are needed.";
    }

    function cleanup(w) {
        if (!w) return;
        clearTimeout(w.timeout);
        w.cancelStop?.(Error("Calibration canceled."));
        w.capture?.disconnect();
        w.source?.disconnect();
        w.stream?.getTracks().forEach(track => track.stop());
        w.context?.close().catch(() => {});
        if (walk !== w) return;
        walk = null;
        choices.disabled = false;
        start.disabled = false;
        cancel.hidden = true;
        stepButton.hidden = true;
    }

    function showNext(w) {
        const index = w.steps.length;
        const next = w.sequence[index];
        const count = w.sequence.length - 1;
        status.textContent = index === count
            ? `Return to ${next.name}. Hold your phone the same distance as before, then check it again.`
            : `Speaker ${index + 1} of ${count}: stand about 30 cm from ${next.name}, then tap Test this speaker.`;
        stepButton.hidden = false;
        stepButton.disabled = false;
    }

    panel.closest("details").addEventListener("toggle", () => {
        if (panel.closest("details").open && !walk) {
            loadSpeakers().catch(e => { status.textContent = e.message; });
        }
    });

    cancel.addEventListener("click", () => {
        cleanup(walk);
        status.textContent = "Calibration canceled. The soundscape resumes automatically.";
    });

    document.addEventListener("visibilitychange", () => {
        if (document.hidden && walk) {
            cleanup(walk);
            status.textContent = "Recording stopped when you left the page. Start the walk again.";
        }
    });

    start.addEventListener("click", async () => {
        const selected = Array.from(choices.querySelectorAll("input:checked"))
            .map(box => ({id: box.value, name: box.dataset.name}));
        if (selected.length < 2) {
            status.textContent = "Choose at least two speakers on different receivers.";
            return;
        }
        if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext || !window.AudioWorkletNode) {
            status.textContent = "Open this secure admin page in a browser with microphone access.";
            return;
        }
        result = null;
        apply.hidden = true;
        const w = {sequence: [...selected, selected[0]], steps: []};
        walk = w;
        start.disabled = true;
        choices.disabled = true;
        try {
            w.context = new AudioContext();
            await w.context.resume();
            w.stream = await navigator.mediaDevices.getUserMedia({audio: {
                echoCancellation: false, autoGainControl: false, noiseSuppression: false,
            }});
            if (walk !== w) { cleanup(w); return; }
            const {session} = await post({action: "walk_start", outputs: selected.map(s => s.id)});
            if (walk !== w) { cleanup(w); return; }
            w.session = session;
            await w.context.audioWorklet.addModule(panel.dataset.calibrationCapture);
            if (walk !== w) { cleanup(w); return; }
            w.source = w.context.createMediaStreamSource(w.stream);
            w.capture = new AudioWorkletNode(w.context, "calibration-capture");
            w.source.connect(w.capture);
            w.capture.connect(w.context.destination);
            w.zeroFrame = Math.floor(w.context.currentTime * w.context.sampleRate);
            cancel.hidden = false;
            showNext(w);
            w.timeout = setTimeout(() => {
                if (walk !== w) return;
                cleanup(w);
                status.textContent = "The four-minute microphone limit was reached. Start again.";
            }, 230000);
        } catch (e) {
            if (walk === w) status.textContent = e.message;
            cleanup(w);
        }
    });

    stepButton.addEventListener("click", async () => {
        const w = walk;
        if (!w || stepButton.disabled) return;
        const index = w.steps.length;
        const stop = w.sequence[index];
        stepButton.disabled = true;
        status.textContent = `Testing ${stop.name}: stay still for five chirps…`;
        try {
            const chunks = [];
            w.capture.port.onmessage = ({data}) => {
                if (data.samples) chunks.push(data);
                if (data.done) w.finishStop?.();
            };
            w.capture.port.postMessage("start");
            const scheduled = await post({action: "walk_play", session: w.session, index});
            await new Promise(resolve => setTimeout(resolve, scheduled.wait_ms));
            if (walk !== w) return;
            await new Promise((resolve, reject) => {
                const timer = setTimeout(() => reject(Error("The microphone did not finish this test.")), 2000);
                w.finishStop = () => { clearTimeout(timer); resolve(); };
                w.cancelStop = error => { clearTimeout(timer); reject(error); };
                w.capture.port.postMessage("stop");
            });
            w.finishStop = null;
            w.cancelStop = null;
            if (walk !== w) return;
            const arrivals = capturedArrivals(chunks, w.context.sampleRate, w.zeroFrame, scheduled.gaps_ms);
            w.steps.push({ticket: scheduled.ticket, arrivals});
            if (w.steps.length < w.sequence.length) { showNext(w); return; }
            stepButton.hidden = true;
            status.textContent = "Checking the chirps and calculating speaker delays…";
            const measurements = w.steps;
            if (walk !== w) return;
            const report = await post({action: "walk_finish", session: w.session, measurements});
            if (walk !== w) return;
            result = report.ticket;
            const names = w.sequence.slice(0, -1).map((speaker, i) => `${speaker.name}: ${report.delays_ms[i]} ms`);
            status.textContent = `Suggested delays: ${names.join(" · ")}. Largest variation across the five chirps: ${Math.max(...report.spreads_ms)} ms.`;
            apply.hidden = false;
            cleanup(w);
        } catch (e) {
            if (walk !== w) return;
            w.capture.port.onmessage = null;
            w.capture.port.postMessage("stop");
            w.finishStop = null;
            w.cancelStop = null;
            if (w.steps.length === index) {
                status.textContent = `${stop.name}: ${e.message} Retry this speaker before moving.`;
                stepButton.disabled = false;
            } else {
                status.textContent = e.message;
                cleanup(w);
            }
        }
    });

    apply.addEventListener("click", async () => {
        if (!result) return;
        start.disabled = true;
        apply.disabled = true;
        try {
            await post({action: "walk_save", ticket: result});
            status.textContent = "Speaker delays saved. Walk the room again to verify.";
            result = null;
            apply.hidden = true;
        } catch (e) {
            status.textContent = e.message;
        } finally {
            start.disabled = false;
            apply.disabled = false;
        }
    });
})();
