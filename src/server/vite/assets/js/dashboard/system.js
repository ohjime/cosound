// Match the admin map's S1 / ♪1 codes, colours and normalized top-left origin.
// Use room_snapshot's grouping and online verdict. Presence says nothing about audio.
function coordinates({ x, y }) {
    return `${Math.round(x * 100)}% across, ${Math.round(y * 100)}% down`;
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

function trackRow(track, index) {
    const path = track.behavior || track.motion;
    const mode = path?.mode ?? (path ? 'sweep' : 'stationary');
    const motion = {
        sweep: 'Sweep', pingpong: 'Back and forth', loop: 'Loop',
        shuffle: 'Speaker drift', stationary: 'Stationary',
    }[mode];
    const position = mode === 'shuffle' ? null : track;
    return {
        code: `♪${index + 1}`, name: track.title, position,
        detail: position ? `${motion} · ${coordinates(track)}` : motion,
        style: 'rounded-full bg-[#ffc284] text-[#10242a]',
    };
}

export function roomInventory(room) {
    const speakers = room.speakers.map(speakerRow);
    const tracks = room.tracks.map(trackRow);
    // Unplaced layers all share the centre by default. Count them at the
    // saved coordinate instead of spreading them across invented positions.
    const markers = new Map();
    for (const { code, name, position, style } of [...speakers, ...tracks]) {
        if (!position) continue;
        const { x, y } = position;
        const key = `${x},${y}`;
        if (!markers.has(key)) markers.set(key, { x, y, code, style, labels: [] });
        markers.get(key).labels.push(`${code} · ${name}`);
    }
    return { speakers, tracks, markers: [...markers.values()] };
}

function renderRows(template, list, rows) {
    const items = rows.map(({ code, name, detail, presence, style }) => {
        const row = template.content.firstElementChild.cloneNode(true);
        const chip = row.querySelector('[data-code]');
        chip.textContent = code;
        chip.className += ` ${style}`;
        row.querySelector('[data-name]').textContent = name;
        row.querySelector('[data-detail]').textContent = detail;
        const badge = row.querySelector('[data-presence]');
        if (presence) {
            badge.textContent = presence;
            badge.classList.add(presence === 'Online' ? 'badge-success' : 'badge-warning');
        } else {
            badge.remove();
        }
        return row;
    });
    list.replaceChildren(...items);
}

export function mountSystem(panel, store) {
    const template = panel.querySelector('[data-room-row]');
    let rendered;
    return store.subscribe((state) => {
        const room = state?.room;
        if (!room || room === rendered) return;
        rendered = room;
        panel.querySelector('[data-room-mode]').textContent = room.enabled ? 'Spatial mix on' : 'Spatial mix off';
        panel.querySelector('[data-no-speakers]').hidden = room.speakers.length > 0;
        panel.querySelector('[data-no-tracks]').hidden = room.tracks.length > 0;

        const { speakers, tracks, markers } = roomInventory(room);
        renderRows(template, panel.querySelector('[data-room-speakers]'), speakers);
        renderRows(template, panel.querySelector('[data-room-tracks]'), tracks);

        const plane = panel.querySelector('[data-room-markers]');
        plane.replaceChildren();
        for (const { code, x, y, style, labels } of markers) {
            const marker = template.content.querySelector('[data-code]').cloneNode();
            marker.className += ` ${style} absolute -translate-x-1/2 -translate-y-1/2 hover:z-10`;
            marker.style.left = `${x * 100}%`;
            marker.style.top = `${y * 100}%`;
            marker.textContent = code;
            marker.title = labels.join('\n');
            if (labels.length > 1) {
                const count = document.createElement('span');
                count.className = 'absolute -top-2 -right-2 rounded bg-white px-1 text-[10px] text-black';
                count.textContent = `×${labels.length}`;
                marker.append(count);
            }
            plane.append(marker);
        }
    });
}
