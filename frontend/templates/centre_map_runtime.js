// Only the opaque, sandboxed frame loads the provider. The centre list lives outside it.
(() => {
    const read = id => JSON.parse(document.getElementById(id).textContent);
    const status = document.getElementById("status");
    const canvas = document.getElementById("map");
    const preview = canvas.dataset?.mode === "preview";
    const basemap = canvas.dataset?.mode === "basemap";
    let failed = false;
    function unavailable() {
        if (failed) return;
        failed = true;
        canvas.hidden = true;
        if (basemap) {
            parent.postMessage({type: "heatshield:basemap-unavailable"}, read("parent-origin"));
            return;
        }
        status.textContent = preview
            ? "Interactive map unavailable. Use the Google Maps link on the page."
            : "Interactive map unavailable. Use the centre list for locations and directions.";
    }
    const timeout = window.setTimeout(unavailable, 15000);
    window.gm_authFailure = unavailable;
    window.initCentreMap = async () => {
        try {
            const config = read("configuration");
            if (basemap) {
                await window.mountAllocationBasemap(canvas, config.mapId, read("catalogue-bounds"), view => {
                    if (failed) return;
                    if (view.type === "heatshield:basemap-view") window.clearTimeout(timeout);
                    parent.postMessage(view, read("parent-origin"));
                });
                return;
            }
            const points = read("markers");
            const {Map, InfoWindow} = await google.maps.importLibrary("maps");
            const {AdvancedMarkerElement} = await google.maps.importLibrary("marker");
            if (failed) return;
            const map = new Map(canvas, {
                center: {lat: points[0].latitude, lng: points[0].longitude},
                zoom: preview ? 15 : 13, mapId: config.mapId, gestureHandling: "cooperative", streetViewControl: false, mapTypeControl: false,
            });
            const popup = new InfoWindow();
            const bounds = new google.maps.LatLngBounds();
            points.forEach((point, index) => {
                const badge = document.createElement("span");
                badge.className = preview ? "marker" : "marker " + point.map_status.toLowerCase();
                badge.textContent = preview ? point.label : point.map_status;
                const position = {lat: point.latitude, lng: point.longitude};
                bounds.extend(position);
                const marker = new AdvancedMarkerElement({map, position, title: preview ? point.label : point.name + " — " + point.map_status, gmpClickable: !preview});
                marker.append(badge);
                if (preview) return;
                marker.addEventListener("gmp-click", () => {
                    const content = document.createElement("div");
                    const label = document.createElement("strong");
                    label.textContent = point.name;
                    const details = document.createElement("p");
                    details.textContent = point.map_status + " · " + point.available_places + " of " + point.capacity +
                        " places available. Opening hours: " + (point.opening_hours || "Not provided") + ". " + point.accuracy + ".";
                    const directions = document.createElement("button");
                    directions.type = "button";
                    directions.textContent = "Go to directions link";
                    directions.ariaLabel = "Go to directions link for " + point.name;
                    directions.addEventListener("click", () => {
                        parent.postMessage({type:"centre-directions",index}, read("parent-origin"));
                    });
                    content.append(label, details, directions);
                    popup.setContent(content);
                    popup.open({map, anchor:marker});
                });
            });
            if (points.length > 1) map.fitBounds(bounds, 40);
            google.maps.event.addListenerOnce(map, "tilesloaded", () => {
                if (failed) return;
                window.clearTimeout(timeout);
                if (!map.getMapCapabilities().isAdvancedMarkersAvailable) { unavailable(); return; }
                status.textContent = preview ? points[0].label : "Select a centre marker for details.";
            });
        } catch { unavailable(); }
    };
    const loader = document.createElement("script");
    const url = new URL("https://maps.googleapis.com/maps/api/js");
    url.search = new URLSearchParams({key:read("configuration").key, v:"weekly", loading:"async", callback:"initCentreMap",auth_referrer_policy:"origin"});
    loader.src = url.href;
    loader.nonce = document.currentScript.nonce;
    loader.referrerPolicy = "origin";
    loader.onerror = unavailable;
    document.head.append(loader);
})();
