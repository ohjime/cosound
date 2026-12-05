// The room endpoint supplies normalized positions for the current speakers and sounds.
(() => {
    const root = document.querySelector("[data-room-layout]");
    if (!root) return;
    const plane = root.querySelector("[data-plane]");
    const toggle = root.querySelector("[data-enabled]");
    const apply = root.querySelector("[data-apply]");
    const reload = root.querySelector("[data-reload]");
    const status = root.querySelector("[data-status]");
    const groupButton = root.querySelector("[data-group]");
    const groupHint = root.querySelector("[data-group-hint]");
    const unusedBox = root.querySelector("[data-unused]");
    const unusedList = root.querySelector('[data-list="unused"]');
    const motion = root.querySelector("[data-motion]");
    const motionScope = root.querySelector("[data-motion-scope]");
    const motionMode = root.querySelector("[data-motion-mode]");
    const motionPath = root.querySelector("[data-motion-path]");
    const motionFields = ["x", "y", "seconds"].map((name) => root.querySelector("[data-motion-" + name + "]"));
    const motionPick = root.querySelector("[data-motion-pick]");
    const motionStage = root.querySelector("[data-motion-stage]");
    const loopPanel = root.querySelector("[data-motion-loop]");
    const draw = root.querySelector("[data-motion-draw]");
    const undo = root.querySelector("[data-motion-undo]");
    const duration = root.querySelector("[data-motion-duration]");
    const units = root.querySelector("[data-motion-units]");
    let vertices = [];
    let drawing = false;
    let motionDraft = null;
    let pickingEnd = false;
    let pickedEndOnPointer = false;
    const kinds = ["speakers", "tracks"];
    const idField = { speakers: "id", tracks: "sound_id" };
    const nodes = new Map();
    // Every speaker by key, including those switched off and kept off the map.
    const speakerItems = new Map();
    let saved = null;
    let selected = null;
    // Speakers picked together for grouping, in the order they were picked.
    let picked = [];
    let drag = null;
    let saving = false;
    let loading = false;
    let conflicted = false;
    let generation = 0;

    const keyOf = (kind, item) => kind + "/" + item[idField[kind]];
    const changed = (node) => node.x !== node.item.x || node.y !== node.item.y;
    const dirty = () => saved && (motionDraft || toggle.checked !== saved.enabled || [...nodes.values()].some(changed));
    const editable = () => saved && !saving && !conflicted;
    const clamp = (n) => Math.max(0, Math.min(1, Math.round(n * 1000) / 1000));

    function updateControls() {
        toggle.disabled = !editable();
        apply.disabled = !editable() || !dirty() || !!drag;
        reload.hidden = !!saved && !dirty() && !conflicted;
        reload.disabled = loading || saving;
        reload.textContent = conflicted || !saved ? "Reload room" : "Discard edits";
        for (const button of root.querySelectorAll("[data-switch]")) button.disabled = !editable() || !!drag;
        updateGrouping();
        updateMotionControls();
    }

    function updateMotionControls() {
        const node = nodes.get(selected);
        motion.hidden = node?.kind !== "tracks";
        paintRoute(node);
        if (motion.hidden) return;
        const programOption = motionScope.querySelector('[value="program"]');
        if (programOption) programOption.disabled = !saved.has_program;
        if (!saved.has_program) motionScope.value = "room";
        const inheritOption = motionMode.querySelector('[value="inherit"]');
        inheritOption.disabled = motionScope.value === "program";
        if (inheritOption.disabled && motionMode.value === "inherit") motionMode.value = "stationary";
        const blocked = !editable() || !!drag;
        motion.disabled = blocked;
        const mode = motionMode.value;
        motionPath.hidden = !["sweep", "pingpong"].includes(mode);
        loopPanel.hidden = mode !== "loop";
        duration.hidden = ["stationary", "inherit"].includes(mode);
        units.textContent = { loop: "Seconds per lap", shuffle: "Seconds between targets",
            pingpong: "Seconds each way" }[mode] || "Seconds";
        draw.textContent = drawing ? "Finish drawing (" + vertices.length + " points)" : "Draw on map";
        undo.disabled = !vertices.length;
        const pending = motionDraft?.sound_id === node.item.sound_id;
        const path = node.item.behavior || node.item.motion;
        const state = path
            ? ({
                loop: "Loop · " + path.seconds + " s per lap",
                shuffle: "Speaker drift · " + path.seconds + " s between targets",
                pingpong: "Back and forth · " + path.seconds + " s each way",
            }[path.mode] || "Sweep to " + Math.round(path.end.x * 100) + "% across, "
                + Math.round(path.end.y * 100) + "% down in " + path.seconds + " s")
            : "Stationary";
        const scope = node.item.motion_override ? "room override" : (path ? "program default" : "");
        motion.querySelector("[data-motion-status]").textContent = pending
            ? "Motion staged. Apply to players to save it."
            : state + (scope ? " · " + scope : "");
        motionPick.textContent = pickingEnd ? "Click the destination on the map" : "Pick end on map";
    }

    function paintRoute(node) {
        plane.querySelector("[data-route]")?.remove();
        if (node?.kind !== "tracks") return;
        const staged = motionDraft?.sound_id === node.item.sound_id ? motionDraft : null;
        const points = vertices.length ? vertices : (staged ? staged.path?.points : node.item.behavior?.points);
        if (!points?.length) return;
        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        svg.setAttribute("data-route", "");
        svg.setAttribute("aria-hidden", "true");
        svg.setAttribute("viewBox", "0 0 100 100");
        svg.setAttribute("preserveAspectRatio", "none");
        const line = document.createElementNS(svg.namespaceURI, "polyline");
        const route = !drawing && points.length >= 3 ? [...points, points[0]] : points;
        line.setAttribute("points", route.map(({ x, y }) => x * 100 + "," + y * 100).join(" "));
        svg.append(line);
        plane.prepend(svg);
    }

    motionScope.addEventListener("change", updateMotionControls);
    motionMode.addEventListener("change", () => {
        pickingEnd = false;
        drawing = false;
        vertices = [];
        updateMotionControls();
    });
    draw.addEventListener("click", () => {
        if (!drawing) vertices = [];
        drawing = !drawing;
        updateMotionControls();
    });
    undo.addEventListener("click", () => {
        vertices.pop();
        updateMotionControls();
    });
    motionPick.addEventListener("click", () => {
        pickingEnd = !pickingEnd;
        updateMotionControls();
    });
    motionStage.addEventListener("click", () => {
        const node = nodes.get(selected);
        if (!editable() || node?.kind !== "tracks") return;
        const mode = motionMode.value;
        const draft = { sound_id: node.item.sound_id, scope: motionScope.value, mode };
        const line = ["sweep", "pingpong"].includes(mode);
        const timed = line || mode === "loop" || mode === "shuffle";
        const fields = line ? motionFields : (timed ? motionFields.slice(2) : []);
        const invalid = fields.find((field) => field.value === "" || !field.checkValidity());
        if (invalid) {
            invalid.focus();
            status.textContent = "Check the position and duration. Duration must be 1 to 60 seconds.";
            return;
        }
        const [x, y, seconds] = motionFields.map((field) => field.valueAsNumber);
        if (line) draft.path = { end: { x: x / 100, y: y / 100 }, seconds };
        if (mode === "loop") {
            const points = vertices.length ? vertices : (node.item.behavior?.points || []);
            if (new Set(points.map(({ x, y }) => x + "," + y)).size < 3) {
                status.textContent = "Mark at least three different points on the map.";
                return;
            }
            draft.path = { points: [...points], seconds };
        }
        if (mode === "shuffle") draft.path = { seconds };
        motionDraft = draft;
        pickingEnd = drawing = false;
        vertices = [];
        generation++;
        updateDraftStatus();
    });

    const deviceOf = (node) => node.item.id.slice(0, node.item.id.lastIndexOf(":"));
    const pickedSpeakers = () => picked.map((key) => nodes.get(key)).filter((node) => node?.kind === "speakers");

    function updateGrouping() {
        if (!groupButton) return;
        const speakers = pickedSpeakers();
        const current = nodes.get(selected);
        const blocked = !editable() || !!drag;
        let hint = "";
        groupButton.hidden = false;
        if (speakers.length >= 2) {
            groupButton.dataset.action = "group";
            groupButton.textContent = "Group " + speakers.map((node) => node.code).join(" + ");
            const mixedDevices = new Set(speakers.map(deviceOf)).size > 1;
            groupButton.disabled = blocked || mixedDevices;
            if (mixedDevices) hint = "Only channels of the same computer and device can be grouped.";
            else hint = "They become one speaker where " + speakers[0].code + " is.";
        } else if (current?.kind === "speakers" && current.item.channels.length > 1) {
            groupButton.dataset.action = "ungroup";
            groupButton.textContent = "Ungroup " + current.code;
            groupButton.disabled = blocked;
        } else {
            groupButton.hidden = true;
            hint = nodes.size ? "Two channels on one speaker? Shift-click both, then group them." : "";
        }
        groupHint.textContent = hint;
    }

    function updateDraftStatus() {
        status.textContent = dirty() ? "Unapplied changes" : "Layout is up to date";
        updateControls();
    }

    function paint() {
        for (const [id, node] of nodes) {
            const on = id === selected || picked.includes(id);
            node.row.setAttribute("aria-pressed", String(on));
            node.marker.setAttribute("aria-pressed", String(on));
        }
        updateGrouping();
        updateMotionControls();
    }

    // With extend, add or remove a speaker from the set picked for grouping.
    function select(key, extend = false) {
        if (!nodes.has(key)) return;
        if (key !== selected) {
            pickingEnd = drawing = false;
            vertices = [];
        }
        const speaker = nodes.get(key).kind === "speakers";
        if (extend && speaker && pickedSpeakers().length) {
            picked = picked.filter((id) => nodes.get(id)?.kind === "speakers");
            picked = picked.includes(key) ? picked.filter((id) => id !== key) : [...picked, key];
            if (!picked.length) picked = [key];
            selected = picked.at(-1);
        } else {
            picked = [key];
            selected = key;
        }
        paint();
    }

    function position(node, x, y) {
        node.x = x;
        node.y = y;
        node.marker.style.left = x * 100 + "%";
        node.marker.style.top = y * 100 + "%";
        const label = node.label + " (" + Math.round(x * 100) + "% across, " + Math.round(y * 100) + "% down)";
        node.marker.setAttribute("aria-label", label);
        node.marker.title = label;
        node.row.title = label;
    }

    function showStacks() {
        const groups = new Map();
        for (const node of nodes.values()) {
            delete node.marker.dataset.stack;
            const at = node.x + "," + node.y;
            if (!groups.has(at)) groups.set(at, []);
            groups.get(at).push(node);
        }
        for (const group of groups.values()) {
            if (group.length > 1) {
                for (const node of group) node.marker.dataset.stack = "×" + group.length;
            }
        }
    }

    function testButton(key, item, label) {
        const test = document.createElement("button");
        test.type = "button";
        test.className = "room-layout__test";
        test.dataset.test = key;
        test.textContent = "▶ Test";
        test.disabled = !item.online;
        test.setAttribute("aria-label", "Play a test sound from " + label);
        test.title = item.online ? "Play a test sound from this speaker only" : "Offline: start its player to test it";
        return test;
    }

    function switchButton(key, label, on) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "room-layout__switch-use";
        button.dataset.switch = key;
        button.dataset.switchTo = on ? "on" : "off";
        button.textContent = on ? "Turn on" : "Off";
        button.setAttribute("aria-label", (on ? "Turn on " : "Switch off ") + label);
        button.title = on ? "Send sound to this speaker again" : "Nothing attached? Switch it off so it plays nothing";
        button.disabled = !editable();
        return button;
    }

    function makeUnused(item) {
        const key = keyOf("speakers", item);
        const entry = document.createElement("div");
        entry.className = "room-layout__entry room-layout__entry--unused";
        const name = document.createElement("span");
        name.className = "room-layout__name";
        name.textContent = item.name + (item.online ? "" : " · Offline");
        entry.append(name, testButton(key, item, item.name), switchButton(key, item.name, true));
        unusedList.append(entry);
    }

    function makeNode(kind, item, index, list) {
        const key = keyOf(kind, item);
        const label = kind === "speakers" ? item.name : item.title;
        const code = (kind === "speakers" ? "S" : "♪") + (index + 1);
        const row = document.createElement("button");
        row.type = "button";
        row.dataset.key = key;
        row.dataset.kind = kind;
        const chip = document.createElement("span");
        chip.className = "room-layout__chip";
        chip.textContent = code;
        chip.setAttribute("aria-hidden", "true");
        const name = document.createElement("span");
        name.className = "room-layout__name";
        name.textContent = label;
        row.append(chip, name);
        let entry = row;
        if (kind === "speakers") {
            if (!item.online) {
                const offline = document.createElement("span");
                offline.className = "room-layout__offline";
                offline.textContent = "Offline";
                row.append(offline);
            }
            // Siblings of the row: a button cannot contain another button.
            entry = document.createElement("div");
            entry.className = "room-layout__entry";
            entry.append(row, testButton(key, item, label), switchButton(key, label, false));
        }
        list.append(entry);

        const marker = document.createElement("button");
        marker.type = "button";
        marker.className = "room-layout__marker";
        marker.dataset.key = key;
        marker.dataset.kind = kind;
        marker.textContent = code;
        plane.append(marker);
        if (kind === "speakers" && item.channels.length > 1) marker.classList.add("is-group");
        const node = { item, label, code, row, marker, kind };
        nodes.set(key, node);
        position(node, item.x, item.y);
    }

    function render(data) {
        const focused = document.activeElement;
        const focusKey = focused?.dataset.key;
        const focusTest = focused?.dataset.test;
        const focusPart = plane.contains(focused) ? "marker" : "row";
        saved = data;
        pickingEnd = drawing = false;
        vertices = [];
        conflicted = false;
        toggle.checked = data.enabled;
        nodes.clear();
        speakerItems.clear();
        plane.replaceChildren();
        for (const item of data.speakers) speakerItems.set(keyOf("speakers", item), item);
        const unused = data.speakers.filter((item) => item.in_use === false);
        for (const kind of kinds) {
            const list = root.querySelector('[data-list="' + kind + '"]');
            const shown = kind === "speakers" ? data.speakers.filter((item) => item.in_use !== false) : data[kind];
            list.replaceChildren();
            root.querySelector('[data-count="' + kind + '"]').textContent = shown.length;
            if (shown.length) {
                shown.forEach((item, index) => makeNode(kind, item, index, list));
            } else {
                const empty = document.createElement("p");
                empty.className = "room-layout__empty";
                if (kind === "tracks") empty.textContent = "Layers appear here when a soundscape is playing.";
                else if (unused.length) empty.textContent = "Every channel is switched off. Turn one on under Not in use.";
                else empty.textContent = "Start an updated player with this room’s token to link a speaker.";
                list.append(empty);
            }
        }
        if (unusedList) {
            unusedList.replaceChildren();
            unused.forEach(makeUnused);
            unusedBox.hidden = !unused.length;
            root.querySelector('[data-count="unused"]').textContent = unused.length;
        }
        showStacks();
        if (!nodes.has(selected)) selected = nodes.keys().next().value;
        picked = picked.filter((key) => nodes.has(key));
        if (!picked.includes(selected)) picked = selected ? [selected] : [];
        paint();
        if (focusKey) nodes.get(focusKey)?.[focusPart].focus({ preventScroll: true });
        else if (focusTest) root.querySelector('[data-test="' + CSS.escape(focusTest) + '"]')?.focus({ preventScroll: true });
        updateDraftStatus();
    }

    async function fetchRoom(discardDraft = false) {
        if (loading || saving) return;
        const started = generation;
        loading = true;
        updateControls();
        try {
            const res = await fetch(root.dataset.url, { headers: { Accept: "application/json" }, cache: "no-store" });
            if (!res.ok) throw new Error();
            const data = await res.json();
            // A drag or save may have started while this roster refresh was in flight.
            if (started === generation && !drag && (discardDraft || !dirty())) {
                if (discardDraft || JSON.stringify(saved) !== JSON.stringify(data)) render(data);
                else updateDraftStatus();
            }
        } catch {
            if (discardDraft || (!dirty() && !saving)) status.textContent = "Room could not be refreshed. Check your connection and try again.";
        } finally {
            loading = false;
            updateControls();
        }
    }

    apply.addEventListener("click", async () => {
        if (!editable() || !dirty() || drag) return;
        const patch = { revision: saved.revision, enabled: toggle.checked, speakers: [], tracks: [] };
        for (const node of nodes.values()) {
            if (!changed(node)) continue;
            const id = idField[node.kind];
            patch[node.kind].push({ [id]: node.item[id], x: node.x, y: node.y });
        }
        if (motionDraft) {
            patch.motion = { ...motionDraft };
            if (motionDraft.path?.end) {
                const node = nodes.get("tracks/" + motionDraft.sound_id);
                if (!node) return;
                patch.motion.path = { ...motionDraft.path, start: { x: node.x, y: node.y } };
            }
        }
        saving = true;
        generation++;
        status.textContent = "Applying layout…";
        updateControls();
        try {
            const res = await fetch(root.dataset.url, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": root.querySelector("[name=csrfmiddlewaretoken]").value,
                },
                body: JSON.stringify(patch),
            });
            if (res.status === 409) {
                conflicted = true;
                status.textContent = "The room changed elsewhere. Reload its current layout and redo your edits.";
                return;
            }
            if (!res.ok) {
                const result = await res.json().catch(() => ({}));
                throw new Error(result.error || "Could not apply the layout. Retry or reload the page.");
            }
            const data = await res.json();
            motionDraft = null;
            render(data);
            status.textContent = "Layout applied to players";
        } catch (error) {
            status.textContent = error.message || "Could not apply the layout. Retry or reload the page.";
        } finally {
            saving = false;
            updateControls();
        }
    });

    reload.addEventListener("click", () => {
        if (saving || loading) return;
        generation++;
        motionDraft = null;
        if (saved && !conflicted) render(saved);
        fetchRoom(true);
    });

    toggle.addEventListener("change", () => {
        generation++;
        updateDraftStatus();
    });

    // The burst in the player lasts two seconds; mark the speaker for as long.
    const TEST_SECONDS = 2;
    let testTimer = null;

    function markTesting(key) {
        for (const node of nodes.values()) {
            node.marker.classList.remove("is-testing");
            node.row.classList.remove("is-testing");
        }
        window.clearTimeout(testTimer);
        const node = nodes.get(key);
        if (!node) return;
        node.marker.classList.add("is-testing");
        node.row.classList.add("is-testing");
        testTimer = window.setTimeout(() => markTesting(null), TEST_SECONDS * 1000);
    }

    async function testSpeaker(key) {
        const item = speakerItems.get(key);
        if (!item || !root.dataset.testUrl) return;
        status.textContent = "Sending a test sound to " + item.name + "…";
        try {
            const res = await fetch(root.dataset.testUrl, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": root.querySelector("[name=csrfmiddlewaretoken]").value,
                },
                body: JSON.stringify({ id: item.id }),
            });
            const result = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(result.error || "Could not play the test sound. Try again.");
            markTesting(key);
            status.textContent = "Testing " + item.name + ": listen for four short bursts of noise.";
        } catch (error) {
            status.textContent = error.message || "Could not play the test sound. Try again.";
        }
    }

    root.addEventListener("click", (event) => {
        const switching = event.target.closest("[data-switch]");
        if (switching) {
            const on = switching.dataset.switchTo === "on";
            const item = speakerItems.get(switching.dataset.switch);
            if (item) editSpeakers(on ? { turn_on: item.id } : { turn_off: item.id }, switching.dataset.switch,
                on ? "Turned on " + item.name + ". It is back on the map."
                    : "Switched off " + item.name + ". It plays nothing now; find it under Not in use.");
            return;
        }
        const test = event.target.closest("[data-test]");
        if (test) {
            // Select it too, so the next click on the map places this speaker.
            select(test.dataset.test);
            testSpeaker(test.dataset.test);
            return;
        }
        if (pickedEndOnPointer && plane.contains(event.target)) {
            pickedEndOnPointer = false;
            return;
        }
        const button = event.target.closest("[data-key]");
        // Only list rows extend the pick; the map's markers are for dragging.
        const extend = !plane.contains(button) && (event.shiftKey || event.metaKey || event.ctrlKey);
        if (button) select(button.dataset.key, extend);
    });

    // Speaker changes save at once. Unapplied moves and the mix switch are
    // carried onto the new revision instead of being discarded.
    async function editSpeakers(change, keep, done) {
        if (!editable() || drag) return;
        const draft = new Map([...nodes].filter(([, node]) => changed(node)).map(([key, node]) => [key, [node.x, node.y]]));
        const enabledDraft = toggle.checked;
        saving = true;
        generation++;
        status.textContent = "Saving speaker change…";
        updateControls();
        try {
            const res = await fetch(root.dataset.speakersUrl, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": root.querySelector("[name=csrfmiddlewaretoken]").value,
                },
                body: JSON.stringify({ revision: saved.revision, ...change }),
            });
            const result = await res.json().catch(() => ({}));
            if (res.status === 409) {
                conflicted = true;
                status.textContent = result.error || "The room changed elsewhere. Reload its current layout and try again.";
                return;
            }
            if (!res.ok) throw new Error(result.error || "Could not change the speaker. Retry or reload the page.");
            if (nodes.has(keep) || result.speakers.some((item) => keyOf("speakers", item) === keep && item.in_use !== false)) {
                picked = [keep];
                selected = keep;
            }
            render(result);
            for (const [key, [x, y]] of draft) if (nodes.has(key)) position(nodes.get(key), x, y);
            toggle.checked = enabledDraft;
            showStacks();
            updateDraftStatus();
            status.textContent = dirty() ? done + " Your moves are not applied yet." : done;
        } catch (error) {
            status.textContent = error.message || "Could not change the speaker. Retry or reload the page.";
        } finally {
            saving = false;
            updateControls();
        }
    }

    groupButton?.addEventListener("click", () => {
        if (groupButton.disabled) return;
        if (groupButton.dataset.action === "group") {
            const speakers = pickedSpeakers();
            editSpeakers({ group: speakers.map((node) => node.item.id) }, speakers[0] && keyOf("speakers", speakers[0].item),
                "Grouped " + speakers.map((node) => node.code).join(" + ") + " as one speaker. Test it to hear every channel together.");
        } else {
            editSpeakers({ ungroup: nodes.get(selected).item.id }, selected,
                "Ungrouped. The channels now sit together on the map; drag each where it belongs.");
        }
    });

    function movePointer(event) {
        const box = plane.getBoundingClientRect();
        position(drag.node, clamp(drag.x + (event.clientX - drag.startX) / box.width),
            clamp(drag.y + (event.clientY - drag.startY) / box.height));
    }

    plane.addEventListener("pointerdown", (event) => {
        if (!editable() || drag || event.button !== 0 || !event.isPrimary) return;
        pickedEndOnPointer = false;
        if (drawing && nodes.get(selected)?.kind === "tracks") {
            pickedEndOnPointer = true;
            const box = plane.getBoundingClientRect();
            if (vertices.length < 24) vertices.push({
                x: clamp((event.clientX - box.left) / box.width),
                y: clamp((event.clientY - box.top) / box.height),
            });
            updateMotionControls();
            event.preventDefault();
            return;
        }
        if (pickingEnd && nodes.get(selected)?.kind === "tracks") {
            pickedEndOnPointer = true;
            const box = plane.getBoundingClientRect();
            motionFields[0].value = Number((100 * clamp((event.clientX - box.left) / box.width)).toFixed(1));
            motionFields[1].value = Number((100 * clamp((event.clientY - box.top) / box.height)).toFixed(1));
            pickingEnd = false;
            updateMotionControls();
            event.preventDefault();
            motionStage.focus();
            return;
        }
        const marker = event.target.closest("[data-key]");
        if (marker) select(marker.dataset.key);
        const node = nodes.get(selected);
        if (!node) return;
        generation++;
        const box = plane.getBoundingClientRect();
        drag = {
            node, pointerId: event.pointerId, originalX: node.x, originalY: node.y,
            startX: event.clientX, startY: event.clientY,
            x: marker ? node.x : (event.clientX - box.left) / box.width,
            y: marker ? node.y : (event.clientY - box.top) / box.height,
        };
        plane.classList.add("is-dragging");
        node.marker.setPointerCapture(event.pointerId);
        node.marker.focus({ preventScroll: true });
        movePointer(event);
        updateControls();
    });
    plane.addEventListener("pointermove", (event) => {
        if (drag?.pointerId === event.pointerId) movePointer(event);
    });
    plane.addEventListener("pointerup", (event) => {
        if (drag?.pointerId !== event.pointerId) return;
        movePointer(event);
        drag = null;
        plane.classList.remove("is-dragging");
        showStacks();
        updateDraftStatus();
    });
    plane.addEventListener("lostpointercapture", (event) => {
        if (drag?.pointerId !== event.pointerId) return;
        position(drag.node, drag.originalX, drag.originalY);
        drag = null;
        plane.classList.remove("is-dragging");
        showStacks();
        updateDraftStatus();
    });

    fetchRoom();
    window.setInterval(() => {
        if (!document.hidden && !dirty() && !drag && !conflicted
            && !pickingEnd && !drawing && !vertices.length && !motion.contains(document.activeElement)) fetchRoom();
    }, 10000);
})();
