import { driftLevels, movePoint, positionAt, unitPoint } from './system-geometry.js';

// Match the admin map's S1 / ♪1 codes, colours and normalized top-left origin.
// Use room_snapshot's grouping and online verdict. Presence says nothing about audio.
function coordinates({ x, y }) {
    return `${Math.round(x * 1000) / 10}% across, ${Math.round(y * 1000) / 10}% down`;
}

function speakerRow(speaker, index) {
    const { channels, in_use, last_seen, online } = speaker;
    const detail = [
        channels.length > 1 && 'Group',
        in_use ? coordinates(speaker) : 'Off',
        !online && 'No check-in for 90 seconds',
        last_seen != null && `Last seen ${new Date(last_seen * 1000).toLocaleString()}`,
    ];
    return {
        code: `S${index + 1}`, name: speaker.name, position: in_use ? speaker : null,
        detail: detail.filter(Boolean).join(' · '),
        presence: online ? 'Online' : 'Stale',
        style: online ? 'rounded-md bg-[#8dd8df] text-[#10242a]' : 'rounded-md bg-warning text-warning-content',
    };
}

function trackRow(track, index, time) {
    const path = track.behavior || track.motion;
    const mode = path?.mode ?? (path ? 'sweep' : 'stationary');
    const motion = {
        sweep: 'Sweep', pingpong: 'Back and forth', loop: 'Loop',
        shuffle: 'Speaker drift', stationary: 'Stationary',
    }[mode];
    const position = positionAt(track, time);
    return {
        code: `♪${index + 1}`, name: track.title, position, motion,
        detail: position ? `${motion} · ${coordinates(position)}` : motion,
        style: 'rounded-full bg-[#ffc284] text-[#10242a]',
    };
}

export function roomInventory(room, time) {
    const speakers = room.speakers.map(speakerRow);
    const tracks = room.tracks.map((track, i) => trackRow(track, i, time));
    return { speakers, tracks, markers: stackMarkers([...speakers, ...tracks]) };
}

// Unplaced layers share the centre. Count coincident markers without
// spreading them across invented positions.
function stackMarkers(rows) {
    const markers = new Map();
    for (const { code, name, position, style } of rows) {
        if (!position) continue;
        const { x, y } = position;
        const key = `${x},${y}`;
        if (!markers.has(key)) markers.set(key, { x, y, code, style, labels: [] });
        markers.get(key).labels.push(`${code} · ${name}`);
    }
    return [...markers.values()];
}

export function driftId({ channels, id }) {
    // A disconnected leader holds the position but a lone linked output
    // has no group field in the receiver payload.
    return channels.length === 1 ? id.split(':')[0] + ':' + channels[0] : id;
}

function place(node, point) {
    node.info.position = point;
    node.marker.style.left = `${100 * point.x}%`;
    node.marker.style.top = `${100 * point.y}%`;
    node.marker.title = `${node.label} · ${coordinates(point)}`;
    if (node.kind === 'track') node.marker.title += ' · computed';
    node.marker.setAttribute('aria-label', node.marker.title);
}

export function createRoomMap(root, reduced, { open, save, busy, status }) {
    const plane = root.querySelector('[data-room-markers]');
    const template = root.querySelector('[data-room-row]');
    const nodes = new Map();
    let room, offset, moving, frame, lastFrame, lastLevels, suppressed;
    const now = () => performance.now() / 1000 + offset;

    function createNode(kind) {
        const li = template.content.firstElementChild.cloneNode(true);
        const row = li.querySelector('button');
        const marker = document.createElement('button');
        marker.type = 'button';
        marker.dataset.kind = kind;
        marker.setAttribute('aria-haspopup', 'dialog');
        const badge = document.createElement('span');
        badge.className = 'absolute -top-2 -right-2 rounded bg-white px-1 text-[10px] text-black';
        const node = { li, marker, badge, kind, detail: li.querySelector('[data-detail]') };
        marker.onclick = row.onclick = event => {
            if (busy() || moving || (marker === event.currentTarget && event.detail && suppressed === marker)) return;
            open(node, room);
        };
        marker.onpointerdown = event => {
            if (!event.isPrimary || event.button !== 0 || busy() || moving) return;
            suppressed = null;
            marker.focus({ preventScroll: true });
            marker.setPointerCapture(event.pointerId);
            moving = { node, room, start: node.info.position, id: event.pointerId, x: event.clientX, y: event.clientY };
        };
        marker.onpointermove = event => {
            if (moving?.id !== event.pointerId) return;
            const dx = event.clientX - moving.x, dy = event.clientY - moving.y;
            if (!moving.point && Math.hypot(dx, dy) < 4) return;
            const { width, height } = plane.getBoundingClientRect();
            move(unitPoint(moving.start.x * width + dx, moving.start.y * height + dy,
                { width, height, left: 0, top: 0 }));
        };
        marker.onpointerup = event => {
            if (moving?.id === event.pointerId) {
                marker.onpointermove(event);
                endMove(true);
            }
        };
        marker.onlostpointercapture = event => {
            if (moving?.id === event.pointerId) endMove(false);
        };
        marker.onkeydown = row.onkeydown = event => {
            if (marker.hidden || busy() || moving?.id != null || (moving && moving.node !== node)) return;
            const point = movePoint(node.info.position, event.key, event.shiftKey);
            if (!point) return;
            event.preventDefault();
            moving ??= { node, room, start: node.info.position };
            move(point);
        };
        marker.onkeyup = row.onkeyup = event => {
            if (moving?.node === node && moving.id == null && event.key.startsWith('Arrow')) endMove(true);
        };
        marker.onblur = row.onblur = () => {
            if (moving?.node === node) endMove(false);
        };
        return node;
    }

    function move(point) {
        moving.point = point;
        place(moving.node, point);
        moving.node.detail.textContent = coordinates(point);
        status.textContent = `${moving.node.label} · ${coordinates(point)}`;
    }

    async function endMove(commit) {
        const { node, point, start, room: original, id } = moving;
        moving = null;
        if (id != null && (point || !commit)) suppressed = node.marker;
        if (point) status.textContent = '';
        if (commit && point && (point.x !== start.x || point.y !== start.y)) {
            // A track move proposes Stationary, never erases motion on release.
            if (node.kind === 'track') open(node, original, point);
            else await save(original, node.item, point);
        }
        render();
    }
    root.addEventListener('keydown', event => {
        if (moving && event.key === 'Escape') {
            event.preventDefault();
            endMove(false);
        }
    });

    function showStacks(markers) {
        const counts = new Map(markers.map(m => [m.code, m.labels.length]));
        for (const { info, marker, badge } of nodes.values()) {
            const count = counts.get(info.code) ?? 0;
            marker.classList.toggle('z-1', count > 1);
            badge.hidden = count <= 1;
            if (count > 1) badge.textContent = '×' + count;
        }
    }

    function render() {
        if (moving) return;
        const { speakers, tracks, markers } = roomInventory(room, now());
        const stale = new Set(nodes.keys());
        for (const [kind, rows] of [['speaker', speakers], ['track', tracks]]) {
            const list = root.querySelector(`[data-room-${kind}s]`);
            root.querySelector(`[data-no-${kind}s]`).hidden = rows.length > 0;
            rows.forEach((info, i) => {
                const item = room[kind + 's'][i];
                const key = kind + (item.id ?? item.sound_id);
                const node = nodes.get(key) ?? createNode(kind);
                nodes.set(key, node);
                stale.delete(key);
                const { li, marker, detail } = node;
                node.item = item;
                node.info = info;
                node.label = `${info.code} · ${info.name}`;
                const chip = li.querySelector('[data-code]');
                chip.textContent = info.code;
                chip.className = template.content.querySelector('[data-code]').className + ' ' + info.style;
                li.querySelector('[data-name]').textContent = info.name;
                detail.textContent = info.detail;
                li.querySelector('[data-levels]').textContent = '';
                const badge = li.querySelector('[data-presence]');
                badge.hidden = !info.presence;
                badge.textContent = info.presence ?? '';
                badge.classList.toggle('badge-success', item.online === true);
                badge.classList.toggle('badge-warning', item.online === false);
                if (list.children[i] !== li) {
                    if (li.isConnected && list.moveBefore) list.moveBefore(li, list.children[i] ?? null);
                    else list.insertBefore(li, list.children[i] ?? null);
                }

                marker.hidden = !info.position;
                if (!info.position) return marker.remove();
                if (!marker.isConnected) plane.append(marker);
                marker.className = chip.className + ' absolute -translate-1/2 cursor-grab touch-none select-none focus-visible:z-20 focus-visible:outline-2 focus-visible:outline-white hover:z-10 active:cursor-grabbing';
                marker.replaceChildren(info.code, node.badge);
                place(node, info.position);
            });
        }
        for (const key of stale) {
            const node = nodes.get(key);
            node.li.remove();
            node.marker.remove();
            nodes.delete(key);
        }
        showStacks(markers);
        updateLevels();
    }

    function updateLevels() {
        lastLevels = now();
        if (!room.tracks.some(t => t.behavior?.mode === 'shuffle')) return;
        const active = room.speakers.flatMap((s, i) => s.in_use && s.online ? [{ ...s, code: 'S' + (i + 1) }] : []);
        for (const { li, item } of nodes.values()) {
            if (item.behavior?.mode !== 'shuffle') continue;
            const levels = li.querySelector('[data-levels]');
            if (!active.length) {
                levels.textContent = 'No active speakers online';
                continue;
            }
            const snapshot = room;
            driftLevels(item.behavior, active.map(driftId), lastLevels).then(values => {
                if (room !== snapshot) return;
                levels.textContent = values.map((v, i) => `${active[i].code} ${Math.round(v * 100)}%`).join(' · ');
            }).catch(() => { levels.textContent = 'Computed levels unavailable'; });
        }
    }

    function animate(t) {
        frame = requestAnimationFrame(animate);
        if (t - lastFrame < 33 || root.querySelector('dialog[open]')) return;
        lastFrame = t;
        const time = now();
        for (const node of nodes.values()) {
            if (node.kind !== 'track' || node === moving?.node || node.marker.hidden) continue;
            const { item, info: { position: point } } = node;
            if (!item.motion && !item.behavior) continue;
            const next = positionAt(item, time);
            if (point.x === next.x && point.y === next.y) continue;
            place(node, next);
            const detail = `${node.info.motion} · ${coordinates(next)}`;
            if (node.detail.textContent !== detail) node.detail.textContent = detail;
        }
        if (time - lastLevels > 0.25) {
            showStacks(stackMarkers(Array.from(nodes.values(), node => node.info)));
            updateLevels();
        }
    }

    function refresh() {
        cancelAnimationFrame(frame);
        render();
        if (!reduced.matches && room.tracks.some(t => t.motion || t.behavior)) {
            frame = requestAnimationFrame(animate);
        }
    }
    reduced.addEventListener('change', refresh);
    return {
        update(snapshot) {
            if (room === snapshot.room) return;
            room = snapshot.room;
            offset = snapshot.server_time - performance.now() / 1000;
            refresh();
        },
        destroy() {
            cancelAnimationFrame(frame);
            reduced.removeEventListener('change', refresh);
        },
    };
}
