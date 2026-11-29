// Exercise the shipped first-party overlay with a simulated opaque iframe and viewport.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const source = fs.readFileSync(path.join(__dirname, "../frontend/config/static/config/allocation-flow-map.js"), "utf8");

class Element {
    constructor(tag = "div") {
        this.tag = tag;
        this.children = [];
        this.attrs = {};
        this.dataset = {};
        this.style = {};
        this.queries = new Map();
        this.listeners = new Map();
        this.hidden = false;
    }
    setAttribute(key, value) { this.attrs[key] = String(value); }
    removeAttribute(key) { delete this.attrs[key]; }
    toggleAttribute(key, enabled) { if (enabled) this.setAttribute(key, ""); else this.removeAttribute(key); }
    append(...children) { this.children.push(...children); }
    replaceChildren(fragment) { this.children = fragment?.children || []; }
    querySelectorAll(key) { return this.queries.get(key) || []; }
    querySelector(key) { return this.querySelectorAll(key)[0]; }
    select(key, ...nodes) { this.queries.set(key, nodes); }
    addEventListener(type, handler) { this.listeners.set(type, handler); }
    fire(type, event) { this.listeners.get(type)?.(event); }
    getBoundingClientRect() { return this.rect; }
    focus() { this.focused = true; }
    findAll(predicate) {
        return [...(predicate(this) ? [this] : []), ...this.children.flatMap(child => child.findAll(predicate))];
    }
}

const seeds = [
    ["S", 0, 0, 0], ["D1", 0, 10, 4], ["D2", 10, 0, 1], ["D3", 0, -5, 0],
];
const camera = {type: "heatshield:basemap-view", width: 600, height: 400, lat: 0, lng: 0, world: 3600};
const ready = {type: "heatshield:basemap-ready"};
function setup(points = seeds, lazy = false, deferLoad = false) {
    const workspace = new Element(), host = new Element();
    host.hidden = true;
    host.closest = () => workspace;
    host.dataset.allocationBasemap = "/maps/allocation-basemap/";
    workspace.rect = {left: 40, top: 10};
    const slots = [], actions = [], notices = [];
    const plans = [0, 1].map(index => {
        const plan = new Element(), slot = new Element(), controls = new Element(), notice = new Element();
        slot.rect = {left: 60, top: 320 + index * 80, width: 600, height: 400};
        plan.hidden = index !== 0;
        plan.select(".ci-basemap-slot", slot);
        plan.select(".ci-flow-actions", controls);
        plan.select("[data-map-notice]", notice);
        controls.select("[data-toggle-map]", new Element("button"));
        controls.select("[data-focus-map]", new Element("button"));
        plan.select("[data-flow-key]", ...points.map(([key, lat, lng, count]) => {
            const item = new Element("g");
            item.dataset = {flowKey: key, lat: String(lat), lng: String(lng), incoming: String(index && key === "D1" ? 1 : count)};
            return item;
        }));
        slots.push(slot); actions.push(controls); notices.push(notice);
        return plan;
    });
    workspace.select("[data-plan]", ...plans);
    let frame, request, mutation, resize, intersect;
    let clock = 0, timerId = 0;
    const timers = new Map();
    const window = new Element("window");
    class ResizeObserver {
        constructor(fn) { resize = fn; }
        observe() {}
    }
    class MutationObserver {
        constructor(fn) { mutation = fn; }
        observe() {}
    }
    window.ResizeObserver = ResizeObserver;
    if (lazy) window.IntersectionObserver = class {
        constructor(fn) { intersect = fn; }
        observe() {}
        disconnect() { intersect = undefined; }
    };
    window.setTimeout = (fn, delay) => {
        timers.set(++timerId, {fn, due: clock + delay});
        return timerId;
    };
    window.clearTimeout = id => timers.delete(id);
    window.requestAnimationFrame = fn => { request = fn; return 1; };
    const document = {
        querySelector: () => host,
        createElement(tag) {
            assert.equal(tag, "iframe");
            assert.equal(frame, undefined, "One browsing context across all plans");
            frame = new Element(tag);
            frame.contentWindow = {postMessage() { assert.fail("Parent sent data into the provider frame"); }};
            return frame;
        },
        createElementNS: (_, tag) => new Element(tag),
        createDocumentFragment: () => new Element("fragment"),
    };
    vm.runInNewContext(source, {window, document, ResizeObserver, MutationObserver});
    function flush() { if (request) { const next = request; request = null; next(); } }
    function message(data, origin = "null", sender = frame.contentWindow) {
        window.fire("message", {origin, source: sender, data});
    }
    function completeLoad() {
        frame.fire("load");
        message(ready);
    }
    if (frame.src && !deferLoad) completeLoad();
    function nextDeadline() { return Math.min(...[...timers.values()].map(timer => timer.due)); }
    function advance(ms) {
        const end = clock + ms;
        while (nextDeadline() <= end) {
            clock = nextDeadline();
            for (const [id, timer] of timers) {
                if (timer.due !== clock) continue;
                timers.delete(id);
                timer.fn();
            }
            flush();
        }
        clock = end;
    }
    return {host, frame, slots, plans, notices, actions,
        cameraNow: message,
        resizeNow(width) { slots.forEach(slot => slot.rect.width = width); resize(); },
        send(...args) { message(...args); flush(); },
        resize(width) { slots.forEach(slot => slot.rect.width = width); resize(); flush(); },
        choose(index) { plans.forEach((p,i) => p.hidden = i !== index); mutation(); flush(); },
        toggle(index) { actions[index].querySelector("[data-toggle-map]").fire("click"); flush(); },
        enter(index, shown = true) {
            const loading = !frame.src;
            intersect?.([{target: slots[index], isIntersecting: shown}]);
            if (loading && frame.src && !deferLoad) completeLoad();
            flush();
        },
        advance,
        remaining() { return nextDeadline() - clock; },
        timerActive() { return timers.size !== 0; },
        expire() { if (timers.size) advance(nextDeadline() - clock); },
        anchor(key) { return host.findAll(n => n.attrs["data-flow-centre"] === key).map(g => g.children[0].attrs); },
        edges(key) { return host.findAll(n => n.attrs["data-flow-to"] === key).map(n => n.attrs); },
    };
}

test("a camera update paints before another animation frame; duplicate data leaves ink intact and resizing clears stale ink", () => {
    const s = setup();
    s.cameraNow(camera);
    const before = s.host.findAll(n => n.attrs["data-flow-centre"] === "S")[0];
    assert(before, "first camera is applied synchronously");
    s.cameraNow({...camera});
    assert.equal(s.host.findAll(n => n.attrs["data-flow-centre"] === "S")[0], before);
    s.cameraNow({...camera, lng: 5});
    assert.equal(s.anchor("S")[0].cx, "250");
    s.resizeNow(400);
    assert.equal(s.slots[0].attrs["data-map-live"], undefined);
    assert.equal(s.anchor("S").length, 0, "stale anchors are never displayed with the new dimensions");
    s.cameraNow({...camera, width: 400});
    assert.equal(s.anchor("S")[0].cx, "200");
});

test("reloading the same provider iframe invalidates the previous document's projection", () => {
    const s = setup();
    s.send(camera);
    assert.equal(s.anchor("S")[0].cx, "300");
    s.frame.fire("load"); // The iframe keeps its WindowProxy across document reloads.
    assert.equal(s.anchor("S").length, 0, "clear old ink synchronously on reload");
    assert.equal(s.slots[0].attrs["data-map-live"], undefined);
    assert.equal(s.frame.tabIndex, -1);
    assert.equal(s.timerActive(), true, "bound the wait for the new document");
    s.choose(1);
    assert.equal(s.anchor("S").length, 0, "a plan switch cannot resurrect the old camera");
    s.send(ready, "https://heatshield.invalid");
    s.send(ready, "null", {});
    s.send({...ready, extra: true});
    s.send({type: "heatshield:basemap-unavailable"}); // A queued failure from the outgoing document.
    s.send(camera); // A queued message sent before the new document was ready.
    assert.equal(s.anchor("S").length, 0);
    s.send(ready);
    assert.equal(s.anchor("S").length, 0, "readiness alone supplies no geometry");
    s.send({...camera, lng: 5});
    assert.equal(s.anchor("S")[0].cx, "250");
    assert.equal(s.edges("D1")[0]["data-count"], "1");
    assert.equal(s.timerActive(), false);
    s.send(ready);
    assert.equal(s.anchor("S")[0].cx, "250", "duplicate ready must not flicker a live map");
});

test("the first document cannot supply geometry before its native load and ready signal", () => {
    const s = setup(seeds, false, true);
    s.send(ready);
    s.send(camera);
    assert.equal(s.anchor("S").length, 0);
    s.frame.fire("load");
    s.send(camera);
    assert.equal(s.anchor("S").length, 0);
    s.send(ready);
    s.send(camera);
    assert.equal(s.anchor("S")[0].cx, "300");
});

test("only a trusted projection-loss signal clears ink; an identical fresh camera restores it", () => {
    const s = setup();
    const lost = {type: "heatshield:basemap-projection-lost"};
    s.send(camera);
    s.send(lost, "https://heatshield.invalid");
    s.send(lost, "null", {});
    s.send({...lost, extra: true});
    assert.equal(s.anchor("S").length, 1);
    s.cameraNow(lost);
    assert.equal(s.anchor("S").length, 0, "never retain stale allocation geometry");
    assert.equal(s.slots[0].attrs["data-map-live"], undefined);
    assert.equal(s.slots[0].attrs["data-map-recovering"], "", "retain the map without stale ink");
    assert.equal(s.notices[0].hidden, true, "a brief loss does not flash a failure notice");
    assert.equal(s.timerActive(), true);
    s.send({...camera, lat: NaN});
    assert.equal(s.anchor("S").length, 0);
    s.send({...camera});
    assert.equal(s.anchor("S")[0].cx, "300");
    assert.equal(s.slots[0].attrs["data-map-live"], "");
    assert.equal(s.slots[0].attrs["data-map-recovering"], undefined);
    assert.equal(s.timerActive(), false);
    assert.equal(s.notices[0].hidden, true);
});

test("resize after a live view has a bounded recovery deadline and announces the schematic", () => {
    const s = setup();
    s.send(camera);
    assert.equal(s.timerActive(), false);
    s.resizeNow(480);
    assert.equal(s.anchor("S").length, 0);
    assert.equal(s.host.attrs["data-map-recovering"], "");
    const deadline = s.remaining();
    assert(Number.isFinite(deadline) && deadline > 0, "a live map resize arms recovery");
    s.advance(deadline / 2);
    s.send({...camera, lng: 2}); // Still measured at the previous size.
    s.resize(480); // Layout can notify more than once for the same geometry.
    s.choose(1);
    assert.equal(s.anchor("S").length, 0);
    s.advance(deadline / 2);
    assert.equal(s.slots[1].attrs["data-map-live"], undefined);
    assert.equal(s.host.attrs["data-map-recovering"], undefined);
    assert.equal(s.slots[1].attrs["data-map-recovering"], undefined);
    assert.equal(s.host.hidden, false, "retain iframe layout for late camera recovery");
    assert.equal(s.frame.tabIndex, -1);
    assert.equal(s.notices[1].hidden, false);
    assert.match(s.notices[1].textContent, /schematic/i);
    assert.equal(s.timerActive(), false, "no retry loop for a stalled provider");
    s.send({...camera, lng: 2});
    assert.equal(s.anchor("S").length, 0, "a delayed old-size camera cannot restore the map");
    s.send({...camera, width: 480, lng: 2});
    assert.equal(s.anchor("S")[0].cx, "220", "a fresh projection restores the right plan after fallback");
    assert.equal(s.edges("D1")[0]["data-count"], "1");
    assert.equal(s.notices[1].hidden, true);
});

test("returning to the original size cannot resurrect the pre-resize projection", () => {
    const s = setup();
    s.send(camera);
    s.resize(480);
    s.resize(600);
    assert.equal(s.anchor("S").length, 0);
    assert.equal(s.timerActive(), true);
    s.send({...camera});
    assert.equal(s.anchor("S")[0].cx, "300");
    assert.equal(s.timerActive(), false);
});

test("choosing the schematic pauses recovery notices until the interactive map is requested", () => {
    for (const recoversWhileHidden of [true, false]) {
        const s = setup();
        s.send(camera);
        s.send({type: "heatshield:basemap-projection-lost"});
        const deadline = s.remaining();
        s.toggle(0);
        if (recoversWhileHidden) s.send({...camera, lng: 5});
        s.advance(deadline * 2);
        assert.equal(s.notices[0].hidden, true, "user-selected schematic is not an error");
        assert.equal(s.anchor("S").length, 0);
        s.toggle(0);
        if (recoversWhileHidden) {
            assert.equal(s.anchor("S")[0].cx, "250");
            assert.equal(s.timerActive(), false);
        } else {
            assert.equal(s.anchor("S").length, 0);
            assert.equal(s.timerActive(), true, "allow bounded recovery on returning to the map");
            s.expire();
            assert.match(s.notices[0].textContent, /schematic/i);
        }
    }
});

test("waiting offscreen never starts a map or a failure timer; the currently shown section starts it once", () => {
    const s = setup(seeds, true);
    s.enter(0, false);
    s.enter(1); // A stale visibility event for the hidden plan.
    s.expire(); // Even beyond the nominal timeout there is no loading timer to fire.
    s.send(camera);
    assert.equal(s.frame.src, undefined);
    assert.equal(s.timerActive(), false);
    assert.equal(s.host.children.length, 0);
    s.choose(1);
    s.enter(1);
    assert.equal(s.frame.src, "/maps/allocation-basemap/");
    assert.equal(s.timerActive(), true);
    assert.equal(s.host.children.filter(c => c.tag === "iframe").length, 1);
    assert.equal(s.host.style.width, "600px");
    s.send(camera);
    assert.equal(s.timerActive(), false);
    assert.equal(s.slots[1].attrs["data-map-live"], "");
    s.enter(1); s.choose(0); s.enter(0);
    assert.equal(s.host.children.filter(c => c.tag === "iframe").length, 1);
    for (const points of [[], [["S",90,0,0]]]) {
        const absent = setup(points, true);
        absent.enter(0);
        assert.equal(absent.frame.src, undefined);
        assert.equal(absent.timerActive(), false);
    }
});

test("only a complete bounded viewport from this opaque frame enables the map", () => {
    const s = setup();
    assert.equal(s.frame.attrs.sandbox, "allow-scripts");
    assert.equal(s.frame.referrerPolicy, "no-referrer");
    assert.equal(s.frame.src, "/maps/allocation-basemap/");
    assert.equal(s.frame.children.length, 0);
    s.send(camera, "https://heatshield.invalid");
    s.send(camera, "null", {});
    for (const data of [null, [], {...camera, lng: Infinity}, {...camera, lat: 86}, {...camera, width: "600"},
        {...camera, extra: "unexpected"}, {...camera, world: 1}, {...camera, height: -1}]) s.send(data);
    assert.equal(s.host.attrs["data-live"], undefined);
    s.send(camera);
    assert.equal(s.host.attrs["data-live"], "");
    assert.equal(s.slots[0].attrs["data-map-live"], "");
    assert.equal(s.frame.tabIndex, 0);
    assert.equal(s.host.style.transform, "translate(20px, 310px)");
    s.actions[0].querySelector("[data-focus-map]").fire("click");
    assert.equal(s.frame.focused, true);
});

test("dots, directional edges and booking-count labels follow real positions under camera changes", () => {
    const s = setup();
    s.send(camera);
    assert.deepEqual(s.anchor("S").map(a => [a.cx,a.cy]), [["300","200"]]);
    assert.equal(s.anchor("D1")[0].cx, "400");
    const expectedY = 200 - 3600 * Math.log(Math.tan(Math.PI/4 + 10*Math.PI/360))/(2*Math.PI);
    assert(Math.abs(Number(s.anchor("D2")[0].cy) - expectedY) < 1e-9);
    assert.equal(s.edges("D1")[0]["data-count"], "4");
    assert.equal(s.edges("D1")[0]["marker-end"], "url(#ci-basemap-arrow)");
    assert(Number(s.edges("D1")[0]["stroke-width"]) > Number(s.edges("D2")[0]["stroke-width"]));
    assert.equal(s.edges("D3").length, 0);
    assert(s.host.findAll(n => n.tag === "text" && n.textContent === "D1 +4").length);
    s.send({...camera, lng: 5, world: 7200});
    assert.equal(s.anchor("S")[0].cx, "200");
    assert.equal(s.anchor("D1")[0].cx, "400");
    s.resize(420);
    assert.equal(s.host.attrs["data-live"], undefined, "no stale projection during resize");
    s.send({...camera, width: 420, lng: 5, world: 7200});
    assert.equal(s.anchor("D1")[0].cx, "310");
});

test("switching plans and showing the schematic keep a single camera and update only local counts", () => {
    const s = setup(), originalFrame = s.frame;
    s.send(camera); s.choose(1);
    assert.equal(s.frame, originalFrame);
    assert.equal(s.slots[0].attrs["data-map-live"], undefined);
    assert.equal(s.slots[1].attrs["data-map-live"], "");
    assert.equal(s.edges("D1")[0]["data-count"], "1");
    assert.equal(s.host.style.transform, "translate(20px, 390px)");
    s.toggle(1);
    assert.equal(s.host.attrs["data-live"], undefined);
    assert.equal(s.frame.tabIndex, -1);
    assert.equal(s.slots[1].attrs["data-map-live"], undefined);
    s.toggle(1); s.choose(0);
    assert.equal(s.edges("D1")[0]["data-count"], "4");
});

test("date-line edges follow the short path and coincident centres retain two labels", () => {
    const s = setup([["S",0,179,0],["D1",0,-179,4],["D2",0,179,2]]);
    s.send(camera);
    assert.equal(s.edges("D1").length, 0, "edge must not cross Greenwich");
    s.send({...camera, lng: 180});
    assert.equal(s.anchor("S")[0].cx, "290");
    assert.equal(s.anchor("D1")[0].cx, "310");
    assert.match(s.edges("D1")[0].d, /^M 290 200 l 16\.4/);
    assert(s.edges("D2")[0].d.includes(" c "));
    const rects = ["S","D2"].map(key => s.host.findAll(n=>n.attrs["data-flow-centre"]===key)[0].children.find(n=>n.tag==="rect"));
    assert.notDeepEqual(rects[0].attrs, rects[1].attrs);
});

test("missing source omits arrows and out-of-imagery latitude never produces a false pin", () => {
    const s = setup([["D1", 0, 4, 3], ["D2", 90, 2, 1]]);
    s.send(camera);
    assert.equal(s.anchor("D1").length, 1);
    assert.equal(s.anchor("D2").length, 0);
    assert.equal(s.edges("D1").length, 0);
    assert.match(s.notices[0].textContent, /latitude range/);
});

test("provider failure and missing projection retain the schematic even after late camera events", () => {
    for (const source of ["timeout", "message", "load-error"]) {
        const s = setup();
        if (source === "timeout") s.expire();
        if (source === "message") { s.send(camera); s.send({type: "heatshield:basemap-unavailable"}); }
        if (source === "load-error") { s.frame.fire("error"); s.choose(0); }
        s.send(camera);
        assert.equal(s.host.hidden, true);
        assert.equal(s.slots[0].attrs["data-map-live"], undefined);
        assert.equal(s.actions[0].hidden, true);
        assert.match(s.notices[0].textContent, /unavailable/);
    }
});
