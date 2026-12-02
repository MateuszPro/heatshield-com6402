// Exercise the shipped progressive enhancement against the form controls Django renders.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "../frontend/config/static/config/reassignment.js"), "utf8");

function option(value, currentCentre) {
    return {value, dataset: {currentCentre}, cloneNode() { return option(value, currentCentre); }};
}

function select(options, value = "") {
    return {
        options, value, disabled: false,
        get selectedOptions() { return this.options.filter(item => item.value === this.value); },
        replaceChildren(...items) { this.options = items; this.value = items[0].value; },
        addEventListener(type, listener) { this[type] = listener; },
        choose(nextValue) { this.value = nextValue; this.change(); },
    };
}

// Adjacent values outside the JavaScript safe integer range are distinct SQLite IDs.
const firstCentre = "9007199254740992";
const secondCentre = "9007199254740993";

function fixture({available = [firstCentre, secondCentre, "3"], booking = "", destination = ""} = {}) {
    const bookingSelect = select([
        option(""), option("11", firstCentre), option("12", secondCentre), option("13", "4"),
    ], booking);
    const choices = available.map(id => option(id));
    // A previously bound server form may contain a filtered subset of the full inventory.
    const destinationSelect = select([option(""), ...choices.filter(item => item.value === destination)], destination);
    const submit = {}, message = {};
    const fallback = {remove() { this.removed = true; }};
    const controls = {
        "[name=booking_id]": bookingSelect,
        "[name=new_centre_id]": destinationSelect,
        "[data-reassign-submit]": submit,
        "[data-no-alternative]": message,
        "[data-refresh-destinations]": fallback,
        "[data-reassignment-destinations]": {content: {querySelectorAll: () => choices}},
    };
    const form = {querySelector: selector => controls[selector]};
    const document = {querySelector: selector => selector === "[data-reassignment-form]" ? form : null};
    vm.runInNewContext(script, {document});
    return {bookingSelect, destinationSelect, message, submit, fallback,
        visibleIds: () => destinationSelect.options.map(item => item.value)};
}

test("enhancement waits for a booking and removes the fallback submit from keyboard use", () => {
    const ui = fixture();
    assert.deepEqual(ui.visibleIds(), [""]);
    assert.equal(ui.destinationSelect.disabled, true);
    assert.equal(ui.submit.disabled, true);
    assert.equal(ui.message.hidden, true);
    assert.equal(ui.fallback.removed, true);
});

test("changing bookings removes only the exact current centre and clears an obsolete destination", () => {
    const ui = fixture();
    ui.bookingSelect.choose("11");
    assert.deepEqual(ui.visibleIds(), ["", secondCentre, "3"]);
    assert.equal(ui.destinationSelect.disabled, false);
    assert.equal(ui.submit.disabled, true);
    ui.destinationSelect.choose(secondCentre);
    assert.equal(ui.submit.disabled, false);
    ui.bookingSelect.choose("12");
    assert.deepEqual(ui.visibleIds(), ["", firstCentre, "3"]);
    assert.equal(ui.destinationSelect.value, "");
    assert.equal(ui.submit.disabled, true);
});

test("a bound form keeps a valid selection, including when the next booking permits it", () => {
    const ui = fixture({booking: "11", destination: "3"});
    assert.deepEqual(ui.visibleIds(), ["", secondCentre, "3"]);
    assert.equal(ui.destinationSelect.value, "3");
    assert.equal(ui.submit.disabled, false);
    ui.bookingSelect.choose("12");
    assert.equal(ui.destinationSelect.value, "3");
    assert.equal(ui.submit.disabled, false);
});

test("the only open centre is the origin, then becomes an alternative for another booking", () => {
    const ui = fixture({booking: "11", available: [firstCentre]});
    assert.deepEqual(ui.visibleIds(), [""]);
    assert.equal(ui.message.hidden, false);
    assert.equal(ui.destinationSelect.disabled, true);
    assert.equal(ui.submit.disabled, true);
    ui.bookingSelect.choose("13");
    assert.deepEqual(ui.visibleIds(), ["", firstCentre]);
    assert.equal(ui.message.hidden, true);
    assert.equal(ui.destinationSelect.disabled, false);
    assert.equal(ui.submit.disabled, true);
    ui.destinationSelect.choose(firstCentre);
    assert.equal(ui.submit.disabled, false);
    ui.bookingSelect.choose("");
    assert.equal(ui.destinationSelect.value, "");
    assert.equal(ui.submit.disabled, true);
});

test("pages without an editable reassignment form need no enhancement", () => {
    assert.doesNotThrow(() => vm.runInNewContext(script, {document: {querySelector: () => null}}));
});
