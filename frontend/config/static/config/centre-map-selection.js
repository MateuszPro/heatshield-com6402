// A marker can focus a known textual directions link; navigation requires another staff action.
(() => {
    const frame = document.getElementById("centre-map-frame");
    if (!frame) return;
    window.addEventListener("message", event => {
        const value = event.data;
        if (event.source !== frame.contentWindow || event.origin !== "null" || !value ||
            Object.keys(value).length !== 2 || value.type !== "centre-directions" || !Number.isSafeInteger(value.index) || value.index < 0) return;
        document.getElementById("directions-" + value.index)?.focus();
    });
})();
