from collections import Counter
from playwright.sync_api import Error as PlaywrightError


def snapshot_page(page):
    """Capture text lines, URL, visible input values, ARIA signals, and hard blockers."""
    if page is None or page.is_closed() or page.url in ("", "about:blank"):
        return {
            "url": "",
            "lines": [],
            "values": {},
            "alerts": [],
            "invalid": [],
            "blockers": [],
        }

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
                .filter(isVis)
                .filter(el => el.getAttribute('aria-invalid') === 'true')
                .map(el => (
                    el.getAttribute('aria-label') ||
                    el.labels?.[0]?.innerText ||
                    el.placeholder ||
                    el.name ||
                    el.type ||
                    'input'
                ).trim());

            const values = {};
            document.querySelectorAll('input, textarea, select').forEach((el, i) => {
                if (!isVis(el) || el.type === 'password') return;
                const label = (
                    el.getAttribute('aria-label') ||
                    el.name ||
                    el.placeholder ||
                    el.tagName.toLowerCase()
                ).trim();
                values[`${i}:${label}`] = el.value ?? '';
            });

            const blockers = [];

            // 1. CAPTCHA / Cloudflare Turnstile
            const captchaSel = [
                'iframe[src*="recaptcha"]',
                'iframe[src*="hcaptcha"]',
                'iframe[src*="turnstile"]',
                'iframe[src*="challenges.cloudflare.com"]',
                'iframe[src*="arkoselabs"]',
                'iframe[title*="captcha" i]',
                '.g-recaptcha',
                '.h-captcha',
                '.cf-turnstile',
                '[data-sitekey]',
            ].join(', ');
            if (Array.from(document.querySelectorAll(captchaSel)).some(isVis)) {
                blockers.push('captcha');
            }

            // 2. Bot-check / human verification text
            const bodyLower = (document.body?.innerText || '').toLowerCase();
            if (
                bodyLower.includes('verify you are human') ||
                bodyLower.includes("i'm not a robot") ||
                bodyLower.includes('checking your browser')
            ) {
                blockers.push('human_verification');
            }

            // 3. Password wall
            if (Array.from(document.querySelectorAll('input[type="password"]')).some(isVis)) {
                blockers.push('password_input');
            }

            // 4. OTP / 2FA prompts
            const otpRegex = /\b(otp|2fa|two[- ]factor|verification code|one[- ]time|authenticator)\b/i;
            const hasOtpInput = Array.from(document.querySelectorAll('input')).some(el => {
                if (!isVis(el)) return false;
                if (el.autocomplete === 'one-time-code') return true;
                const meta = `${el.name} ${el.id} ${el.placeholder} ${el.getAttribute('aria-label') || ''}`;
                return otpRegex.test(meta);
            });
            if (hasOtpInput) {
                blockers.push('otp_or_2fa');
            }

            return {
                alerts: [...new Set(alerts)],
                invalid: [...new Set(invalid)],
                values,
                blockers: [...new Set(blockers)],
            };
        }""")
    except PlaywrightError:
        signals = {"alerts": [], "invalid": [], "values": {}, "blockers": []}

    return {
        "url": page.url,
        "lines": lines,
        "values": signals["values"],
        "alerts": signals["alerts"],
        "invalid": signals["invalid"],
        "blockers": signals["blockers"],
    }


def pause_if_blocked(page, snapshot: dict) -> dict:
    """Pause for human takeover only when a hard blocker (CAPTCHA, 2FA, login) is visible."""
    blockers = snapshot.get("blockers", [])
    if not blockers:
        return snapshot

    print(f"\n[HUMAN NEEDED] Detected: {', '.join(blockers)} on {snapshot['url']}")
    ans = input("Handle it in the browser, then press Enter to resume (or 'q' to quit): ").strip().lower()
    if ans in ("q", "quit"):
        raise SystemExit("Aborted by human.")

    return snapshot_page(page)


def _added_items(before_list: list[str], after_list: list[str]) -> list[str]:
    counts = Counter(before_list)
    added = []
    for item in after_list:
        if counts[item] > 0:
            counts[item] -= 1
        else:
            added.append(item)
    return added


def diff_snapshots(before: dict, after: dict, max_lines: int = 15) -> dict:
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


def format_diff(diff: dict | None) -> str:
    if diff is None:
        return "(first step)"
    if diff["nothing_changed"]:
        return "(no visible change)"
    parts = []
    if diff["url_changed"]:
        parts.append(f"URL: {diff['url_transition']}")
    if diff["value_changes"]:
        parts.append("Values: " + "; ".join(diff["value_changes"]))
    if diff["new_alerts"]:
        parts.append("Alerts: " + "; ".join(diff["new_alerts"]))
    if diff["newly_invalid_fields"]:
        parts.append("Invalid fields: " + "; ".join(diff["newly_invalid_fields"]))
    if diff["added_text"]:
        parts.extend(f"+ {line}" for line in diff["added_text"])
        if diff["more_added_lines"]:
            parts.append(f"... (+{diff['more_added_lines']} more lines)")
    if diff["removed_text"]:
        parts.extend(f"- {line}" for line in diff["removed_text"])
    return "\n".join(parts)
