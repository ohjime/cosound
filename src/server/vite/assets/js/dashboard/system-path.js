import { movePoint, pathDraft, positionAt, simplifyPath, unitPoint } from './system-geometry.js';

export function setPoint(root, { x, y }) {
    root.querySelector('[data-x]').value = Number((100 * x).toFixed(3));
    root.querySelector('[data-y]').value = Number((100 * y).toFixed(3));
}

export function readPoint(root) {
    const x = root.querySelector('[data-x]'), y = root.querySelector('[data-y]');
    return x.reportValidity() && y.reportValidity()
        ? { x: x.valueAsNumber / 100, y: y.valueAsNumber / 100 } : null;
}

function plot(circle, point) {
    circle.setAttribute('cx', point.x * 100);
    circle.setAttribute('cy', point.y * 100);
}

// No access to the store or command endpoints. Only Save returns a new path.
export function createPathEditor(dialog, reduced, finish) {
    const find = key => dialog.querySelector(`[data-${key}]`);
    const canvas = find('canvas'), dots = find('vertices'), marker = find('preview-marker');
    const duration = find('duration'), mode = find('line-mode'), preview = find('preview');
    const status = find('preview-status');
    const draft = () => pathDraft(points, duration.valueAsNumber, mode.value);
    let points, cursor, stroke, frame, step;

    function aim(point) {
        cursor = point;
        setPoint(dialog, point);
        plot(find('cursor'), point);
        find('aim').textContent = `${find('x').value}% across, ${find('y').value}% down`;
    }

    function draw(vertices) {
        const line = vertices.length >= 3 ? [...vertices, vertices[0]] : vertices;
        find('line').setAttribute('points', line.map(p => `${100 * p.x},${100 * p.y}`).join(' '));
    }

    function stopPreview() {
        cancelAnimationFrame(frame);
        frame = null;
        step = 0;
        preview.textContent = 'Preview';
        marker.setAttribute('visibility', 'hidden');
        status.textContent = 'Save keeps a draft here until you apply it.';
    }

    function render() {
        stopPreview();
        draw(points);
        dots.replaceChildren(...points.map((point, i) => {
            const circle = document.createElementNS(dots.namespaceURI, 'circle');
            circle.setAttribute('r', i ? '1.2' : '1.8');
            plot(circle, point);
            return circle;
        }));
        const n = points.length;
        find('point-count').textContent = `${n} point${n === 1 ? '' : 's'}${n >= 3 ? ' · Loop' : ''}`;
        find('line-type').hidden = n >= 3;
        find('duration-label').textContent = n >= 3 ? 'Seconds per lap'
            : mode.value === 'pingpong' ? 'Seconds each way' : 'Seconds';
        find('clear').disabled = find('undo').disabled = !n || !!stroke;
        preview.disabled = find('save-path').disabled = n < 2 || !!stroke;
    }

    function add(point) {
        if (!point || stroke) return;
        aim(point);
        points = simplifyPath([...points, point]);
        render();
    }

    function sample(event) {
        const point = unitPoint(event.clientX, event.clientY, canvas.getBoundingClientRect());
        const last = stroke.samples.at(-1);
        // Ignore small tremors during taps. Bound raw samples during long drags.
        if (last && Math.hypot(last.x - point.x, last.y - point.y) < 0.01) return;
        aim(point);
        stroke.samples.push(point);
        if (stroke.samples.length >= 512) stroke.samples = simplifyPath(stroke.samples);
        draw([...points, ...stroke.samples]);
    }

    canvas.onpointerdown = event => {
        if (stroke || !event.isPrimary || event.button !== 0) return;
        canvas.focus({ preventScroll: true });
        canvas.setPointerCapture(event.pointerId);
        stroke = { id: event.pointerId, samples: [] };
        render();
        sample(event);
    };
    canvas.onpointermove = event => {
        if (stroke?.id === event.pointerId) sample(event);
    };
    canvas.onpointerup = event => {
        if (stroke?.id !== event.pointerId) return;
        sample(event);
        points = simplifyPath([...points, ...stroke.samples]);
        stroke = null;
        render();
    };
    canvas.onlostpointercapture = event => {
        if (stroke?.id !== event.pointerId) return;
        stroke = null;
        render();
    };
    canvas.onkeydown = event => {
        const next = movePoint(cursor, event.key, event.shiftKey);
        if (next) aim(next);
        else if (event.key === 'Enter' || event.key === ' ') add(cursor);
        else return;
        event.preventDefault();
    };
    find('add-point').onsubmit = event => {
        event.preventDefault();
        add(readPoint(dialog));
    };
    find('undo').onclick = () => {
        points.pop();
        if (points.length) aim(points.at(-1));
        render();
    };
    find('clear').onclick = () => {
        points = [];
        render();
        canvas.focus();
    };
    mode.onchange = duration.oninput = render;

    preview.onclick = () => {
        if (frame != null) return stopPreview();
        if (!duration.reportValidity()) return;
        const { path, mode } = draft();
        marker.setAttribute('visibility', 'visible');
        if (reduced.matches) {
            plot(marker, points[step]);
            status.textContent = `Preview point ${step + 1} of ${points.length}.`;
            preview.textContent = 'Next';
            step = (step + 1) % points.length;
            return;
        }
        const start_at = performance.now() / 1000;
        const track = { behavior: { ...path, mode, start_at } };
        preview.textContent = 'Stop';
        function tick(t) {
            const now = t / 1000;
            if (reduced.matches || now - start_at >= path.seconds * (mode === 'pingpong' ? 2 : 1)) {
                return stopPreview();
            }
            plot(marker, positionAt(track, now));
            frame = requestAnimationFrame(tick);
        }
        tick(performance.now());
    };

    function close(result) {
        stopPreview();
        stroke = null;
        dialog.close();
        finish(result);
    }
    find('save-path').onclick = () => {
        if (!duration.reportValidity()) return;
        const result = draft();
        if (result) close(result);
    };
    find('cancel').onclick = () => close();
    dialog.oncancel = event => {
        event.preventDefault();
        close();
    };

    return {
        open(speakers, previous) {
            const path = previous?.path;
            points = path?.points?.slice() ?? (path?.start ? [path.start, path.end] : []);
            duration.value = path?.seconds ?? 6;
            mode.value = previous?.mode === 'pingpong' ? 'pingpong' : 'sweep';
            const landmarks = find('landmarks');
            landmarks.replaceChildren();
            speakers.forEach((speaker, index) => {
                if (!speaker.in_use) return;
                const chip = document.createElement('span');
                chip.className = 'absolute -translate-1/2 rounded bg-[#8dd8df] px-1 font-mono text-xs text-black opacity-75';
                chip.style.left = `${100 * speaker.x}%`;
                chip.style.top = `${100 * speaker.y}%`;
                chip.textContent = `S${index + 1}`;
                landmarks.append(chip);
            });
            aim(points.at(-1) ?? { x: 0.5, y: 0.5 });
            render();
            dialog.showModal();
            canvas.focus({ preventScroll: true });
        },
        destroy: stopPreview,
    };
}
