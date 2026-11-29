// Runs only inside the opaque provider frame. Its only geographic input is the
// coarse bounds of the full catalogue. There is no parent-to-frame channel.
window.mountAllocationBasemap = async (canvas, mapId, bounds, publish) => {
    const {Map, OverlayView} = await google.maps.importLibrary("maps");
    const map = new Map(canvas, {
        mapId, center: {lat: 54, lng: -3}, zoom: 5, mapTypeId: "roadmap",
        gestureHandling: "cooperative", zoomControl: true, streetViewControl: false,
        fullscreenControl: false, mapTypeControl: false, cameraControl: false,
        clickableIcons: false, rotateControl: false, heading: 0, tilt: 0,
        headingInteractionEnabled: false, tiltInteractionEnabled: false,
    });
    let active = false, attached = false, tilesReady = false;
    let pending = false;
    let followUntil = 0;
    let previous, retry, attempts = 0;
    const projectionView = new OverlayView();
    function measure() {
        const width = canvas.clientWidth;
        const height = canvas.clientHeight;
        const projection = projectionView.getProjection();
        if (!projection || !width || !height || width > 32768 || height > 32768) return;
        // Fixed screen samples measure the scale actually displayed in this frame,
        // including intermediate fractional zooms. No centre position is projected.
        const step = Math.min(64, width / 2);
        const centre = projection.fromContainerPixelToLatLng(new google.maps.Point(width / 2, height / 2));
        const east = projection.fromContainerPixelToLatLng(new google.maps.Point(width / 2 + step, height / 2));
        if (!centre || !east) return;
        const lat = centre.lat(), lng = centre.lng();
        let degrees = east.lng() - lng;
        if (degrees < 0) degrees += 360; // Sample to the east crossed the date line.
        const world = step * 360 / degrees;
        if (!Number.isFinite(lat) || !Number.isFinite(lng) || !Number.isFinite(world) ||
            Math.abs(lat) > 85.05112878 || Math.abs(lng) > 180 || world < 128 || world > 256 * 2**30) return;
        return {type: "heatshield:basemap-view", width, height, lat, lng, world};
    }
    function invalidate() {
        if (previous) publish({type: "heatshield:basemap-projection-lost"});
        previous = undefined;
        window.clearTimeout(retry);
        retry = undefined;
        attempts = 0;
    }
    function report(force = false) {
        if (!active || !attached || !tilesReady) return;
        let view;
        try { view = measure(); }
        catch { /* The SDK can detach its projection between samples. */ }
        if (!view) {
            if (previous) invalidate();
            // Recovery need not trigger another Google draw. Probe locally
            // for five seconds, then rely on normal map events.
            if (retry === undefined && attempts < 20) {
                attempts++;
                retry = window.setTimeout(() => { retry = undefined; report(); }, 250);
            }
            return;
        }
        if (!force && previous && previous.width === view.width && previous.height === view.height &&
            previous.lat === view.lat && previous.lng === view.lng && previous.world === view.world) return;
        window.clearTimeout(retry);
        retry = undefined;
        attempts = 0;
        previous = view;
        publish(view);
    }
    function followAnimation(time) {
        report();
        if (active && time < followUntil) window.requestAnimationFrame(followAnimation);
        else pending = false;
    }
    function cameraChanged(force = false) {
        report(force === true);
        if (!active || !tilesReady) return;
        // Some renderers interpolate the view between discrete MVC camera events.
        followUntil = performance.now() + 500;
        if (!pending) {
            pending = true;
            window.requestAnimationFrame(followAnimation);
        }
    }
    function show() {
        if (active) return;
        active = true;
        publish({type: "heatshield:basemap-ready"});
        report();
    }
    window.addEventListener("pageshow", show);
    window.addEventListener("pagehide", () => {
        active = false;
        invalidate();
    });
    if (document.readyState === "complete") show();
    projectionView.onAdd = () => { attached = true; };
    projectionView.draw = report;
    projectionView.onRemove = () => {
        attached = false;
        invalidate();
    };
    projectionView.setMap(map);
    map.addListener("bounds_changed", cameraChanged);
    map.addListener("zoom_changed", cameraChanged);
    map.addListener("drag", cameraChanged);
    // The parent may have observed (and invalidated) an intermediate size
    // that this frame never saw. Reconfirm at resize and at camera settle.
    map.addListener("idle", () => cameraChanged(true));
    map.addListener("tilesloaded", () => {
        tilesReady = true;
        cameraChanged();
    });
    new ResizeObserver(() => cameraChanged(true)).observe(canvas);
    map.fitBounds(bounds, 32);
};
