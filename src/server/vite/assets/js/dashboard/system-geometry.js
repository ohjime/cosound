// Coordinates use the admin map's top-left origin and thousandth precision.
const unit = (n) => Math.max(0, Math.min(1, Math.round(n * 1000) / 1000));
const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
const between = (a, b, t) => ({ x: a.x + t * (b.x - a.x), y: a.y + t * (b.y - a.y) });

export function unitPoint(x, y, { left, top, width, height }) {
    return { x: unit((x - left) / width), y: unit((y - top) / height) };
}

export function movePoint({ x, y }, key, shiftKey) {
    const step = shiftKey ? 0.1 : 0.01;
    switch (key) {
        case 'ArrowLeft': return { x: unit(x - step), y };
        case 'ArrowRight': return { x: unit(x + step), y };
        case 'ArrowUp': return { x, y: unit(y - step) };
        case 'ArrowDown': return { x, y: unit(y + step) };
        default: return null;
    }
}

// Match RoomSweep.from_snapshot. Distance includes the closing edge, so a
// short leg takes proportionally less time. Zero-length legs cost no time.
function loopPoint(points, phase) {
    const lengths = points.map((p, i) => distance(p, points[(i + 1) % points.length]));
    let remaining = phase * lengths.reduce((total, length) => total + length, 0);
    for (const [i, length] of lengths.entries()) {
        if (length && remaining <= length) {
            return between(points[i], points[(i + 1) % points.length], remaining / length);
        }
        remaining -= length;
    }
    return points[0];
}

export function positionAt(track, serverTime) {
    const path = track.behavior ?? track.motion;
    if (path?.mode === 'shuffle') return null;
    const fixed = { x: track.x, y: track.y };
    if (!path || !Number.isFinite(serverTime) || !Number.isFinite(path.start_at) || !(path.seconds > 0)) {
        return fixed;
    }
    const elapsed = Math.max(0, serverTime - path.start_at) / path.seconds;
    if (path.mode === 'loop') return loopPoint(path.points, elapsed % 1);
    if (!path.start || !path.end) return fixed;
    // A sweep holds its endpoint. Pingpong's duration is for one direction.
    const phase = path.mode === 'pingpong' ? 1 - Math.abs(1 - elapsed % 2) : Math.min(1, elapsed);
    return between(path.start, path.end, phase);
}

// Only the two surrounding drift targets are needed. Share the hashes across
// frames and discard old targets as time, seed or the set of speakers changes.
const driftCache = new Map();
const knots = 257;
function targetPower(seed, ids, knot) {
    const key = JSON.stringify([seed, ids, knot]);
    if (!driftCache.has(key)) {
        if (driftCache.size >= 32) driftCache.delete(driftCache.keys().next().value);
        const encoder = new TextEncoder();
        const powers = ids.map(async (id) => {
            const data = encoder.encode(`${seed}:${id}:${knot}`);
            const hash = await crypto.subtle.digest('SHA-256', data);
            return (0.2 + 0.8 * new DataView(hash).getUint32(0) / 2 ** 32) ** 2;
        });
        driftCache.set(key, Promise.all(powers).then((values) => {
            const total = values.reduce((sum, x) => sum + x, 0);
            return values.map((x) => x / total);
        }));
    }
    return driftCache.get(key);
}

// Inputs are active physical group IDs. Interpolate normalized power with
// the receiver's easing, before its equal split across a group's channels.
export async function driftLevels({ seed, start_at, seconds }, speakerIds, serverTime) {
    const phase = (Math.max(0, serverTime - start_at) / seconds) % knots;
    const index = Math.floor(phase);
    const t = phase - index;
    const eased = t * t * (3 - 2 * t);
    const [a, b] = await Promise.all([
        targetPower(seed, speakerIds, index),
        targetPower(seed, speakerIds, (index + 1) % knots),
    ]);
    return a.map((value, i) => Math.sqrt((1 - eased) * value + eased * b[i]));
}

function deviation(p, a, b) {
    const dx = b.x - a.x, dy = b.y - a.y;
    const lengthSquared = dx * dx + dy * dy;
    if (!lengthSquared) return distance(p, a);
    const t = ((p.x - a.x) * dx + (p.y - a.y) * dy) / lengthSquared;
    return distance(p, between(a, b, Math.max(0, Math.min(1, t))));
}

// Leave deliberate vertices alone when possible. For dense freehand strokes,
// repeatedly split at the largest deviation from a chord (Douglas–Peucker
// with a point budget). Keep both ends and the original traversal order.
export function simplifyPath(points) {
    const vertices = points.filter((p, i) => !i || distance(p, points[i - 1]) > 0);
    if (vertices.length > 1 && !distance(vertices.at(-1), vertices[0])) vertices.pop();
    if (vertices.length < 3) return vertices;
    const [a, b] = vertices;
    if (vertices.every((p) => !distance(p, a) || !distance(p, b))) return [a, b];
    if (vertices.length <= 24) return vertices;

    const keep = [0, vertices.length - 1];
    while (keep.length < 24) {
        let best = -1, split, at;
        for (let i = 1; i < keep.length; i++) {
            const start = keep[i - 1], end = keep[i];
            for (let j = start + 1; j < end; j++) {
                if (!distance(vertices[j], vertices[start]) || !distance(vertices[j], vertices[end])) continue;
                const error = deviation(vertices[j], vertices[start], vertices[end]);
                if (error > best) {
                    best = error;
                    split = j;
                    at = i;
                }
            }
        }
        if (keep.length >= 3 && best < 0.001) break;
        keep.splice(at, 0, split);
    }
    return keep.map((i) => vertices[i]);
}

export function pathDraft(points, seconds, mode = 'sweep') {
    if (!Number.isFinite(seconds) || seconds < 1 || seconds > 60) return null;
    const valid = (v) => Number.isFinite(v) && v >= 0 && v <= 1;
    if (points.some(({ x, y }) => !valid(x) || !valid(y))) return null;
    const vertices = simplifyPath(points).map(({ x, y }) => ({ x, y }));
    if (vertices.length < 2) return null;
    if (vertices.length === 2) {
        const [start, end] = vertices;
        return { mode: mode === 'pingpong' ? 'pingpong' : 'sweep', path: { start, end, seconds } };
    }
    return { mode: 'loop', path: { points: vertices, seconds } };
}
