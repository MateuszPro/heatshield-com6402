// Hide a preview as soon as staff edit a value it represents. The server verifies each step.
(() => {
    const form = document.querySelector("[data-centre-location-form]");
    if (!form) return;
    const fields = form.elements;
    const notice = form.querySelector("[data-location-notice]");
    for (const name of ["address", "postcode", "latitude", "longitude"]) {
        fields[name].addEventListener("input", () => {
            if (fields.location_confirmed) fields.location_confirmed.checked = false;
            if (fields.confirmed_preview) fields.confirmed_preview.value = "";
            if (fields.removal) fields.removal.value = "";
            form.querySelector("[data-location-preview]")?.setAttribute("hidden", "");
            form.querySelector("[data-location-removal]")?.setAttribute("hidden", "");
            if (name === "address" || name === "postcode") {
                fields.proposal.value = "";
                fields.location_mode.value = "keep";
                fields.latitude.value = "";
                fields.longitude.value = "";
                if (notice) notice.textContent = "Location details changed. Find the location again or use Advanced location settings.";
            } else {
                if (fields.location_mode.value !== "proposal") fields.location_mode.value = "manual";
                if (notice) notice.textContent = "Select Correct location to check the updated preview before confirming.";
            }
        });
    }
    let lookingUp = false;
    form.addEventListener("submit", event => {
        if (event.submitter?.value !== "lookup") return;
        if (lookingUp) { event.preventDefault(); return; }
        lookingUp = true;
        if (notice) notice.textContent = "Finding location…";
    });
    window.addEventListener("pageshow", () => { lookingUp = false; });
})();
