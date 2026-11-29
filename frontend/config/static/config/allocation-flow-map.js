// The opaque map frame publishes only its own viewport. All allocations are drawn here.
(() => {
    const host = document.querySelector("[data-allocation-basemap]");
    if (!host || !window.ResizeObserver) return;
    const workspace = host.closest(".closure-impact");
    const panels = [...workspace.querySelectorAll("[data-plan]")];
    const limit = 85.05112878; // Latitude limit of the square Google road basemap.
    const ns = "http://www.w3.org/2000/svg";
    const svg = (name, attributes = {}) => {
        const node = document.createElementNS(ns, name);
        for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
        return node;
    };
    const frame = document.createElement("iframe");
    frame.title = "Interactive geographical basemap";
    frame.setAttribute("sandbox", "allow-scripts");
    frame.referrerPolicy = "no-referrer";
    const overlay = svg("svg", {class: "ci-flow-overlay", "aria-hidden": "true", focusable: "false"});
    const defs = svg("defs");
    const arrow = svg("marker", {id: "ci-basemap-arrow", viewBox: "0 0 10 10", refX: 9, refY: 5,
        orient: "auto", markerWidth: 10, markerHeight: 10, markerUnits: "userSpaceOnUse"});
    arrow.append(svg("path", {d: "M0 0 L10 5 L0 10 L3 5 Z", class: "ci-arrow"}));
    defs.append(arrow);
    const ink = svg("g");
    overlay.append(defs, ink);

    // Google's north-up Mercator world has longitude spanning exactly one world width.
    // The frame measures this scale in CSS pixels through Google's container projection.
    const mercatorY = lat => -Math.asinh(Math.tan(lat * Math.PI / 180)) / (2 * Math.PI);
    const wrap = degrees => ((degrees + 180) % 360 + 360) % 360 - 180;
    function project(point, view) {
        return {...point,
            x: view.width / 2 + wrap(point.lng - view.lng) * view.world / 360,
            y: view.height / 2 + (mercatorY(point.lat) - mercatorY(view.lat)) * view.world};
    }
    function draw(points, view) {
        const located = points.filter(p => Math.abs(p.lat) <= limit).map(p => project(p, view));
        const source = located.find(p => p.key === "S");
        const drawing = document.createDocumentFragment();
        const labels = [];
        let visible = 0;
        function forCopies(left, right, paint) {
            const first = Math.ceil(-right / view.world);
            const last = Math.floor((view.width - left) / view.world);
            for (let copy = first; copy <= last; copy++) paint(copy * view.world);
        }
        if (source) {
            for (const dest of located) {
                if (!dest.count) continue;
                const dx = wrap(dest.lng - source.lng) * view.world / 360;
                const dy = dest.y - source.y;
                if (Math.max(source.y, dest.y) < -20 || Math.min(source.y, dest.y) > view.height + 20) continue;
                const end = source.x + dx;
                forCopies(Math.min(source.x, end) - 20, Math.max(source.x, end) + 20, shift => {
                    const x = source.x + shift;
                    const length = Math.hypot(dx, dy);
                    // A loop keeps an allocation visible when centres share a map pixel.
                    const fraction = 1 - Math.min(5 / length, .18);
                    const d = length < 1
                        ? `M ${x} ${source.y-4} c -18 -24 24 -24 5 -1`
                        : `M ${x} ${source.y} l ${dx * fraction} ${dy * fraction}`;
                    drawing.append(svg("path", {d, fill: "none", class: "ci-connection",
                        "stroke-width": 1.4 + Math.sqrt(dest.count), "marker-end": "url(#ci-basemap-arrow)",
                        "data-flow-to": dest.key, "data-count": dest.count}));
                });
            }
        }
        for (const point of located) {
            if (point.y < -4 || point.y > view.height + 4) continue;
            forCopies(point.x - 4, point.x + 4, shift => {
                const x = point.x + shift, y = point.y;
                const sourceMarker = point.key === "S";
                const group = svg("g", {"data-flow-centre": point.key, class: "ci-map-label " +
                    (sourceMarker ? "ci-source-label" : point.count ? "ci-incoming-label" : "")});
                group.append(svg("circle", {cx: x, cy: y, r: sourceMarker ? 5 : 3.5,
                    class: sourceMarker ? "ci-flow-dot ci-flow-source-dot" : "ci-flow-dot"}));
                const text = sourceMarker ? "Source" : point.key + " +" + point.count;
                const width = Math.max(48, text.length * 7 + 9);
                // Place labels near their true dots. The key always lists every centre,
                // including when a tightly packed viewport has no room for another label.
                const fits = (lx, ly) => lx >= 0 && lx + width < view.width && ly >= 0 && ly + 20 < view.height - 32 &&
                    (ly + 20 < view.height - 144 || lx + width < view.width - 60) &&
                    !labels.some(l => lx < l.right + 2 && lx + width > l.x - 2 && ly < l.y + 22 && ly + 22 > l.y);
                let placed = false;
                for (const dy of [-23, 5, -46, 28, -69, 51, -92, 74]) {
                    for (const dx of [6, -width - 6, 12 + width, -2 * width - 12]) {
                        const lx = x + dx, ly = y + dy;
                        if (!fits(lx, ly)) continue;
                        labels.push({x: lx, y: ly, right: lx + width});
                        const lineX = Math.max(lx, Math.min(x, lx + width));
                        const lineY = Math.max(ly, Math.min(y, ly + 20));
                        const label = svg("text", {x: lx + width / 2, y: ly + 10, "text-anchor": "middle"});
                        label.textContent = text;
                        group.append(svg("path", {d: `M ${x} ${y} L ${lineX} ${lineY}`, class: "ci-leader", fill: "none"}),
                            svg("rect", {x: lx, y: ly, width, height: 20, rx: sourceMarker ? 3 : 10}), label);
                        placed = true;
                        break;
                    }
                    if (placed) break;
                }
                drawing.append(group);
                visible++;
            });
        }
        ink.replaceChildren(drawing);
        return visible;
    }

    const parts = panels.map(panel => ({
        panel, slot: panel.querySelector(".ci-basemap-slot"), actions: panel.querySelector(".ci-flow-actions"),
        notice: panel.querySelector("[data-map-notice]"),
        points: [...panel.querySelectorAll("[data-flow-key]")].map(({dataset: p}) => ({
            key: p.flowKey, lat: Number(p.lat), lng: Number(p.lng), count: Number(p.incoming)
        }))
    }));
    let camera, selected, lastView, lastPlan, timeout, visibility;
    let visible = 0, animation = 0, schematic = false, started = false, failed = false;
    let documentState = "loading", wasLive = false, recoveryExpired = false;
    function stopTimer() {
        window.clearTimeout(timeout);
        timeout = undefined;
    }
    function waitForProjection() {
        if (timeout !== undefined || recoveryExpired) return;
        timeout = window.setTimeout(() => {
            timeout = undefined;
            if (!wasLive) {
                unavailable();
                return;
            }
            // Leave the same frame sized and listening for a late, matching view.
            recoveryExpired = true;
            update();
        }, wasLive ? 5000 : 20000);
    }
    function notice(element, message) {
        element.hidden = !message;
        if (element.textContent !== message) element.textContent = message;
    }
    function update() {
        const plan = parts.find(p => !p.panel.hidden);
        if (!plan) return;
        if (selected !== plan && selected) {
            selected.slot.removeAttribute("data-map-sized");
            selected.slot.removeAttribute("data-map-live");
            selected.slot.removeAttribute("data-map-recovering");
        }
        selected = plan;
        const enhanced = started && !failed;
        plan.slot.toggleAttribute("data-map-sized", enhanced && !schematic);
        const rect = plan.slot.getBoundingClientRect();
        const origin = workspace.getBoundingClientRect();
        if (enhanced && !schematic) {
            host.style.transform = `translate(${rect.left - origin.left}px, ${rect.top - origin.top}px)`;
            host.style.width = rect.width + "px";
            host.style.height = rect.height + "px";
            // Discard the measurement itself. Returning to the previous size
            // does not establish that the map still has the previous camera.
            if (camera && (Math.abs(camera.width - rect.width) > 1 || Math.abs(camera.height - rect.height) > 1)) {
                camera = null;
            }
            if (!camera) waitForProjection();
        }
        const live = Boolean(enhanced && !schematic && camera);
        const recovering = enhanced && !schematic && documentState === "ready" && wasLive && !camera && !recoveryExpired;
        plan.slot.toggleAttribute("data-map-live", live);
        plan.slot.toggleAttribute("data-map-recovering", recovering);
        host.toggleAttribute("data-live", live);
        host.toggleAttribute("data-map-recovering", recovering);
        host.setAttribute("aria-hidden", String(!live));
        frame.tabIndex = live ? 0 : -1;
        if (live && (camera !== lastView || lastPlan !== plan)) {
            visible = draw(plan.points, camera);
            lastView = camera;
            lastPlan = plan;
            wasLive = true;
            recoveryExpired = false;
            stopTimer();
        } else if (!live && lastView) {
            // Remove old anchors immediately on resize. Wait for a projection
            // measured in the new CSS-pixel viewport before replacing them.
            ink.replaceChildren();
            lastView = null;
        }
        plan.actions.hidden = !(enhanced && wasLive && (schematic || !recoveryExpired));
        const toggle = plan.actions.querySelector("[data-toggle-map]");
        const label = schematic ? "Show interactive map" : "Show schematic";
        if (toggle.textContent !== label) toggle.textContent = label;
        plan.actions.querySelector("[data-focus-map]").hidden = !live;
        let message = "";
        if ((failed || recoveryExpired) && plan.points.length) message = "Interactive map unavailable. Showing the schematic.";
        else if (live && plan.points.some(p => Math.abs(p.lat) > limit)) message = "The schematic includes the centres beyond the basemap’s latitude range.";
        else if (live && !visible) message = "No centre positions in this map view. Pan or zoom, or show the schematic.";
        notice(plan.notice, message);
    }
    function schedule() {
        if (!animation) animation = window.requestAnimationFrame(() => {
            animation = 0;
            update();
        });
    }
    function unavailable() {
        failed = true;
        camera = null;
        host.hidden = true;
        stopTimer();
        update();
    }
    window.addEventListener("message", event => {
        if (!started || failed || !frame.contentWindow || event.source !== frame.contentWindow || event.origin !== "null") return;
        const view = event.data;
        if (!view || typeof view !== "object" || Array.isArray(view)) return;
        if (view.type === "heatshield:basemap-unavailable" && Object.keys(view).length === 1) {
            // A queued failure from the outgoing document must not disable
            // its replacement. The deadline also covers a frame that never starts.
            if (documentState === "ready" || !wasLive) unavailable();
            return;
        }
        // WindowProxy survives navigation. A new document announces readiness
        // after load, ahead of any of its measurements on the same channel.
        if (view.type === "heatshield:basemap-ready" && Object.keys(view).length === 1) {
            if (documentState === "loaded") documentState = "ready";
            return;
        }
        if (documentState !== "ready") return;
        if (view.type === "heatshield:basemap-projection-lost" && Object.keys(view).length === 1) {
            camera = null;
            update();
            return;
        }
        if (view.type !== "heatshield:basemap-view" || Object.keys(view).length !== 6 ||
            ![view.width, view.height, view.lat, view.lng, view.world].every(Number.isFinite) ||
            view.width <= 0 || view.width > 32768 || view.height <= 0 || view.height > 32768 ||
            Math.abs(view.lat) > limit || Math.abs(view.lng) > 180 || view.world < 128 || view.world > 256 * 2**30) return;
        if (camera && ["width", "height", "lat", "lng", "world"].every(key => camera[key] === view[key])) return;
        camera = view;
        // The provider already sampled its projection in draw(). Paint this
        // camera now rather than adding a second animation-frame delay.
        update();
    });
    for (const plan of parts) {
        plan.actions.querySelector("[data-toggle-map]").addEventListener("click", () => {
            schematic = !schematic;
            if (schematic) {
                // A user-selected schematic has no outstanding need for a projection.
                stopTimer();
                recoveryExpired = false;
            }
            schedule();
        });
        plan.actions.querySelector("[data-focus-map]").addEventListener("click", () => frame.focus());
    }
    const resize = new ResizeObserver(update);
    resize.observe(workspace);
    const changes = new MutationObserver(schedule);
    for (const plan of parts) {
        changes.observe(plan.panel, {attributes: true, attributeFilter: ["hidden"]});
        resize.observe(plan.panel);
        resize.observe(plan.slot);
    }
    workspace.addEventListener("toggle", schedule, true);
    window.addEventListener("resize", update);
    frame.addEventListener("error", unavailable);
    frame.addEventListener("load", () => {
        documentState = "loaded";
        camera = null;
        update();
    });
    function start() {
        if (started) return;
        started = true;
        visibility?.disconnect();
        host.hidden = false;
        update(); // Give the basemap its real size before provider initialisation.
        frame.src = host.dataset.allocationBasemap;
        host.append(frame, overlay);
    }
    // Both plans have the same locations. Leave empty and polar-only maps as schematics.
    if (!parts.some(plan => plan.points.some(p => Math.abs(p.lat) <= limit))) return;
    if (window.IntersectionObserver) {
        visibility = new window.IntersectionObserver(entries => {
            const current = parts.find(plan => !plan.panel.hidden);
            if (entries.some(entry => entry.target === current?.slot && entry.isIntersecting)) start();
        });
        for (const plan of parts) visibility.observe(plan.slot);
    } else {
        start();
    }
})();
