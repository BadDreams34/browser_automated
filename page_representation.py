from __future__ import annotations
import time
from dataclasses import dataclass
from typing import Any

from playwright.sync_api import CDPSession, Error as PlaywrightError, Page, sync_playwright

# ---------------------------------------------------------------------------
# Role & style configuration
# ---------------------------------------------------------------------------
IGNORE_ROLES = {"tooltip"}

INTERACTIVE_ROLES = {
    "button",
    "link",
    "textbox",
    "searchbox",
    "combobox",
    "checkbox",
    "radio",
    "switch",
    "tab",
    "menuitem",
    "menuitemcheckbox",
    "menuitemradio",
    "option",
    "slider",
    "spinbutton",
    "listbox",
    "summary",
}

CONTAINER_ROLES = {
    "rootwebarea",
    "webarea",
    "banner",
    "main",
    "navigation",
    "complementary",
    "contentinfo",
    "search",
    "region",
    "form",
    "dialog",
    "alertdialog",
    "alert",
    "status",
    "tablist",
    "toolbar",
    "menu",
    "menubar",
    "list",
    "table",
    "grid",
    "tree",
}

# Structural wrappers whose children get promoted without emitting a line
WRAPPER_ROLES = {
    "none",
    "presentation",
    "generic",
    "group",
    "section",
    "paragraph",
    "listmarker",
    "inlinetextbox",
    "linebreak",
}

ACTIONABLE_TAGS = {"a", "button", "input", "textarea", "select", "summary"}
COMPUTED_STYLES = ["display", "visibility", "opacity", "pointer-events", "cursor"]
IMPORTANT_AX_PROPS = (
    "disabled",
    "required",
    "invalid",
    "checked",
    "expanded",
    "selected",
    "pressed",
    "focused",
    "readonly",
    "level",
)


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class DomNodeInfo:
    backend_node_id: int
    tag: str
    attrs: dict[str, str]
    value: str | None
    checked: bool
    selected: bool
    is_clickable: bool
    bounds: list[float] | None
    styles: dict[str, str]

    @property
    def contenteditable(self) -> bool:
        val = self.attrs.get("contenteditable")
        return val is not None and val.lower() not in ("false", "inherit")

    @property
    def hidden_by_css(self) -> bool:
        if self.styles.get("display") == "none":
            return True
        if self.styles.get("visibility") in ("hidden", "collapse"):
            return True
        opacity = self.styles.get("opacity")
        if opacity is not None:
            try:
                if float(opacity) == 0.0:
                    return True
            except ValueError:
                pass
        return False

    @property
    def has_zero_size(self) -> bool:
        # `display: contents` wrappers have no box of their own, even when children are visible
        if self.styles.get("display") == "contents":
            return False
        return self.bounds is not None and (self.bounds[2] <= 0 or self.bounds[3] <= 0)


@dataclass
class ElementRef:
    agent_id: int
    backend_node_id: int
    frame_ordinal: int
    role: str
    name: str
    tag: str
    bounds: list[float] | None


# ---------------------------------------------------------------------------
# Part 1: Parse DOMSnapshot (visibility, boxes, live values, clickability)
# ---------------------------------------------------------------------------


def _rare_strings(rare: dict[str, Any] | None, strings: list[str]) -> dict[int, str]:
    if not rare:
        return {}
    return {
        node_idx: strings[str_idx] if 0 <= str_idx < len(strings) else ""
        for node_idx, str_idx in zip(rare.get("index", []), rare.get("value", []))
    }


def _parse_dom_snapshot(snapshot: dict[str, Any]) -> dict[int, DomNodeInfo]:
    """Flatten CDP DOMSnapshot into {backendNodeId: DomNodeInfo}."""
    strings: list[str] = snapshot.get("strings", [])
    dom_map: dict[int, DomNodeInfo] = {}

    for doc in snapshot.get("documents", []):
        nodes = doc.get("nodes", {})
        layout = doc.get("layout", {})

        backend_ids: list[int] = nodes.get("backendNodeId", [])
        node_names: list[int] = nodes.get("nodeName", [])
        attrs_list: list[list[int]] = nodes.get("attributes", [])

        input_values = _rare_strings(nodes.get("inputValue"), strings)
        text_values = _rare_strings(nodes.get("textValue"), strings)
        clickable_set = set((nodes.get("isClickable") or {}).get("index", []))
        checked_set = set((nodes.get("inputChecked") or {}).get("index", []))
        selected_set = set((nodes.get("optionSelected") or {}).get("index", []))

        # Map local node index -> (bounds, computed_styles)
        layout_map: dict[int, tuple[list[float] | None, dict[str, str]]] = {}
        l_indices: list[int] = layout.get("nodeIndex", [])
        l_bounds: list[list[float]] = layout.get("bounds", [])
        l_styles: list[list[int]] = layout.get("styles", [])

        for i, node_idx in enumerate(l_indices):
            bounds = l_bounds[i] if i < len(l_bounds) else None
            raw_style = l_styles[i] if i < len(l_styles) else []
            style_dict = {
                prop: strings[raw_style[j]]
                for j, prop in enumerate(COMPUTED_STYLES)
                if j < len(raw_style) and 0 <= raw_style[j] < len(strings)
            }

            prev = layout_map.get(node_idx)
            # If a node appears multiple times (e.g. wrapped inline text), prefer a non-zero box
            if prev is None or (
                prev[0] is not None
                and (prev[0][2] <= 0 or prev[0][3] <= 0)
                and bounds is not None
                and bounds[2] > 0
                and bounds[3] > 0
            ):
                layout_map[node_idx] = (bounds, style_dict)

        for idx, backend_id in enumerate(backend_ids):
            if backend_id <= 0:
                continue

            name_idx = node_names[idx] if idx < len(node_names) else -1
            tag = (strings[name_idx] if 0 <= name_idx < len(strings) else "").lower()

            attrs: dict[str, str] = {}
            if idx < len(attrs_list):
                flat = attrs_list[idx]
                for k in range(0, len(flat) - 1, 2):
                    k_idx, v_idx = flat[k], flat[k + 1]
                    if 0 <= k_idx < len(strings):
                        attrs[strings[k_idx].lower()] = (
                            strings[v_idx] if 0 <= v_idx < len(strings) else ""
                        )

            raw_val = input_values.get(idx, text_values.get(idx))
            if attrs.get("type", "").lower() == "password" and raw_val:
                raw_val = "***"

            bounds, styles = layout_map.get(idx, (None, {}))
            dom_map[backend_id] = DomNodeInfo(
                backend_node_id=backend_id,
                tag=tag,
                attrs=attrs,
                value=raw_val,
                checked=(idx in checked_set),
                selected=(idx in selected_set),
                is_clickable=(idx in clickable_set),
                bounds=bounds,
                styles=styles,
            )

    return dom_map


# ---------------------------------------------------------------------------
# Part 2: Walk Accessibility Tree & format compact LLM representation
# ---------------------------------------------------------------------------


def _ax_val(field: Any) -> Any:
    return field.get("value") if isinstance(field, dict) else field


def _clip(text: str, limit: int = 100) -> str:
    cleaned = " ".join(text.replace("\u200b", "").replace("\ufeff", "").split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 3] + "..."


def _in_viewport(
    bounds: list[float] | None,
    vp: tuple[float, float, float, float],
) -> bool:
    if bounds is None or len(bounds) < 4:
        return True
    sx, sy, vw, vh = vp
    x, y, w, h = bounds
    return w > 0 and h > 0 and (x + w > sx) and (y + h > sy) and (x < sx + vw) and (y < sy + vh)


def _collect_frames(frame_tree: dict[str, Any]) -> list[tuple[int, str, str]]:
    frames: list[tuple[int, str, str]] = []

    def walk(node: dict[str, Any]) -> None:
        frame = node.get("frame", {})
        fid = frame.get("id", "")
        if fid:
            frames.append((len(frames), fid, frame.get("url", "")))
        for child in node.get("childFrames") or []:
            walk(child)

    walk(frame_tree)
    return frames


def _render_frame_tree(
    ax_nodes: list[dict[str, Any]],
    dom_map: dict[int, DomNodeInfo],
    frame_ordinal: int,
    elements: dict[int, ElementRef],
    next_id: int,
    viewport_only: bool,
    vp: tuple[float, float, float, float],
) -> tuple[list[str], int]:
    if not ax_nodes:
        return [], next_id

    by_id: dict[str, dict[str, Any]] = {}
    referenced: set[str] = set()
    for n in ax_nodes:
        nid = str(n.get("nodeId", ""))
        if nid:
            by_id[nid] = n
            for cid in n.get("childIds") or []:
                referenced.add(str(cid))

    roots = [nid for nid in by_id if nid not in referenced] or [str(ax_nodes[0].get("nodeId", ""))]
    lines: list[str] = []
    visited: set[str] = set()

    def is_semantically_interactive(role_low: str, dom: DomNodeInfo | None) -> bool:
        if role_low in INTERACTIVE_ROLES:
            return True
        if dom is None:
            return False
        if dom.contenteditable:
            return True
        if dom.tag in ACTIONABLE_TAGS:
            if dom.tag == "input" and dom.attrs.get("type", "").lower() == "hidden":
                return False
            if dom.tag == "a" and "href" not in dom.attrs:
                return False
            return True
        return False

    def collect_leaf_text_if_no_controls(nid: str, depth: int = 0) -> str | None:
        """Return combined text for a clickable <div> ONLY if it contains no real controls."""
        if depth > 5 or nid not in by_id:
            return ""
        node = by_id[nid]
        role_low = str(_ax_val(node.get("role")) or "").lower()
        bid = node.get("backendDOMNodeId")
        dom = dom_map.get(bid) if isinstance(bid, int) else None

        if depth > 0 and is_semantically_interactive(role_low, dom):
            return None  # Contains a real button/link inside -> treat as container, not fake button

        if role_low == "statictext":
            return _clip(str(_ax_val(node.get("name")) or ""), 80)

        parts: list[str] = []
        for cid in node.get("childIds") or []:
            sub = collect_leaf_text_if_no_controls(str(cid), depth + 1)
            if sub is None:
                return None
            if sub:
                parts.append(sub)
        return _clip(" ".join(parts), 80)

    def walk(nid: str, depth: int, parent_name_low: str) -> None:
        nonlocal next_id
        if nid in visited or nid not in by_id:
            return
        visited.add(nid)

        node = by_id[nid]
        ignored = bool(node.get("ignored"))
        role = str(_ax_val(node.get("role")) or "")
        role_low = role.lower()
        name = _clip(str(_ax_val(node.get("name")) or ""))
        ax_value = _ax_val(node.get("value"))
        bid = node.get("backendDOMNodeId")
        dom = dom_map.get(bid) if isinstance(bid, int) else None
        children = [str(c) for c in (node.get("childIds") or [])]

        # 1. Skip genuinely hidden subtrees
        if dom is not None and dom.hidden_by_css:
            return
        if role_low in IGNORE_ROLES:
            return
        # 2. Rescue non-semantic clickable <div> / <span> (e.g. React onClick)
        rescued_clickable = False
        if (
            not ignored
            and role_low in ("generic", "group")
            and isinstance(bid, int)
            and dom is not None
            and dom.tag not in ("html", "body", "main")
            and not dom.has_zero_size
            and dom.styles.get("pointer-events") != "none"
            and (dom.is_clickable or dom.styles.get("cursor") == "pointer")
        ):
            leaf_text = collect_leaf_text_if_no_controls(nid)
            if leaf_text is not None and (name or leaf_text):
                rescued_clickable = True
                role = "button"
                role_low = "button"
                if not name:
                    name = leaf_text

        # 3. Promote children of ignored nodes or boring wrappers
        if not rescued_clickable and (ignored or role_low in WRAPPER_ROLES):
            for cid in children:
                walk(cid, depth, parent_name_low)
            return

        # 4. Keep StaticText unless it duplicates its parent button/heading label
        if role_low == "statictext":
            text_val = name or _clip(str(ax_value or ""))
            if not text_val or (parent_name_low and text_val.lower() == parent_name_low):
                return
            if viewport_only and dom and not _in_viewport(dom.bounds, vp):
                return
            lines.append(f'{"  " * depth}"{text_val}"')
            return

        actionable = isinstance(bid, int) and (
            rescued_clickable or is_semantically_interactive(role_low, dom)
        )

        # 5. Drop zero-size or off-screen interactive leaves
        if actionable and dom is not None:
            if dom.has_zero_size:
                return
            if viewport_only and not _in_viewport(dom.bounds, vp):
                return

        # 6. Gather useful states & values
        meta: list[str] = []
        live_val = dom.value if (dom and dom.value is not None) else (
            str(ax_value) if ax_value not in (None, "") else None
        )
        if role_low in ("textbox", "searchbox", "combobox", "spinbutton") or (
            dom and dom.tag in ("input", "textarea", "select")
        ):
            meta.append(f'value="{_clip(live_val, 80)}"' if live_val is not None else 'value=""')

        props = {
            p.get("name"): _ax_val(p.get("value"))
            for p in (node.get("properties") or [])
            if p.get("name") in IMPORTANT_AX_PROPS
        }
        for flag in ("disabled", "required", "focused", "readonly"):
            if props.get(flag) is True:
                meta.append(flag)
        for tri in ("checked", "expanded", "selected", "pressed", "invalid"):
            val = props.get(tri)
            if val not in (None, False, "false", "no"):
                meta.append(f"{tri}={val}")
        if "checked" not in props and dom and dom.checked:
            meta.append("checked=true")
        if "selected" not in props and dom and dom.selected:
            meta.append("selected=true")
        if props.get("level") is not None:
            meta.append(f"level={props['level']}")

        if dom and dom.tag == "input":
            input_type = dom.attrs.get("type", "").lower()
            if input_type not in ("", "text"):
                meta.append(f"type={input_type}")

        # 7. Emit line only if this node carries signal
        keep = actionable or bool(name) or bool(meta) or role_low in CONTAINER_ROLES
        if not keep:
            for cid in children:
                walk(cid, depth, parent_name_low)
            return

        indent = "  " * depth
        label_str = f' "{name}"' if name else ""
        meta_str = f" ({', '.join(meta)})" if meta else ""

        if actionable and isinstance(bid, int):
            agent_id = next_id
            next_id += 1
            elements[agent_id] = ElementRef(
                agent_id=agent_id,
                backend_node_id=bid,
                frame_ordinal=frame_ordinal,
                role=role,
                name=name,
                tag=dom.tag if dom else "",
                bounds=dom.bounds if dom else None,
            )
            lines.append(f"{indent}[{agent_id}] {role}{label_str}{meta_str}")
        else:
            lines.append(f"{indent}{role}{label_str}{meta_str}")

        # Don't re-emit inner text of a rescued clickable div (already used as its label)
        if not rescued_clickable:
            next_parent = name.lower() if name else parent_name_low
            for cid in children:
                walk(cid, depth + 1, next_parent)

    for root_id in roots:
        walk(root_id, 0, "")

    return lines, next_id


# ---------------------------------------------------------------------------
# Part 3: Reusable PageAgent (observe + deterministic CDP actions)
# ---------------------------------------------------------------------------


class PageAgent:
    def __init__(self, page: Page) -> None:
        self.page = page
        self.cdp: CDPSession = page.context.new_cdp_session(page)
        self.elements: dict[int, ElementRef] = {}
        for domain in ("Page.enable", "DOM.enable", "DOMSnapshot.enable", "Accessibility.enable"):
            try:
                self.cdp.send(domain)
            except PlaywrightError:
                pass

    def observe(self, viewport_only: bool = False) -> str:
        """Capture page tree and refresh the [id] -> backendNodeId lookup table."""
        frame_tree = self.cdp.send("Page.getFrameTree").get("frameTree", {})
        frames = _collect_frames(frame_tree)

        snapshot = self.cdp.send(
            "DOMSnapshot.captureSnapshot",
            {
                "computedStyles": COMPUTED_STYLES,
                "includeDOMRects": True,
            },
        )
        dom_map = _parse_dom_snapshot(snapshot)

        metrics = self.cdp.send("Page.getLayoutMetrics")
        vv = metrics.get("cssVisualViewport", {})
        css_w = float(vv.get("clientWidth", 1280.0))
        css_h = float(vv.get("clientHeight", 800.0))

        # Measure the real scale between DOMSnapshot bounds and CSS viewport
        snap_scale = 1.0
        docs = snapshot.get("documents", [])
        if docs:
            root_bounds = docs[0].get("layout", {}).get("bounds", [])
            if root_bounds and css_w > 0:
                snap_scale = root_bounds[0][2] / css_w

        vp = (
            float(vv.get("pageX", 0.0)) * snap_scale,
            float(vv.get("pageY", 0.0)) * snap_scale,
            css_w * snap_scale,
            css_h * snap_scale,
        )

        self.elements = {}
        all_lines: list[str] = []
        next_id = 1

        for frame_ordinal, frame_id, frame_url in frames:
            try:
                params = {"frameId": frame_id} if frame_ordinal > 0 else {}
                ax_nodes = self.cdp.send("Accessibility.getFullAXTree", params).get("nodes", [])
            except PlaywrightError:
                continue  # Skip cross-origin iframes (OOPIFs)

            frame_lines, next_id = _render_frame_tree(
                ax_nodes=ax_nodes,
                dom_map=dom_map,
                frame_ordinal=frame_ordinal,
                elements=self.elements,
                next_id=next_id,
                viewport_only=viewport_only,
                vp=vp,
            )
            if not frame_lines:
                continue
            if frame_ordinal > 0:
                all_lines.append(f"\n--- Frame {frame_ordinal} ({frame_url}) ---")
            all_lines.extend(frame_lines)

        return "\n".join(all_lines)

    def _get_ref(self, agent_id: int) -> ElementRef:
        if agent_id not in self.elements:
            raise ValueError(f"Unknown element ID [{agent_id}]. Call observe() first.")
        return self.elements[agent_id]

    def _get_clickable_center(self, backend_node_id: int) -> tuple[float, float]:
        self.cdp.send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": backend_node_id})

        # DOM.getContentQuads returns main-frame viewport coordinates (exact match for Input.dispatchMouseEvent)
        try:
            quads = self.cdp.send("DOM.getContentQuads", {"backendNodeId": backend_node_id}).get(
                "quads", []
            )
            if quads:
                q = quads[0]  # [x1, y1, x2, y2, x3, y3, x4, y4]
                return (q[0] + q[2] + q[4] + q[6]) / 4.0, (q[1] + q[3] + q[5] + q[7]) / 4.0
        except PlaywrightError:
            pass

        box = self.cdp.send("DOM.getBoxModel", {"backendNodeId": backend_node_id})
        q = box["model"]["content"]
        return (q[0] + q[2] + q[4] + q[6]) / 4.0, (q[1] + q[3] + q[5] + q[7]) / 4.0

    def click(self, agent_id: int) -> None:
        ref = self._get_ref(agent_id)
        cx, cy = self._get_clickable_center(ref.backend_node_id)
        self.cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy})
        self.cdp.send(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1},
        )
        self.cdp.send(
            "Input.dispatchMouseEvent",
            {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1},
        )

    def fill(self, agent_id: int, text: str, press_enter: bool = False) -> None:
        ref = self._get_ref(agent_id)
        self.cdp.send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": ref.backend_node_id})
        self.cdp.send("DOM.focus", {"backendNodeId": ref.backend_node_id})

        # Select existing text (works for <input>, <textarea>, and contenteditable) then clear
        resolved = self.cdp.send("DOM.resolveNode", {"backendNodeId": ref.backend_node_id})
        object_id = resolved.get("object", {}).get("objectId")
        if object_id:
            self.cdp.send(
                "Runtime.callFunctionOn",
                {
                    "objectId": object_id,
                    "functionDeclaration": """
                        function() {
                            if (typeof this.select === 'function') {
                                this.select();
                            } else if (this.isContentEditable) {
                                const range = document.createRange();
                                range.selectNodeContents(this);
                                const sel = window.getSelection();
                                sel.removeAllRanges();
                                sel.addRange(range);
                            }
                        }
                    """,
                },
            )
            for event_type in ("keyDown", "keyUp"):
                self.cdp.send(
                    "Input.dispatchKeyEvent",
                    {
                        "type": event_type,
                        "key": "Backspace",
                        "code": "Backspace",
                        "windowsVirtualKeyCode": 8,
                    },
                )

        self.cdp.send("Input.insertText", {"text": text})
        if press_enter:
            self.press_enter()

    def press_enter(self) -> None:
        self.cdp.send(
            "Input.dispatchKeyEvent",
            {
                "type": "keyDown",
                "key": "Enter",
                "code": "Enter",
                "text": "\r",
                "windowsVirtualKeyCode": 13,
            },
        )
        self.cdp.send(
            "Input.dispatchKeyEvent",
            {
                "type": "keyUp",
                "key": "Enter",
                "code": "Enter",
                "windowsVirtualKeyCode": 13,
            },
        )


# ---------------------------------------------------------------------------
# Part 4: Quick live test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()

       # try:
        page.goto("https://www.spotify.com/login", wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        agent = PageAgent(page)
        tree = agent.observe(viewport_only=True)
        print(tree)