from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import sys
from typing import Any

from playwright.sync_api import CDPSession, Error as PlaywrightError, Page, sync_playwright


ACTIONABLE_ROLES = {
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

ACTIONABLE_TAGS = {"a", "button", "input", "textarea", "select", "summary"}

# Structural/wrapper roles whose children are promoted without emitting a line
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

IMPORTANT_AX_PROPS = (
    "invalid",
    "required",
    "disabled",
    "checked",
    "expanded",
    "selected",
    "pressed",
    "focused",
    "readonly",
    "multiline",
    "level",
)

COMPUTED_STYLES = ["display", "visibility", "opacity", "pointer-events"]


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
    paint_order: int | None

    @property
    def contenteditable(self) -> bool:
        val = self.attrs.get("contenteditable")
        return val is not None and val.lower() not in ("false", "inherit")

    @property
    def hidden_by_style_or_size(self) -> bool:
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
        if self.bounds is not None and (self.bounds[2] <= 0 or self.bounds[3] <= 0):
            return True
        return False


@dataclass
class NodeRef:
    encoded_id: str
    frame_ordinal: int
    frame_id: str
    backend_node_id: int
    role: str
    name: str
    tag: str
    input_type: str
    bounds: list[float] | None


def _rare_string_map(rare: dict[str, Any] | None, strings: list[str]) -> dict[int, str]:
    if not rare:
        return {}
    out: dict[int, str] = {}
    for node_idx, str_idx in zip(rare.get("index", []), rare.get("value", [])):
        out[node_idx] = strings[str_idx] if 0 <= str_idx < len(strings) else ""
    return out


def _rare_bool_set(rare: dict[str, Any] | None) -> set[int]:
    return set(rare.get("index", [])) if rare else set()


def _parse_dom_snapshot(snapshot: dict[str, Any]) -> dict[int, DomNodeInfo]:
    """Flatten CDP DOMSnapshot.captureSnapshot into backendNodeId -> DomNodeInfo."""
    strings: list[str] = snapshot.get("strings", [])
    dom_map: dict[int, DomNodeInfo] = {}

    for doc in snapshot.get("documents", []):
        nodes = doc.get("nodes", {})
        layout = doc.get("layout", {})

        backend_ids: list[int] = nodes.get("backendNodeId", [])
        node_names: list[int] = nodes.get("nodeName", [])
        attrs_per_node: list[list[int]] = nodes.get("attributes", [])

        input_values = _rare_string_map(nodes.get("inputValue"), strings)
        text_values = _rare_string_map(nodes.get("textValue"), strings)
        checked_set = _rare_bool_set(nodes.get("inputChecked"))
        selected_set = _rare_bool_set(nodes.get("optionSelected"))
        clickable_set = _rare_bool_set(nodes.get("isClickable"))

        # Layout entries keyed by node index inside doc["nodes"]
        layout_map: dict[int, tuple[list[float] | None, dict[str, str], int | None]] = {}
        l_indices: list[int] = layout.get("nodeIndex", [])
        l_bounds: list[list[float]] = layout.get("bounds", [])
        l_styles: list[list[int]] = layout.get("styles", [])
        l_paint: list[int] = layout.get("paintOrder", [])

        for i, node_idx in enumerate(l_indices):
            bounds = l_bounds[i] if i < len(l_bounds) else None
            raw_style = l_styles[i] if i < len(l_styles) else []
            style_dict = {
                prop: strings[raw_style[j]]
                for j, prop in enumerate(COMPUTED_STYLES)
                if j < len(raw_style) and 0 <= raw_style[j] < len(strings)
            }
            paint_order = l_paint[i] if i < len(l_paint) else None

            prev = layout_map.get(node_idx)
            if prev is None:
                layout_map[node_idx] = (bounds, style_dict, paint_order)
            elif prev[0] is not None and (prev[0][2] <= 0 or prev[0][3] <= 0):
                if bounds is not None and bounds[2] > 0 and bounds[3] > 0:
                    layout_map[node_idx] = (bounds, style_dict, paint_order)

        for idx, backend_id in enumerate(backend_ids):
            if backend_id <= 0:
                continue

            name_idx = node_names[idx] if idx < len(node_names) else -1
            tag = (strings[name_idx] if 0 <= name_idx < len(strings) else "").lower()

            attrs: dict[str, str] = {}
            if idx < len(attrs_per_node):
                flat = attrs_per_node[idx]
                for k in range(0, len(flat) - 1, 2):
                    k_idx, v_idx = flat[k], flat[k + 1]
                    if 0 <= k_idx < len(strings):
                        key = strings[k_idx].lower()
                        val = strings[v_idx] if 0 <= v_idx < len(strings) else ""
                        attrs[key] = val

            raw_val: str | None = None
            if idx in input_values:
                raw_val = input_values[idx]
            elif idx in text_values:
                raw_val = text_values[idx]

            # Never leak raw password text into the LLM prompt
            if attrs.get("type", "").lower() == "password" and raw_val:
                raw_val = "***SET***"

            bounds, styles, paint_order = layout_map.get(idx, (None, {}, None))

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
                paint_order=paint_order,
            )

    return dom_map


def _collect_frames(frame_tree: dict[str, Any]) -> list[tuple[int, str, str]]:
    """Return [(frame_ordinal, frame_id, frame_url), ...] in DFS order."""
    collected: list[tuple[int, str, str]] = []

    def walk(node: dict[str, Any]) -> None:
        frame = node.get("frame", {})
        fid = frame.get("id", "")
        url = frame.get("url", "")
        if fid:
            collected.append((len(collected), fid, url))
        for child in node.get("childFrames", []) or []:
            walk(child)

    walk(frame_tree)
    return collected


def _ax_val(field: Any) -> Any:
    if isinstance(field, dict):
        return field.get("value")
    return field


def _clip(text: str, limit: int = 120) -> str:
    cleaned = " ".join(text.split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 3] + "..."


def _in_viewport(
    bounds: list[float] | None,
    scroll_x: float,
    scroll_y: float,
    vp_w: float,
    vp_h: float,
) -> bool:
    if bounds is None:
        return True
    x, y, w, h = bounds
    if w <= 0 or h <= 0:
        return False
    return (
        x + w > scroll_x
        and y + h > scroll_y
        and x < scroll_x + vp_w
        and y < scroll_y + vp_h
    )


def _format_ax_tree_for_frame(
    ax_nodes: list[dict[str, Any]],
    dom_map: dict[int, DomNodeInfo],
    frame_ordinal: int,
    frame_id: str,
    node_map: dict[str, NodeRef],
    viewport_only: bool,
    vp_metrics: tuple[float, float, float, float],
) -> list[str]:
    if not ax_nodes:
        return []

    by_id: dict[str, dict[str, Any]] = {}
    referenced_children: set[str] = set()
    for n in ax_nodes:
        nid = str(n.get("nodeId", ""))
        if not nid:
            continue
        by_id[nid] = n
        for cid in n.get("childIds", []) or []:
            referenced_children.add(str(cid))

    roots = [nid for nid in by_id if nid not in referenced_children]
    if not roots:
        roots = [str(ax_nodes[0].get("nodeId", ""))]

    lines: list[str] = []
    visited: set[str] = set()
    sx, sy, vw, vh = vp_metrics

    def is_actionable(role_low: str, dom_info: DomNodeInfo | None) -> bool:
        if role_low in ACTIONABLE_ROLES:
            return True
        if dom_info is None:
            return False
        if dom_info.is_clickable or dom_info.contenteditable:
            return True
        if dom_info.tag in ACTIONABLE_TAGS:
            if dom_info.tag == "input" and dom_info.attrs.get("type", "").lower() == "hidden":
                return False
            if dom_info.tag == "a" and "href" not in dom_info.attrs:
                return False
            return True
        return False

    def render_node(nid: str, depth: int, parent_name_low: str) -> None:
        if nid in visited or nid not in by_id:
            return
        visited.add(nid)

        node = by_id[nid]
        ignored = bool(node.get("ignored"))
        role = str(_ax_val(node.get("role")) or "")
        role_low = role.lower()
        name = _clip(str(_ax_val(node.get("name")) or ""))
        ax_value = _ax_val(node.get("value"))
        backend_id = node.get("backendDOMNodeId")
        dom_info = dom_map.get(backend_id) if isinstance(backend_id, int) else None
        children = [str(c) for c in (node.get("childIds") or [])]

        # Skip hidden subtrees when DOMSnapshot proves they aren't visible
        if dom_info is not None and dom_info.hidden_by_style_or_size:
            return

        # Drop redundant wrappers & ignored nodes, promoting their children
        if ignored or role_low in WRAPPER_ROLES:
            for cid in children:
                render_node(cid, depth, parent_name_low)
            return

        # Deduplicate StaticText that merely repeats its parent control/heading name
        if role_low == "statictext":
            text_val = name or _clip(str(ax_value or ""))
            if not text_val:
                return
            if parent_name_low and text_val.lower() == parent_name_low:
                return
            if viewport_only and dom_info and not _in_viewport(dom_info.bounds, sx, sy, vw, vh):
                return
            lines.append(f'{"  " * depth}"{text_val}"')
            return

        actionable = isinstance(backend_id, int) and is_actionable(role_low, dom_info)

        # Optional viewport culling for actionable leaves
        if viewport_only and dom_info and actionable:
            if not _in_viewport(dom_info.bounds, sx, sy, vw, vh):
                return

        # Collect compact state/attribute annotations
        meta_parts: list[str] = []

        live_val: str | None = None
        if dom_info is not None and dom_info.value is not None:
            live_val = dom_info.value
        elif ax_value is not None and str(ax_value) != "":
            live_val = str(ax_value)

        if role_low in ("textbox", "searchbox", "combobox", "spinbutton") or (
            dom_info is not None and dom_info.tag in ("input", "textarea", "select")
        ):
            if live_val is not None:
                meta_parts.append(f'value="{_clip(live_val, 80)}"')
            elif dom_info is not None and dom_info.tag == "input":
                meta_parts.append('value=""')

        props: dict[str, Any] = {}
        for p in node.get("properties", []) or []:
            pname = p.get("name")
            pval = _ax_val(p.get("value"))
            if pname in IMPORTANT_AX_PROPS:
                props[pname] = pval

        if props.get("invalid") not in (None, False, "false", "no"):
            meta_parts.append(f"invalid={props['invalid']}")
        if props.get("required") is True:
            meta_parts.append("required=true")
        if props.get("disabled") is True:
            meta_parts.append("disabled=true")
        if props.get("checked") not in (None, False, "false"):
            meta_parts.append(f"checked={props['checked']}")
        elif dom_info is not None and dom_info.checked:
            meta_parts.append("checked=true")
        if props.get("expanded") is not None:
            meta_parts.append(f"expanded={props['expanded']}")
        if props.get("selected") is True or (dom_info is not None and dom_info.selected):
            meta_parts.append("selected=true")
        if props.get("pressed") not in (None, False, "false"):
            meta_parts.append(f"pressed={props['pressed']}")
        if props.get("focused") is True:
            meta_parts.append("focused=true")
        if props.get("level") is not None:
            meta_parts.append(f"level={props['level']}")

        if dom_info is not None:
            if dom_info.tag == "a" and dom_info.attrs.get("href"):
                href = dom_info.attrs["href"].split("?")[0]
                meta_parts.append(f'href="{_clip(href, 80)}"')
            if dom_info.tag == "input" and dom_info.attrs.get("type"):
                input_type = dom_info.attrs["type"].lower()
                if input_type not in ("text", ""):
                    meta_parts.append(f"type={input_type}")

        # Decide whether to emit a line for this node
        keep_context = (
            actionable
            or bool(name)
            or bool(meta_parts)
            or role_low in ("rootwebarea", "webarea", "form", "alert", "status", "dialog", "navigation", "main")
        )

        if not keep_context:
            for cid in children:
                render_node(cid, depth, parent_name_low)
            return

        indent = "  " * depth
        label_part = f' "{name}"' if name else ""
        meta_part = f" {' '.join(meta_parts)}" if meta_parts else ""

        if actionable and isinstance(backend_id, int):
            encoded_id = f"{frame_ordinal}-{backend_id}"
            node_map[encoded_id] = NodeRef(
                encoded_id=encoded_id,
                frame_ordinal=frame_ordinal,
                frame_id=frame_id,
                backend_node_id=backend_id,
                role=role,
                name=name,
                tag=dom_info.tag if dom_info else "",
                input_type=(dom_info.attrs.get("type", "").lower() if dom_info else ""),
                bounds=dom_info.bounds if dom_info else None,
            )
            lines.append(f"{indent}[{encoded_id}] {role}{label_part}{meta_part}")
        else:
            lines.append(f"{indent}{role}{label_part}{meta_part}")

        # Avoid repeating the accessible name of buttons/links/headings on child StaticText
        next_parent_name = name.lower() if name else parent_name_low
        for cid in children:
            render_node(cid, depth + 1, next_parent_name)

    for root_id in roots:
        render_node(root_id, 0, "")

    return lines


def capture_hybrid_tree(
    page: Page,
    cdp: CDPSession,
    viewport_only: bool = False,
) -> tuple[str, dict[str, NodeRef], dict[str, int]]:
    """Capture CDP DOMSnapshot + AXTree and format Stagehand-style [frame-backendId] tree."""
    for domain in ("Page.enable", "DOM.enable", "DOMSnapshot.enable", "Accessibility.enable"):
        try:
            cdp.send(domain)
        except PlaywrightError:
            pass

    frame_tree = cdp.send("Page.getFrameTree").get("frameTree", {})
    frames = _collect_frames(frame_tree)

    snapshot = cdp.send(
        "DOMSnapshot.captureSnapshot",
        {
            "computedStyles": COMPUTED_STYLES,
            "includePaintOrder": True,
            "includeDOMRects": True,
        },
    )
    dom_map = _parse_dom_snapshot(snapshot)

    metrics = cdp.send("Page.getLayoutMetrics")
    vv = metrics.get("cssVisualViewport", {})
    vp_metrics = (
        float(vv.get("pageX", 0.0)),
        float(vv.get("pageY", 0.0)),
        float(vv.get("clientWidth", 1920.0)),
        float(vv.get("clientHeight", 1080.0)),
    )

    node_map: dict[str, NodeRef] = {}
    all_lines: list[str] = []
    total_ax_nodes = 0

    for frame_ordinal, frame_id, frame_url in frames:
        try:
            params = {"frameId": frame_id} if frame_ordinal > 0 else {}
            ax_resp = cdp.send("Accessibility.getFullAXTree", params)
        except PlaywrightError:
            # Cross-origin iframes (OOPIFs) live in separate CDP targets
            continue

        ax_nodes = ax_resp.get("nodes", [])
        total_ax_nodes += len(ax_nodes)

        frame_lines = _format_ax_tree_for_frame(
            ax_nodes=ax_nodes,
            dom_map=dom_map,
            frame_ordinal=frame_ordinal,
            frame_id=frame_id,
            node_map=node_map,
            viewport_only=viewport_only,
            vp_metrics=vp_metrics,
        )
        if not frame_lines:
            continue

        if frame_ordinal > 0:
            all_lines.append(f"\n--- Frame {frame_ordinal} ({frame_url}) ---")
        all_lines.extend(frame_lines)

    tree_text = "\n".join(all_lines)
    stats = {
        "frames_visited": len(frames),
        "ax_nodes_raw": total_ax_nodes,
        "dom_nodes_snapshot": len(dom_map),
        "lines_rendered": len(all_lines),
        "actionable_ids": len(node_map),
        "chars": len(tree_text),
    }
    return tree_text, node_map, stats


# ---------------------------------------------------------------------------
# Deterministic mapping back from [frameOrdinal-backendNodeId] to the live DOM
# ---------------------------------------------------------------------------
def _get_element_center(cdp: CDPSession, backend_node_id: int) -> tuple[float, float]:
    cdp.send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": backend_node_id})
    box = cdp.send("DOM.getBoxModel", {"backendNodeId": backend_node_id})
    quad = box["model"]["content"]  # [x1, y1, x2, y2, x3, y3, x4, y4]
    cx = (quad[0] + quad[2] + quad[4] + quad[6]) / 4.0
    cy = (quad[1] + quad[3] + quad[5] + quad[7]) / 4.0
    return cx, cy


def click_by_encoded_id(
    cdp: CDPSession,
    node_map: dict[str, NodeRef],
    encoded_id: str,
) -> None:
    ref = node_map.get(encoded_id)
    if ref is None:
        raise ValueError(f"Unknown element ID '{encoded_id}'.")

    cx, cy = _get_element_center(cdp, ref.backend_node_id)
    cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy})
    cdp.send(
        "Input.dispatchMouseEvent",
        {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1},
    )
    cdp.send(
        "Input.dispatchMouseEvent",
        {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1},
    )


def fill_by_encoded_id(
    cdp: CDPSession,
    node_map: dict[str, NodeRef],
    encoded_id: str,
    text: str,
) -> None:
    ref = node_map.get(encoded_id)
    if ref is None:
        raise ValueError(f"Unknown element ID '{encoded_id}'.")

    cdp.send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": ref.backend_node_id})
    cdp.send("DOM.focus", {"backendNodeId": ref.backend_node_id})

    # Select any existing value so Backspace clears cleanly on React/SPA inputs too
    resolved = cdp.send("DOM.resolveNode", {"backendNodeId": ref.backend_node_id})
    object_id = resolved.get("object", {}).get("objectId")
    if object_id:
        cdp.send(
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
        cdp.send(
            "Input.dispatchKeyEvent",
            {"type": "keyDown", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8},
        )
        cdp.send(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8},
        )

    cdp.send("Input.insertText", {"text": text})


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Capture a Stagehand-style hybrid DOM/AXTree with [frameId-backendNodeId] handles."
    )
    parser.add_argument("url", nargs="?", default="https://www.spotify.com/login")
    parser.add_argument("--cdp", default=None, help="Connect to existing Chrome, e.g. http://localhost:9222")
    parser.add_argument("--out", default="spotify_apc_tree.txt", help="File path to save the rendered tree")
    parser.add_argument("--viewport-only", action="store_true", help="Keep only elements inside current viewport")
    parser.add_argument("--wait-ms", type=int, default=2500, help="Wait after DOMContentLoaded for SPA hydration")
    args = parser.parse_args()

    with sync_playwright() as p:
        launched_browser = None
        if args.cdp:
            browser = p.chromium.connect_over_cdp(args.cdp)
            context = browser.contexts[0]
            page = context.new_page()
        else:
            launched_browser = p.chromium.launch(headless=True)
            context = launched_browser.new_context(viewport={"width": 1280, "height": 800})
            page = context.new_page()

        try:
            page.goto(args.url, wait_until="domcontentloaded", timeout=20000)
            page.wait_for_timeout(args.wait_ms)

            cdp = context.new_cdp_session(page)
            tree_text, node_map, stats = capture_hybrid_tree(
                page,
                cdp,
                viewport_only=args.viewport_only,
            )

            out_path = Path(args.out)
            out_path.write_text(tree_text, encoding="utf-8")

            print(f"URL: {page.url}")
            print(f"Stats: {stats}")
            print(f"Saved full tree to: {out_path.resolve()}\n")
            print(tree_text)

            # Example deterministic resolution back to DOM (uncomment to test):
            # click_by_encoded_id(cdp, node_map, "0-148")
            # fill_by_encoded_id(cdp, node_map, "0-142", "aradhya.baliyann829@gmail.com")
        finally:
            if launched_browser is not None:
                launched_browser.close()


if __name__ == "__main__":
    main()