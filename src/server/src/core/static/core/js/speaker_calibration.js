(() => {
    const RATE = 8000;
    const LENGTH = Math.round(0.065 * RATE);

    function estimate(recording, plan) {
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
            if (last && i - last.first < 0.16 * RATE) {
                const value = score(i);
                if (value > last.value) Object.assign(last, {at: i, value});
            } else {
                peaks.push({first: i, at: i, value: score(i)});
            }
        }
        let best = null;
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
        if (!best) throw Error("Not all chirps were heard. Move the microphone closer, quiet the room, and retry.");
        const arrivals = best.picked.map(p => {
            let position = p.at;
            let value = p.value;
            for (let i = Math.max(0, p.at - stride); i <= p.at + stride && i + LENGTH < recording.length; i++) {
                const found = score(i);
                if (found > value) { position = i; value = found; }
            }
            return position * 1000 / RATE;
        });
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

    if (typeof module !== "undefined") module.exports = {estimate, RATE};
    if (typeof document === "undefined") return;
    const panel = document.querySelector("[data-calibration-url]");
    if (!panel) return;
    const start = panel.querySelector("[data-calibration-start]");
    const apply = panel.querySelector("[data-calibration-apply]");
    const status = panel.querySelector("[data-calibration-status]");
    const selects = Array.from(panel.querySelectorAll("select"));
    const token = panel.closest("[data-room-layout]").querySelector("[name=csrfmiddlewaretoken]").value;
    const url = panel.dataset.calibrationUrl;
    let result = null;
    const post = async (data) => {
        const response = await fetch(url, {
            method: "POST", credentials: "same-origin", signal: AbortSignal.timeout(8000),
            headers: {"Content-Type": "application/json", "X-CSRFToken": token},
            body: JSON.stringify(data),
        });
        const payload = await response.json();
        if (!response.ok) throw Error(payload.error || "Calibration request failed.");
        return payload;
    };
    async function loadSpeakers() {
        const response = await fetch(url, {credentials: "same-origin"});
        if (!response.ok) throw Error("Could not load the room’s speakers.");
        const {speakers} = await response.json();
        for (const [i, select] of selects.entries()) {
            const old = select.value;
            select.replaceChildren(...speakers.map(s => new Option(s.name, s.id)));
            if (speakers.some(s => s.id === old)) select.value = old;
            else select.selectedIndex = Math.min(i, speakers.length - 1);
        }
        start.disabled = speakers.length < 2;
        if (start.disabled) status.textContent = "At least two online speaker outputs are needed.";
    }
    panel.closest("details").addEventListener("toggle", () => {
        if (panel.closest("details").open && !start.dataset.busy) {
            loadSpeakers().catch(e => { status.textContent = e.message; });
        }
    });
    for (const select of selects) select.addEventListener("change", () => { result = null; apply.hidden = true; });
    start.addEventListener("click", async () => {
        if (selects[0].value === selects[1].value) {
            status.textContent = "Choose two different receivers.";
            return;
        }
        start.disabled = true;
        start.dataset.busy = "1";
        result = null;
        apply.hidden = true;
        selects.forEach(s => { s.disabled = true; });
        let stream, context, recorder, recordingLimit;
        try {
            if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder || !window.AudioContext) {
                throw Error("This browser cannot record on this page. Open the secure room admin in a current browser.");
            }
            context = new AudioContext();
            await context.resume();
            stream = await navigator.mediaDevices.getUserMedia({audio: {
                echoCancellation: false, autoGainControl: false, noiseSuppression: false,
            }});
            const chunks = [];
            recorder = new MediaRecorder(stream);
            const recording = new Promise((resolve, reject) => {
                recorder.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
                recorder.onstop = () => resolve(new Blob(chunks, {type: recorder.mimeType}));
                recorder.onerror = reject;
            });
            // Attach a handler immediately, including while the request is in flight.
            recording.catch(() => {});
            recorder.start();
            recordingLimit = setTimeout(() => {
                if (recorder.state === "recording") recorder.stop();
                stream.getTracks().forEach(t => t.stop());
            }, 16000);
            status.textContent = "Listening for the test chirps…";
            const response = await post({action: "play", outputs: selects.map(s => s.value)});
            await new Promise(resolve => setTimeout(resolve, response.duration_ms));
            if (recorder.state === "recording") recorder.stop();
            const clip = await recording;
            stream.getTracks().forEach(t => t.stop());
            const decoded = await context.decodeAudioData(await clip.arrayBuffer());
            const raw = decoded.getChannelData(0);
            const step = decoded.sampleRate / RATE;
            const samples = Float32Array.from({length: Math.floor(raw.length / step)}, (_, i) => {
                const at = i * step;
                const lo = Math.floor(at);
                return raw[lo] * (1 - (at - lo)) + (raw[lo + 1] || 0) * (at - lo);
            });
            const {delta, spread} = estimate(samples, response.plan);
            result = {ticket: response.ticket, relative_ms: delta};
            const earlier = selects[delta >= 0 ? 0 : 1].selectedOptions[0].text;
            status.textContent = Math.abs(delta) <= 2
                ? "Residual measured offset is within 2 ms."
                : `${earlier} led by ${Math.abs(delta).toFixed(1)} ms (spread ${spread.toFixed(1)} ms across chirp pairs).`;
            apply.hidden = Math.abs(delta) <= 2;
        } catch (e) {
            status.textContent = e.message || "Could not complete calibration.";
        } finally {
            clearTimeout(recordingLimit);
            if (recorder?.state === "recording") recorder.stop();
            stream?.getTracks().forEach(t => t.stop());
            context?.close().catch(() => {});
            start.disabled = false;
            finishCapture();
        }
    });
    function finishCapture() {
        delete start.dataset.busy;
        selects.forEach(s => { s.disabled = false; });
    }
    apply.addEventListener("click", async () => {
        if (!result) return;
        start.disabled = true;
        apply.disabled = true;
        try {
            const saved = await post({action: "save", ...result});
            status.textContent = `Saved delays: ${saved.delays_ms.join(" ms / ")} ms. Measure again to verify.`;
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
