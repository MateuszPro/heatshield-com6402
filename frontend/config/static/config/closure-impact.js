// Enhance one server-rendered snapshot. Both complete plans remain accessible without scripts.
(() => {
    const workspace = document.querySelector(".closure-impact");
    if (!workspace) return;
    const panels = [...workspace.querySelectorAll("[data-plan]")];
    const choices = [...workspace.querySelectorAll("[data-plan-choice]")];
    function selectPlan(key) {
        if (!panels.some(panel => panel.dataset.plan === key)) return;
        for (const panel of panels) panel.hidden = panel.dataset.plan !== key;
        for (const choice of choices) {
            if (choice.dataset.planChoice === key) choice.setAttribute("aria-current", "true");
            else choice.removeAttribute("aria-current");
        }
    }
    for (const choice of choices) {
        choice.addEventListener("click", event => {
            if (event.ctrlKey || event.shiftKey || event.metaKey || event.altKey) return;
            event.preventDefault();
            selectPlan(choice.dataset.planChoice);
        });
    }
    function revealFragment() {
        let id;
        try {
            id = decodeURIComponent(window.location.hash.slice(1));
        } catch {
            return;
        }
        const target = document.getElementById(id);
        const panel = target?.closest("[data-plan]");
        if (!panels.includes(panel) || !panel.hidden) return;
        selectPlan(panel.dataset.plan);
        // Native fragment navigation may already have tried to focus and scroll
        // while this section was hidden. Restore both after revealing its panel.
        target.focus({preventScroll: true});
        target.scrollIntoView();
    }
    if (panels.length) selectPlan(panels[0].dataset.plan);
    revealFragment();
    window.addEventListener("hashchange", revealFragment);
    for (const panel of panels) {
        const filters = panel.querySelector("[data-filters]");
        if (!filters) continue;
        const selectors = [...filters.querySelectorAll("[data-filter]")];
        const rows = [...panel.querySelectorAll("[data-booking-row]")];
        function applyFilters() {
            let matched = 0;
            for (const row of rows) {
                row.hidden = !selectors.every(filter =>
                    !filter.value || row.dataset[filter.dataset.filter] === filter.value);
                if (!row.hidden) matched++;
            }
            filters.querySelector("[data-visible-count]").textContent =
                matched + " of " + rows.length + " bookings shown";
        }
        for (const filter of selectors) filter.addEventListener("change", applyFilters);
        applyFilters();
        filters.hidden = false;
    }
    const refresh = workspace.querySelector("[data-refresh]");
    if (refresh) refresh.addEventListener("submit", () => {
        refresh.querySelector("[data-refresh-status]").textContent = "Calculating a fresh simulation.";
        refresh.setAttribute("aria-busy", "true");
    });
})();
