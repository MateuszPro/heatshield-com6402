// Exercise the shipped enhancement with decimal identifiers that Number would collapse.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../frontend/config/static/config/closure-impact.js"), "utf8");

function fixture(hash = "") {
    const make = dataset => ({
        dataset, listeners: {}, attributes: {},
        addEventListener(type, handler) { this.listeners[type] = handler; },
        setAttribute(name, value) { this.attributes[name] = value; },
        removeAttribute(name) { delete this.attributes[name]; },
    });
    const choices = [], panels = [], states = [];
    const targets = new Map();
    function registerTarget(id, element, panel) {
        element.id = id;
        element.closest = selector => selector === "[data-plan]" ? panel : null;
        element.scrollIntoView = () => { element.scrolled = true; };
        element.focus = () => { element.focused = true; };
        targets.set(id, element);
    }
    for (const key of ["ssap_v1", "greedy_v1"]) {
        choices.push(make({planChoice: key}));
        const rows = ["9007199254740992", "9007199254740993", ""].map((dest, i) =>
            make({outcome: dest ? "allocated" : "unallocated", priority: i ? "medium" : "high", destination: dest}));
        const selectors = Object.fromEntries(["outcome", "priority", "destination"].map(name =>
            [name, Object.assign(make({filter: name}), {value: ""})]));
        const result = {};
        const filters = {hidden: true, querySelector: () => result, querySelectorAll: () => Object.values(selectors)};
        const panel = Object.assign(make({plan: key}), {querySelector: () => filters, querySelectorAll: () => rows});
        registerTarget("plan-" + key, panel, panel);
        for (const section of ["geo", "rows", "technical"]) {
            registerTarget(section + "-" + key, make({}), panel);
        }
        panels.push(panel);
        states.push({rows, selectors, filters, result});
    }
    const refresh = make({});
    const status = {};
    refresh.querySelector = () => status;
    const workspace = {
        querySelectorAll: selector => selector === "[data-plan]" ? panels : choices,
        querySelector: () => refresh,
    };
    registerTarget("plan-comparison", make({}), null);
    const window = Object.assign(make({}), {location: {hash}});
    const document = {querySelector: () => workspace, getElementById: id => targets.get(id) || null};
    vm.runInNewContext(source, {document, window});
    function navigate(hash) {
        window.location.hash = hash;
        window.listeners.hashchange?.();
    }
    return {panels, choices, states, refresh, status, targets, navigate};
}

for (const id of ["geo-greedy_v1", "rows-greedy_v1", "technical-greedy_v1", "plan-greedy_v1"]) {
    test("opening the published fragment #" + id + " reveals its plan", () => {
        const {panels, choices} = fixture("#" + id);
        assert.deepEqual(panels.map(p => p.hidden), [true, false]);
        assert.deepEqual(choices.map(c => c.attributes["aria-current"]), [undefined, "true"]);
    });
}

test("hash navigation reveals a hidden section and restores its scroll and keyboard focus", () => {
    const {panels, choices, targets, navigate} = fixture();
    for (const id of ["rows-greedy_v1", "geo-ssap_v1", "rows-greedy_v1"]) {
        navigate("#" + id);
        const index = id.endsWith("greedy_v1") ? 1 : 0;
        assert.equal(panels[index].hidden, false);
        assert.equal(choices[index].attributes["aria-current"], "true");
        assert.equal(panels[1-index].hidden, true);
        assert.equal(choices[1-index].attributes["aria-current"], undefined);
        assert.equal(targets.get(id).scrolled, true);
        assert.equal(targets.get(id).focused, true);
    }
});

test("outside, absent and unknown fragments preserve the current plan and native focus", () => {
    const {panels, targets, navigate} = fixture("#plan-greedy_v1");
    for (const hash of ["#plan-comparison", "#unknown", "#%zz", ""]) {
        navigate(hash);
        assert.deepEqual(panels.map(p => p.hidden), [true, false]);
    }
    assert.deepEqual(fixture("#plan-comparison").panels.map(p => p.hidden), [false, true]);
    assert.equal(targets.get("plan-comparison").focused, undefined);
    assert.equal(targets.get("plan-comparison").scrolled, undefined);
});

test("modified plan links retain native new-tab behaviour", () => {
    const {choices, panels} = fixture();
    for (const modifier of ["ctrlKey", "metaKey", "shiftKey", "altKey"]) {
        choices[1].listeners.click({[modifier]: true, preventDefault() { assert.fail("native link intercepted"); }});
        assert.deepEqual(panels.map(p => p.hidden), [false, true]);
    }
});

test("one selection changes the complete panel without a network call", () => {
    const {panels, choices} = fixture();
    assert.equal(panels[0].hidden, false);
    assert.equal(panels[1].hidden, true);
    let prevented = false;
    choices[1].listeners.click({preventDefault() { prevented = true; }});
    assert.equal(prevented, true);
    assert.deepEqual(panels.map(p => p.hidden), [true, false]);
    assert.equal(choices[1].attributes["aria-current"], "true");
    assert.equal(choices[0].attributes["aria-current"], undefined);
    assert.equal(fixture("#plan-greedy_v1").panels[1].hidden, false);
});

test("combined filters match exact IDs and leave the other plan intact", () => {
    const {states} = fixture();
    const [{rows, selectors, filters, result}, other] = states;
    assert.equal(filters.hidden, false);
    selectors.destination.value = "9007199254740993";
    selectors.destination.listeners.change();
    assert.deepEqual(rows.map(r => r.hidden), [true, false, true]);
    assert.equal(result.textContent, "1 of 3 bookings shown");
    selectors.priority.value = "high";
    selectors.priority.listeners.change();
    assert.equal(result.textContent, "0 of 3 bookings shown");
    assert.equal(other.result.textContent, "3 of 3 bookings shown");
});

test("deliberate recalculation announces loading", () => {
    const {refresh, status} = fixture();
    refresh.listeners.submit();
    assert.equal(refresh.attributes["aria-busy"], "true");
    assert.match(status.textContent, /fresh simulation/);
});
