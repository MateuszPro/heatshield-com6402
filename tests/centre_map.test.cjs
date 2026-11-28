// Run the shipped map frame and parent selection code with deterministic provider fixtures.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const source = name => fs.readFileSync(path.join(__dirname, "..", name), "utf8");

function frame(options={}) {
    const marker = {latitude:0, longitude:0, name:"<fictional centre>", map_status:"Full", capacity:2,
                    available_places:0, opening_hours:"09:00-18:00", accuracy:"Confirmed location"};
    const nodes = {
        configuration:{textContent:JSON.stringify({key:"fictional",mapId:"DEMO_MAP_ID"})},
        "parent-origin":{textContent:JSON.stringify("https://example.invalid")},
        markers:{textContent:JSON.stringify(options.points || [marker])}, status:{textContent:"Loading"},
        map:{hidden:false,dataset:{mode:options.mode || "workspace"}},
    };
    const state = {nodes};
    const element = () => ({append(...children){this.children=children;},
                            addEventListener(name, fn){this[name]=fn;}});
    const document = {currentScript:{nonce:"test-nonce"},head:{append(loader){state.loader=loader;}},
        createElement:element,getElementById:id=>nodes[id]};
    const window = {setTimeout(fn){state.timeout=fn;},clearTimeout(){}};
    const google = {maps:{
        async importLibrary(name) {
            if (options.initFails) throw new Error("fictional");
            if (name==="maps") return {Map:class {
                constructor(canvas,opts){state.mapOptions=opts;}
                getMapCapabilities(){return {isAdvancedMarkersAvailable:!options.noMarkers};}
            },InfoWindow:class {setContent(child){state.popup=child;} open(){}}};
            return {AdvancedMarkerElement:class {
                constructor(opts){state.marker=this;this.opts=opts;}
                append(node){this.badge=node;}
                addEventListener(name, fn){this[name]=fn;}
            }};
        },
        LatLngBounds:class {extend(){}},
        event:{addListenerOnce(map,name,fn){state[name]=fn;}},
    }};
    vm.runInNewContext(source("frontend/templates/centre_map_runtime.js"), {
        window, document, google, URL, URLSearchParams, parent:{postMessage(value,origin){state.message={value,origin};}},
    });
    state.window=window;
    return state;
}

test("fixed Maps loader and explicit centre selection use only safe rendered text and an index",async()=>{
    const s=frame();
    assert.equal(new URL(s.loader.src).origin,"https://maps.googleapis.com");
    assert.equal(s.loader.referrerPolicy,"origin");
    await s.window.initCentreMap();
    assert.equal(s.nodes.status.textContent,"Loading");
    s.tilesloaded();
    assert.match(s.nodes.status.textContent,/Select a centre/);
    assert.equal(s.marker.opts.position.lat,0);
    assert.equal(s.marker.badge.textContent,"Full");
    s.marker["gmp-click"]();
    const [name,details,button]=s.popup.children;
    assert.equal(name.textContent,"<fictional centre>");
    assert.match(details.textContent,/Full · 0 of 2 places available/);
    button.click();
    assert.equal(JSON.stringify(s.message),JSON.stringify({value:{type:"centre-directions",index:0},origin:"https://example.invalid"}));
});

for (const label of ["Approximate location", "Corrected location", "Confirmed location"]) {
    test(label + " preview centres on its own point without a workspace directions action", async () => {
        const point = {latitude: 12.25, longitude: -0.5, label};
        const s = frame({mode: "preview", points: [point]});
        await s.window.initCentreMap();
        s.tilesloaded();
        assert.equal(s.nodes.map.hidden, false);
        assert.equal(s.mapOptions.center.lat, point.latitude);
        assert.equal(s.mapOptions.center.lng, point.longitude);
        assert.equal(s.marker.opts.position.lat, point.latitude);
        assert.equal(s.marker.opts.position.lng, point.longitude);
        assert.match(s.marker.opts.title, new RegExp(label));
        assert.ok(s.marker.badge);
        s.marker["gmp-click"]?.();
        assert.equal(s.message, undefined);
        assert.doesNotMatch(s.nodes.status.textContent, /select a centre/i);
    });
}

test("a failed form preview retains accessible fallback text after a late success", async () => {
    const s = frame({mode: "preview", points: [{latitude: 0, longitude: 5, label: "Approximate location"}]});
    await s.window.initCentreMap();
    s.loader.onerror();
    s.tilesloaded?.();
    assert.equal(s.nodes.map.hidden, true);
    assert.match(s.nodes.status.textContent, /Interactive map unavailable/);
    assert.doesNotMatch(s.nodes.status.textContent, /centre list/i);
    assert.equal(s.message, undefined);
});

for(const fail of ["auth","network","timeout","startup","unsupported markers"]) {
    test(fail+" displays fallback even if a late provider event arrives",async()=>{
        const s=frame({initFails:fail==="startup",noMarkers:fail==="unsupported markers"});
        await s.window.initCentreMap();
        if(fail==="auth") s.window.gm_authFailure();
        if(fail==="network") s.loader.onerror();
        if(fail==="timeout") s.timeout();
        s.tilesloaded?.();
        assert.equal(s.nodes.map.hidden,true);
        assert.match(s.nodes.status.textContent,/Use the centre list/);
    });
}

test("parent focuses an existing directions action only for its sandboxed frame",()=>{
    const frameWindow = {};
    let handler, focus=0;
    vm.runInNewContext(source("frontend/config/static/config/centre-map-selection.js"), {
        document:{getElementById(id){if(id==="centre-map-frame")return {contentWindow:frameWindow};
            if(id==="directions-0") return {focus(){focus++;}};}},
        window:{addEventListener(type,fn){handler=fn;}},
    });
    const valid={source:frameWindow,origin:"null",data:{type:"centre-directions",index:0}};
    for(const change of [{source:{}},{origin:"https://example.invalid"},{data:{type:"url",index:0}},
                         {data:{type:"centre-directions",index:"0"}},{data:{type:"centre-directions",index:-1}}])
        handler({...valid,...change});
    assert.equal(focus,0);
    handler(valid);
    assert.equal(focus,1);
});

function renderedForm() {
    const element = () => ({value: "", addEventListener(type, fn) { this[type] = fn; }});
    const fields = Object.fromEntries(["address", "postcode", "latitude", "longitude", "proposal",
        "location_mode", "location_confirmed", "confirmed_preview", "removal"].map(name => [name, element()]));
    const preview = {setAttribute(name) { this[name] = true; }};
    const notice = {};
    const form = {elements: fields, addEventListener() {}, querySelector(selector) {
        if (selector === "[data-location-preview]") return preview;
        if (selector === "[data-location-notice]") return notice;
        return null;
    }};
    vm.runInNewContext(source("frontend/config/static/config/centre-location-form.js"), {
        document: {querySelector: () => form}, window: {addEventListener() {}},
    });

    return {fields, preview, notice};
}

test("correcting a proposed coordinate keeps its signed preview and requires fresh consent", () => {
    const {fields, preview, notice} = renderedForm();
    fields.location_mode.value = "proposal";
    fields.proposal.value = "fictional-signed-preview";
    fields.location_confirmed.checked = true;
    fields.confirmed_preview.value = "fictional-confirmation";
    fields.longitude.input();
    assert.equal(fields.location_mode.value, "proposal");
    assert.equal(fields.proposal.value, "fictional-signed-preview");
    assert.equal(fields.location_confirmed.checked, false);
    assert.equal(fields.confirmed_preview.value, "");
    assert.equal(preview.hidden, true);
    assert.match(notice.textContent, /Correct location/);
    fields.location_mode.value = "keep";
    fields.latitude.input();
    assert.equal(fields.location_mode.value, "manual");
});

for (const field of ["address", "postcode"]) {
    test("changing " + field + " hides the old point and clears its signed consent", () => {
        const {fields, preview} = renderedForm();
        for (const name of ["latitude", "longitude", "proposal", "confirmed_preview", "removal"])
            fields[name].value = "fictional-previous-value";
        fields.location_confirmed.checked = true;
        fields.location_mode.value = "proposal";
        fields[field].input();
        assert.equal(preview.hidden, true);
        assert.equal(fields.location_confirmed.checked, false);
        assert.equal(fields.location_mode.value, "keep");
        for (const name of ["latitude", "longitude", "proposal", "confirmed_preview", "removal"])
            assert.equal(fields[name].value, "");
    });
}
