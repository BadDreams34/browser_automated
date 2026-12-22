(() => {
const IGNORE_ROLES = new Set(['presentation', 'none', 'tooltip']);
const CONTAINER_ROLES = new Set([
        'banner', 'main', 'navigation', 'complementary', 'contentinfo',
        'search', 'region', 'form', 'dialog', 'group', 'listbox',
        'menu', 'menubar', 'tablist', 'toolbar', 'list', 'grid', 'table', 'tree'
    ]);

// Stamp an ID on interactive elements so the LLM can target them
const INTERACTIVE_ROLES = new Set([
    'button', 'link', 'textbox', 'combobox', 'checkbox',
    'radio', 'switch', 'tab', 'menuitem', 'option', 'slider'
]);
let nextId = 0;
document.querySelectorAll('[data_agent_id]').forEach(el => el.removeAttribute('data_agent_id'));

function get_role(el) {
    const role = el.getAttribute('role')?.trim().toLowerCase();
    if (role) {
        return role;
    }
    // native semantic tags categorisation
    const tagMap = {
            HEADER: 'banner', NAV: 'navigation', MAIN: 'main',
            FOOTER: 'contentinfo', ASIDE: 'complementary',
            BUTTON: 'button', A: 'link', INPUT: 'textbox', H1: 'heading', H2: 'heading'
        };
    return tagMap[el.tagName] || null;
}
function get_label(el, role) {
    const labelled_by = el.getAttribute('aria-labelledby');
    if (labelled_by) {
    const text = labelled_by.trim().split(/\s+/).map(id => document.getElementById(id)?.innerText?.trim()).filter(Boolean).join(' ');
if (text) return text.replace(/[\u200B-\u200D\uFEFF]/g, '').trim().slice(0,80)
}
const is_leaf_role = ['button', 'link', 'tab', 'heading'].includes(role);
const fallback_text = (el.children.length === 0 || is_leaf_role) ? el.innerText?.trim() || el.textContent?.trim() : '';   
    return (el.getAttribute('aria-label')?.trim() || 
        el.getAttribute('alt') ||
        el.getAttribute('placeholder') ||
        el.getAttribute('title') || 
        fallback_text  || '').replace(/[\u200B-\u200D\uFEFF]/g, '').trim().slice(0,80);
}
function in_viewport(el) {
    const rect = el.getBoundingClientRect();
    return (
        rect.width > 0 &&
        rect.height > 0 &&
        rect.bottom > 0 &&
        rect.right > 0 &&
        rect.top < window.innerHeight &&
        rect.left < window.innerWidth);
}

// understand that keeping a for loop and just trusting that it would return your answer and thus working ahead of time in it and later on doing the actual return as well
function build_tree(el) {
    const role = get_role(el);
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || el.getAttribute('aria-hidden') === 'true') {
        return [];
    }
    // understand that keeping a for loop and just trusting that it would return your answer and thus working ahead of time in it and later on doing the actual return as wellconst children = []
    const children = []
    Array.from(el.children).forEach((child) => {
        const child_nodes = build_tree(child)
        if (Array.isArray(child_nodes)) {
            children.push(...child_nodes);
        } else if (child_nodes) {
            children.push(child_nodes)
        }
    })

        if (!role || IGNORE_ROLES.has(role)) {
            return children;
        }

        if (children.length === 0 && !in_viewport(el)) {
        return [];
        }

        const node = {
            role,
        };

        if (CONTAINER_ROLES.has(role) && children.length > 0) { 
            node.children = children;
        }
        const label = get_label(el, role);
        if (!label && !children.length) return [];
        if (label) node.label = label;
        if (INTERACTIVE_ROLES.has(role)) {
            const id = nextId++;
            el.setAttribute('data_agent_id', id)
            node.id = id;
        
        if (el.matches(':disabled') || el.getAttribute('aria-disabled') === 'true') {
        node.disabled = true;
        }
        if (el.required || el.getAttribute('aria-required') === 'true') {
    node.required = true;
        }
        if (typeof el.checked === 'boolean' && el.checked) {
        node.checked = true;
        }
        const expanded = el.getAttribute('aria-expanded');
        if (expanded === 'true' || expanded === 'false') {
        node.expanded = expanded === 'true';
        }
        if (['INPUT','TEXTAREA'].includes(el.tagName) && el.type !== 'password' && el.value) {
            node.value = el.value.slice(0,80);
        }
    }
        return node;
    }
    return JSON.stringify(build_tree(document.body))
    })();