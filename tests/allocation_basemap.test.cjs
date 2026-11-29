// Run the provider document's shipped scripts without loading Google.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = name => fs.readFileSync(path.join(__dirname, "../frontend/templates", name), "utf8");

const ready = {type: "heatshield:basemap-ready"};
const lost = {type: "heatshield:basemap-projection-lost"};

function fixture(readyState = "complete") {
    const state = {messages: [], imports: [], handlers: {}, events: {}, timers: new Map(), world: 16384, lat: 51, lng: -1};
    const json = value => ({textContent: JSON.stringify(value)});
    const bounds = {west: -2, east: -0.5, south: 50.5, north: 51.5};
    const nodes = {
        configuration: json({mapId: "DEMO_MAP_ID", key: "fictional"}),
        "parent-origin": json("https://example.invalid"), "catalogue-bounds": json(bounds),
        map: {dataset: {mode: "basemap"}, clientWidth: 600, clientHeight: 350}, status: {},
    };
    const projection = {
        fromContainerPixelToLatLng(point) {
            if (state.sampleThrows) throw new Error("projection temporarily detached");
            if (state.sampleMissing) return null;
            state.sampledAt = [point.x, point.y];
            const longitude = state.lng + (point.x - nodes.map.clientWidth / 2) * 360 / state.world;
            return {lat: () => state.lat, lng: () => longitude > 180 ? longitude - 360 : longitude};
        },
    };
    class OverlayView {
        setMap() { state.overlay = this; this.onAdd(); this.draw(); }
        getProjection() { return state.projectionMissing ? null : projection; }
    }
    class GoogleMap {
        constructor(canvas, options) { state.options = options; }
        addListener(event, callback) { state.handlers[event] = callback; }
        fitBounds(value, margin) { state.bounds = value; state.margin = margin; }
    }
    class ResizeObserver {
        constructor(fn) { state.resize = fn; }
        observe(el) { assert.equal(el, nodes.map); }
    }
    let nextTimer = 0;
    const window = {
        clearTimeout(id) { state.timers.delete(id); },
        setTimeout(fn, ms) {
            const id = ++nextTimer;
            state.timers.set(id, {fn, ms});
            if (id === 1) state.timeout = fn;
            return id;
        },
        requestAnimationFrame(fn) { state.frame = fn; },
        addEventListener(type, fn) { state.events[type] = fn; },
    };
    const document = {
        readyState,
        getElementById(id) { assert(Object.hasOwn(nodes, id)); return nodes[id]; },
        createElement() { return {}; }, currentScript: {nonce: "fixture"},
        head: {append(script) { state.loader = script; }},
    };
    const parent = {postMessage(message, origin) { state.messages.push([JSON.parse(JSON.stringify(message)), origin]); }};
    const google = {maps: {
        importLibrary: async name => { state.imports.push(name); return {Map: GoogleMap, OverlayView}; },
        Point: class {constructor(x, y) { this.x = x; this.y = y; }},
    }};
    vm.runInNewContext(source("allocation_basemap_runtime.js") + "\n" + source("centre_map_runtime.js"),
        {window, document, parent, google, ResizeObserver, URL, URLSearchParams, performance});
    const tick = () => {
        const [id, timer] = state.timers.entries().next().value;
        state.timers.delete(id);
        timer.fn();
        return timer.ms;
    };
    return {state, window, nodes, bounds, tick};
}

test("neutral provider frame publishes the documented camera projection only after tiles are ready", async () => {
    const {state, window, nodes, bounds} = fixture();
    await window.initCentreMap();
    assert.deepEqual(state.imports, ["maps"]);
    assert.equal(JSON.stringify(state.bounds), JSON.stringify(bounds));
    assert.deepEqual(state.messages, [[ready, "https://example.invalid"]]);
    assert.equal(state.timers.size, 1, "ready alone must not cancel the tile timeout");
    assert.equal(state.options.tilt, 0);
    assert.equal(state.options.heading, 0);
    for (const option of ["tiltInteractionEnabled", "headingInteractionEnabled", "fullscreenControl", "streetViewControl"]) {
        assert.equal(state.options[option], false);
    }
    state.projectionMissing = true;
    state.handlers.tilesloaded();
    state.frame(performance.now());
    assert.equal(state.messages.length, 1);
    state.projectionMissing = false;
    state.overlay.draw();
    assert.equal(state.messages.length, 2, "draw immediately reports the camera before the next animation frame");
    state.frame(performance.now());
    assert.equal(state.timers.size, 0);
    assert.deepEqual(state.sampledAt, [364, 175]);
    assert.deepEqual(state.messages[1], [{
        type: "heatshield:basemap-view", width: 600, height: 350, lat: 51, lng: -1, world: 16384,
    }, "https://example.invalid"]);
    nodes.map.clientWidth = 360;
    state.world *= 2;
    state.lng = 179.9;
    state.resize();
    state.handlers.drag();
    state.handlers.bounds_changed();
    state.frame(performance.now());
    assert.deepEqual(state.sampledAt, [244, 175]);
    assert.deepEqual(state.messages[2][0], {
        type: "heatshield:basemap-view", width: 360, height: 350, lat: 51, lng: 179.9, world: 32768,
    });
    assert.equal(state.messages.length, 3);
    state.world *= Math.SQRT2;
    state.frame(performance.now());
    assert.equal(state.messages.length, 4, "interpolated scale changes without another camera event");
    assert(Math.abs(state.messages[3][0].world - state.world) < 0.000001);
    state.frame(performance.now() + 600);
    assert.equal(state.messages.length, 4, "stable views are not republished");
});

test("a lost projection invalidates once and a bounded local retry restores even an identical view", async () => {
    const {state, window, tick} = fixture();
    await window.initCentreMap();
    state.handlers.tilesloaded();
    const view = state.messages.at(-1);
    state.projectionMissing = true;
    state.overlay.draw();
    state.handlers.drag();
    assert.deepEqual(state.messages.at(-1), [lost, "https://example.invalid"]);
    assert.equal(state.messages.filter(([m]) => m.type === lost.type).length, 1);
    state.projectionMissing = false;
    tick(); // No map event accompanies projection recovery.
    assert.deepEqual(state.messages.at(-1), view);
    assert.equal(state.timers.size, 0);
    state.sampleMissing = true;
    state.overlay.draw();
    let elapsed = 0;
    while (state.timers.size && elapsed < 30000) elapsed += tick();
    assert(elapsed > 0 && elapsed < 30000);
    assert.equal(state.timers.size, 0, "permanent loss must not poll indefinitely");
    state.sampleMissing = false;
    state.handlers.idle();
    assert.deepEqual(state.messages.at(-1), view, "late map events can restore the projection");
});

test("detachment, exceptions and unusable projection measurements withdraw the prior viewport", async () => {
    const {state, nodes, window, tick} = fixture();
    await window.initCentreMap();
    state.handlers.tilesloaded();
    for (const [object, key, invalid] of [[state, "sampleThrows", true], [state, "world", 1], [state, "lat", 88], [nodes.map, "clientWidth", 0]]) {
        const valid = object[key];
        object[key] = invalid;
        state.overlay.draw();
        assert.deepEqual(state.messages.at(-1)[0], lost);
        object[key] = valid;
        state.overlay.draw();
        assert.equal(state.messages.at(-1)[0].type, "heatshield:basemap-view");
    }
    state.overlay.onRemove();
    state.handlers.idle();
    assert.deepEqual(state.messages.at(-1)[0], lost);
    state.projectionMissing = true;
    state.overlay.onAdd(); state.overlay.draw();
    state.projectionMissing = false;
    tick();
    assert.equal(state.messages.at(-1)[0].type, "heatshield:basemap-view");
});

test("a document waits for its load and fences camera messages across pagehide and persisted pageshow", async () => {
    const {state, window} = fixture("loading");
    await window.initCentreMap();
    state.handlers.tilesloaded();
    assert.deepEqual(state.messages, []);
    state.events.pageshow({persisted: false});
    const view = state.messages.at(-1)[0];
    assert.equal(view.type, "heatshield:basemap-view");
    assert.deepEqual(state.messages.map(([data]) => data), [ready, view]);
    state.events.pagehide({persisted: true});
    state.overlay.draw(); state.handlers.bounds_changed();
    assert.deepEqual(state.messages.at(-1)[0], lost);
    state.events.pageshow({persisted: true});
    state.events.pageshow({persisted: true});
    assert.deepEqual(state.messages.map(([data]) => data), [ready, view, lost, ready, view]);
});

test("a coalesced resize or settled camera provides a fresh sample even at the previous size", async () => {
    const {state, window} = fixture();
    await window.initCentreMap();
    state.handlers.tilesloaded();
    const original = state.messages.at(-1);
    const count = state.messages.length;
    // The parent saw 600 -> 400 -> 600, but the provider sees only the final
    // width and cannot know whether the parent discarded its earlier view.
    state.resize();
    assert.deepEqual(state.messages.slice(count), [original]);
    state.overlay.draw(); state.handlers.drag(); state.frame(performance.now());
    assert.equal(state.messages.length, count + 1);
    state.handlers.idle();
    assert.deepEqual(state.messages.slice(count + 1), [original]);
    assert.equal(state.timers.size, 0);
});

for (const reason of ["authentication", "script", "timeout"]) {
    test(reason + " failure sends a fixed fallback signal and suppresses late projections", async () => {
        const {state, window} = fixture();
        await window.initCentreMap();
        if (reason === "authentication") window.gm_authFailure();
        if (reason === "script") state.loader.onerror();
        if (reason === "timeout") state.timeout();
        state.handlers.tilesloaded();
        state.frame();
        assert.deepEqual(state.messages, [[ready, "https://example.invalid"],
            [{type: "heatshield:basemap-unavailable"}, "https://example.invalid"]]);
    });
}
