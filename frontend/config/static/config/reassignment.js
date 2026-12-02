// Enhance the server-rendered manual reassignment form.
(() => {
    const form = document.querySelector("[data-reassignment-form]");
    if (!form) return;

    const booking = form.querySelector("[name=booking_id]");
    const destination = form.querySelector("[name=new_centre_id]");
    const submit = form.querySelector("[data-reassign-submit]");
    const message = form.querySelector("[data-no-alternative]");
    const refresh = form.querySelector("[data-refresh-destinations]");
    const inventory = form.querySelector("[data-reassignment-destinations]");
    const placeholder = destination?.options[0];
    if (!booking || !placeholder || !submit || !message || !refresh || !inventory?.content) return;

    const centres = [...inventory.content.querySelectorAll("option")];
    function updateSubmit() {
        submit.disabled = destination.disabled || !destination.value;
    }

    function updateDestinations() {
        // Compare ID strings directly; SQLite identifiers can exceed Number's exact range.
        const currentCentre = booking.selectedOptions[0]?.dataset.currentCentre;
        const selected = destination.value;
        const alternatives = currentCentre ? centres.filter(centre => centre.value !== currentCentre) : [];
        destination.replaceChildren(placeholder, ...alternatives.map(centre => centre.cloneNode(true)));
        destination.value = alternatives.some(centre => centre.value === selected) ? selected : "";
        destination.disabled = alternatives.length === 0;
        message.hidden = !booking.value || alternatives.length > 0;
        updateSubmit();
    }

    booking.addEventListener("change", updateDestinations);
    destination.addEventListener("change", updateSubmit);
    updateDestinations();
    refresh.remove();
})();
