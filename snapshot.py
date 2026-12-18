from collections import Counter

def snapshot_page(page, page_content=None):
    """Capture text lines, URL, input values, and ARIA alert/invalid signals."""
    if page is None or page.is_closed() or page.url in ("", "about:blank"):
        return {"url": "", "lines": [], "values": {}, "alerts": [], "invalid": []}
    try:
        raw_text = page.locator("body").inner_text(timeout=5000)
        lines = [line.strip()[:160] for line in raw_text.splitlines() if line.strip()]
    except PlaywrightError:
        lines = []

    try:
        signals = page.evaluate(r"""() => {
            const isVis = (el) => {
                const s = window.getComputedStyle(el);
                const r = el.getBoundingClientRect();
                return s.display !== 'none' && s.visibility !== 'hidden' &&
                       Number(s.opacity) !== 0 && r.width > 0 && r.height > 0;
            };
            const alerts = Array.from(
                document.querySelectorAll('[role="alert"], [role="status"], [aria-live="assertive"], [aria-live="polite"]')
            )
                .filter(isVis)
                .map(el => (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 160))
                .filter(Boolean);

            const invalid = Array.from(document.querySelectorAll('input, textarea, select'))
                .filter(el => isVis(el) && el.getAttribute('aria-invalid') === 'true')
                .map(el => (
                    el.getAttribute('aria-label') ||
                    el.labels?.[0]?.innerText ||
                    el.placeholder ||
                    el.name ||
                    el.type ||
                    'input'
                ).trim());

            return { alerts: [...new Set(alerts)], invalid: [...new Set(invalid)] };
        }""")
    except PlaywrightError:
        signals = {"alerts": [], "invalid": []}

    values = {}
    if page_content:
        for el in page_content:
            if el.get("tag") in ("input", "textarea"):
                label = el.get("name") or el.get("placeholder") or el["tag"]
                values[f"{el['id']}:{label}"] = el.get("value", "")

    return {
        "url": page.url,
        "lines": lines,
        "values": values,
        "alerts": signals["alerts"],
        "invalid": signals["invalid"],
    }


def _added_items(before_list, after_list):
    counts = Counter(before_list)
    added = []
    for item in after_list:
        if counts[item] > 0:
            counts[item] -= 1
        else:
            added.append(item)
    return added


def diff_snapshots(before, after, max_lines=15):
    url_changed = before["url"].rstrip("/") != after["url"].rstrip("/")
    added_text = _added_items(before["lines"], after["lines"])
    removed_text = _added_items(after["lines"], before["lines"])
    new_alerts = _added_items(before["alerts"], after["alerts"])
    new_invalid = _added_items(before["invalid"], after["invalid"])

    value_changes = []
    for k in sorted(set(before["values"]) | set(after["values"])):
        b_val, a_val = before["values"].get(k, ""), after["values"].get(k, "")
        if b_val != a_val:
            value_changes.append(f"{k}: '{b_val}' -> '{a_val}'")

    return {
        "url_changed": url_changed,
        "url_transition": f"{before['url']} -> {after['url']}" if url_changed else "unchanged",
        "added_text": added_text[:max_lines],
        "more_added_lines": max(0, len(added_text) - max_lines),
        "removed_text": removed_text[:max_lines],
        "value_changes": value_changes,
        "new_alerts": new_alerts,
        "newly_invalid_fields": new_invalid,
        "nothing_changed": (
            not url_changed
            and not added_text
            and not removed_text
            and not value_changes
            and not new_alerts
            and not new_invalid
        ),
    }