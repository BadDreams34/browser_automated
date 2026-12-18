import datetime
from pydantic import BaseModel, Field, ValidationError, model_validator, HttpUrl, ConfigDict, TypeAdapter
from playwright.sync_api import sync_playwright, Error as PlaywrightError
from typing import Literal, Optional, Annotated, TypeAlias
from ollama import Client
import os
import sys
import time
from prompts import SUBTASK_OUTPUT_FEEDER,CHECK_SUBTASK, SUBTASK_COMPLETION_DECIDER, CREATE_SUBTASK_PROMPT, CREATE_INITIAL_SUBTASK, CREATE_NEXT_ACTION, TASK_COMPLETEION_DECIDER, CREATE_NEXT_ACTION_ERROR
from collections import Counter
from snapshot import snapshot_page, diff_snapshots


query = input("What should i do > ")

client = Client(
    host='http://localhost:11434',
)
MODEL = 'llama3.1:8b' # download a model in ollama and provide the name of the model here 
curr_page_url = ''

# complete task state management

# BROWSER TABS MANAGEMENT
class Tab:
    def __init__(self, id,page):
        self.tab_id = id
        self.page = page

class BrowserWindow:
    def __init__(self, context) -> None:
        self._tab_id = 1
        self.context = context
        self.opened_tabs = []
        self.current_visible_tab_id = None

    def create_new_tab(self):
        page = self.context.new_page()
        tab = Tab(self._tab_id, page)
        self.current_visible_tab_id = self._tab_id
        self._tab_id += 1
        self.opened_tabs.append(tab)
        page.bring_to_front()
        return page
    def get_or_create_blank_tab(self):
        for tab in self.opened_tabs:
            if not tab.page.is_closed() and tab.page.url in ("", "about:blank"):
                tab.page.bring_to_front()
                self.current_visible_tab_id = tab.tab_id
                return tab.page
        return self.create_new_tab()

    def switch_tab(self, tab_id):
        found = False
        for tab in self.opened_tabs:
            if tab.tab_id == tab_id:
                found = True
                page = tab.page
        if not found:
            raise ValueError("Given Tab_id is not valid")
        page.bring_to_front()
        self.current_visible_tab_id = tab_id
        return page


def current_browser_state(browser_window):
    '''Outputs the metadata of all the opened tabs along with their tab_ids and the currently opened url'''
    tabs = []
    for tab in browser_window.opened_tabs:
        tabs.append({
                "tab_id": tab.tab_id,
                "url": tab.page.url,
                "title": tab.page.title(),
                "is_current": (
                    tab.tab_id ==
                    browser_window.current_visible_tab_id
                )
            })
    return tabs


def corrected_tab(tab_id, browser_window):
    '''Returns the page corresponding to a given tab_id'''
    for tab in browser_window.opened_tabs:
        if tab.tab_id == tab_id:
            browser_window.current_visible_tab_id = tab_id
            return tab.page
    raise ValueError("Given Tab is not found in the list of currently opened tabs")

# TASK STATE
class Task:
   '''Class holding the task and all the subtasks created during the runtime'''
   def __init__(self, query, iscompleted=False) -> None:
        self.tasks = []
        self.query = query
        self.completed = iscompleted

   @property
   def task_status(self):
        last_idx = len(self.tasks) - 1
        subtasks = {}
        for i, subtask in enumerate(self.tasks):
            entry = {
                "description": subtask.description,
                "status": subtask.status,
                "endgoal": subtask.endgoal,
                "output": subtask.sub_task_execution_output,
            }
            if i == last_idx and subtask.status == "error_encountered":
                entry["last_page_changes"] = subtask.last_page_changes
                entry["error_encountered"] = subtask.error_occured
            subtasks[subtask.subtask_id] = entry
        return {
            "query": self.query,
            "completed": self.completed,
            "subtasks": subtasks,
        }

class Subtask:
    '''Class holding metadata about each subtask required during the execution'''
    _counter = 1
    def __init__(self, endgoal, description, dependent_tab = -1, output = None, status = "running", error = '') -> None:
        self.subtask_id = Subtask._counter
        Subtask._counter += 1
        self.description = description
        self.dependent_tab = dependent_tab 
        self.tab_id = []
        self.endgoal = endgoal
        self.executed_tasks = []
        self.last_page_changes = {}
        self.sub_task_execution_output = output
        self.status = status
        self.error_occured = error

class Subtask_think(BaseModel):
    possible_actions: list[str] = Field(
        description=(
            "Short list of valid single-phase actions you could take right now "
            "it can be one of Fill ,switch, click ,locate only"
        )
    )
    reasoning: str = Field(
        description=(
            "Compare the options above, rule out premature or unrequested ones, "
            "and explain which single action best advances original_query right now."
        )
    )
    description: str = Field(
        description="The single chosen subtask to execute next."
    )
    dependent_tab: int = Field(
        description="Exact tab_id from currently_opened_tabs for the chosen subtask, or -1 if a new/blank tab is needed."
    )
    endgoal: str = Field(
        description="One concrete, observable state proving ONLY this chosen subtask is finished."
    )
class Decision_format(BaseModel):
    """Determines whether the current subtask's expected endgoal has been achieved."""

    evidence: str = Field(
        description=(
            "List ONLY the directly observable facts from the current browser state: "
            "the current URL, relevant visible page text, key elements (including any "
            "populated `value` fields and whether a form submit button like Continue/Next "
            "is still on screen), and the results of previously executed actions. "
            "Do not invent evidence. If evidence is missing or ambiguous, state that explicitly."
        )
    )

    reason: str = Field(
        description=(
            "Compare EVERY requirement of the current subtask's description and expected "
            "endgoal against the observable evidence above. Note anything still missing or "
            "only partially done—for example, filling a field without submitting/advancing "
            "when proceeding is required, or merely opening a site/inbox without actually "
            "reading, selecting, or extracting the target item."
        )
    )

    decision: bool = Field(
        description=(
            "Decide strictly from `evidence` and `reason` above. Return true ONLY when "
            "every requirement of the subtask's expected endgoal is clearly proven by "
            "observable evidence. If any step, transition, or value is still missing, "
            "return false."
        )
    )
def navigate_url(url,page):
    '''navigates to a particular url on the given page'''
    while True: 
        try:
            page.goto(url,wait_until="load", timeout=10000)
            print(f"Sucessfully Loaded the page {url}")
            break
        except PlaywrightError as e:
            if e.name == "ERR_NETWORK_CHANGED" or e.name == "ERR_INTERNET_DISCONNECTED":
                print(f"Network error occurred. Retrying...")
                time.sleep(2)

def extract_visible_text(page):
   '''Extracts the visible text from the page'''
   try:
      visible_text = page.locator("body").inner_text(timeout=5000)
      return visible_text.strip()[:1000]
   except Exception as e:
      print(f"error during extraction {e}")
      return ""
   

def filter_elements(page_content):
    '''Remove fields from page content with Null values'''
    filtered = []
    for element in page_content:
        element_attributes = {'id': element['id'], 'tag': element['tag']}
        for key in ['role', 'type', 'name', 'placeholder','value', 'href']:
            if element.get(key):
                element_attributes[key] = element[key]

        if element.get('disabled'):
            element_attributes['disabled'] = True
        
        for key in ['checked', 'expanded', 'selected']:
            if element.get(key) is not None:
                element_attributes[key] = element[key]
        if element.get('contenteditable'):
            element_attributes['contenteditable'] = element['contenteditable']
        if element.get('parent_text'):
            element_attributes['parent_text'] = element['parent_text']
        if element.get('parent_interactive_id') is not None:
            element_attributes['parent_interactive_id'] = element['parent_interactive_id']
        filtered.append(element_attributes)
    return filtered
        
        
def extract_elements(page):
    '''extracts interactable elements from the page to be used in the script'''
    script = """
    () => {
        // Remove IDs from the previous extraction.
        document.querySelectorAll('[data_agent_id]').forEach(e => {
            e.removeAttribute('data_agent_id');
        });

        const selectors = [
            'button',
            'input:not([type="hidden"])',
            'textarea',
            'select',
            'a[href]',
            '[role="button"]',
            '[role="link"]',
            '[role="checkbox"]',
            '[role="radio"]',
            '[role="switch"]',
            '[role="tab"]',
            '[role="menuitem"]',
            '[role="option"]',
            '[role="combobox"]',
            '[role="searchbox"]',
            '[onclick]',
            '[tabindex]:not([tabindex="-1"])',
            '[contenteditable="true"]',
            'summary'
        ].join(',');

        const elements = Array.from(
            document.querySelectorAll(selectors)
        );

        const results = [];
        let index = 0;

        function getText(el) {
            return (el.innerText || el.textContent || '')
                .replace(/\\s+/g, ' ')
                .trim()
                .slice(0, 120);
        }

        function getAccessibleName(el) {
            // Explicit accessible name
            const ariaLabel = el.getAttribute('aria-label');
            if (ariaLabel) return ariaLabel.trim();

            // aria-labelledby
            const labelledBy = el.getAttribute('aria-labelledby');

            if (labelledBy) {
                const text = labelledBy
                    .split(/\\s+/)
                    .map(id => document.getElementById(id))
                    .filter(Boolean)
                    .map(getText)
                    .join(' ')
                    .trim();

                if (text) return text;
            }

            // Associated labels
            if (el.labels && el.labels.length) {
                const text = Array.from(el.labels)
                    .map(getText)
                    .filter(Boolean)
                    .join(' ');

                if (text) return text;
            }

            // Image alt, title, placeholder
            if (el.getAttribute('alt'))
                return el.getAttribute('alt');

            if (el.getAttribute('title'))
                return el.getAttribute('title');

            if (el.getAttribute('placeholder'))
                return el.getAttribute('placeholder');

            // Input button values
            if ( el.tagName === 'INPUT' &&
                ['submit', 'button', 'reset'].includes(
                    el.type?.toLowerCase()
                )
            ) {
                return el.value || '';
            }

            return getText(el);
        }

        function getSection(el) {
            const section = el.closest(
                'header, nav, main, aside, footer, form, ' +
                '[role="banner"], [role="navigation"], ' +
                '[role="main"], [role="complementary"], ' +
                '[role="dialog"], [role="search"]'
            );

            if (!section) return null;

            return {
                tag: section.tagName.toLowerCase(),
                name:
                    section.getAttribute('aria-label') ||
                    section.getAttribute('title') ||
                    ''
            };
        }

        function isVisible(el) {
            const style = window.getComputedStyle(el);
            const rect = el.getBoundingClientRect();

            if (
                style.display === 'none' ||
                style.visibility === 'hidden' ||
                Number(style.opacity) === 0 ||
                rect.width === 0 ||
                rect.height === 0 ||
                el.closest('[aria-hidden="true"], [inert]')
            ) {
                return false;
            }

            if (
                typeof el.checkVisibility === 'function' &&
                !el.checkVisibility({
                    checkOpacity: true,
                    checkVisibilityCSS: true
                })
            ) {
                return false;
            }

            // Must intersect the current viewport.
            if (
                rect.bottom <= 0 ||
                rect.right <= 0 ||
                rect.top >= window.innerHeight ||
                rect.left >= window.innerWidth
            ) {
                return false;
            }

            return true;
        }

        // First pass: identify visible interactive elements.
        elements.forEach(el => {
            if (!isVisible(el)) return;

            const id = index++;
            el.setAttribute('data_agent_id', id);

            const rect = el.getBoundingClientRect();

            const parent = el.parentElement;

            // Only direct text of the parent, not its entire subtree.
            const parentText = parent
                ? Array.from(parent.childNodes)
                    .filter(n => n.nodeType === Node.TEXT_NODE)
                    .map(n => n.textContent.trim())
                    .filter(Boolean)
                    .join(' ')
                    .slice(0, 100)
                : '';

            const disabled =
                el.matches(':disabled') ||
                el.getAttribute('aria-disabled') === 'true';

            results.push({
                id,

                tag: el.tagName.toLowerCase(),
                role: el.getAttribute('role'),
                type: el.getAttribute('type'),

                name: getAccessibleName(el),
                value: ['INPUT', 'TEXTAREA'].includes(el.tagName) && !['password', 'hidden', 'submit', 'button', 'reset', 'checkbox', 'radio', 'file'].includes(el.type?.toLowerCase()) ? el.value: null, 

                placeholder: el.getAttribute('placeholder'),
                href: el.tagName === 'A' ? el.href : null,

                parent_text: parentText,

                disabled,

                checked:
                    typeof el.checked === 'boolean'
                        ? el.checked
                        : null,

                expanded: el.getAttribute('aria-expanded'),
                selected: el.getAttribute('aria-selected'),

                contenteditable: el.isContentEditable,

                bounds: {
                    x: Math.round(rect.x),
                    y: Math.round(rect.y),
                    width: Math.round(rect.width),
                    height: Math.round(rect.height)
                }
            });
        });

        // Second pass: identify nested interactive elements.
        const idMap = new Map(
            results.map(item => [item.id, item])
        );

        results.forEach(item => {
            const el = document.querySelector(
                `[data_agent_id="${item.id}"]`
            );

            const parentInteractive = el?.parentElement?.closest(
                '[data_agent_id]'
            );

            item.parent_interactive_id = parentInteractive
                ? Number(parentInteractive.getAttribute('data_agent_id'))
                : null;
        });

        return results;
    }
    """
    return filter_elements(page.evaluate(script))


    
# next action structured output format
class ActionBase(BaseModel):
    model_config = ConfigDict(extra="forbid")
class ClickAction(ActionBase):
    action : Literal['click'] 

    selected_element_id : int = Field(
        description= "ID of the exact element from page_content to click. It must match an existing element ID. Never invent or modify an ID." 
    )
class FillAction(ActionBase):
    action : Literal['fill'] 
    selected_element_id : int = Field(
        description= "ID of the exact input or textarea element from page_content that must receive the text.It must match an existing element ID. Never invent or modify an ID."
             
    )
    fill_text : str = Field(
        description = "Exact text to enter into the selected element. Preserve intended spelling, capitalization and content."
    )
class LocateAction(ActionBase):
    action: Literal["locate"] 
    url: HttpUrl = Field(
        description=(
            "Exact HTTP/HTTPS URL to navigate to when a different webpage "
            "is required for further execution."
        )
    )
class SwitchAction(ActionBase):
    action: Literal["switch"] 

    tab_id: int = Field(
        description=(
            "Exact tab_id of an already opened browser tab. "
            "Choose it based on the current subtask."
        )
    )

NextAction: TypeAlias = Annotated[
    ClickAction | FillAction | LocateAction | SwitchAction,
    Field(discriminator="action")
]

adapter = TypeAdapter(NextAction)
next_action_schema = adapter.json_schema()
# semantic validation
def validate_action_fields(action, browser_window, curr_subtask_page, page_content):
    if isinstance(action, SwitchAction):
         if action.tab_id == browser_window.current_visible_tab_id:
            raise ValueError(f"Already on tab_id {action.tab_id}.")
         found = any(
            action.tab_id == tab.tab_id
            for tab in browser_window.opened_tabs
        )
         if not found:    
            print(current_browser_state(browser_window))
            raise ValueError("Target tab is not available in the list of currently opened tabs.")

    elif isinstance(action, LocateAction):
         if str(action.url).rstrip("/") == curr_subtask_page.url.rstrip("/"):
            raise ValueError("Already on this URL.")

    elif isinstance(action,(ClickAction, FillAction)):
        element = next(
            (
                element for element in page_content
                if element["id"] == action.selected_element_id
            ),
            None
        )
        if element is None:
            raise ValueError("The selected Element id is not present in page_content.")

        if isinstance(action, FillAction):
            tag = element["tag"].lower()
            input_type = (element.get("type") or "text").lower()
            is_fillable = (
                tag == "textarea"
                or (
                    tag == "input"
                    and input_type not in {
                        "button", "submit", "reset",
                        "checkbox", "radio", "file",
                        "image"
                    }
                )
                or element.get("contenteditable") is True
            )
            if not is_fillable:
                raise ValueError(
                    f"Element {element['id']} is not fillable."
                    f"Tag: {tag}, type: {input_type}, "
                    f"text: {element.get('text')}"
                )

main_task = Task(query)
with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://localhost:9222")
    default_context = browser.contexts[0]
    browser_window = BrowserWindow(default_context)
    curr_subtask_page = None
    while True:
        # subtask create
        if curr_subtask_page is not None and not curr_subtask_page.is_closed():
            curr_page_url = curr_subtask_page.url
            page_content = extract_elements(curr_subtask_page)
            visible_text = extract_visible_text(curr_subtask_page)
        else:
            curr_page_url = ""
            page_content = []
            visible_text = ''

        intermediate_subtask = client.chat(model=MODEL, messages=[
                {'role':'system', 'content': CREATE_SUBTASK_PROMPT},
                {'role':'user', 'content': f"curr_url : {curr_page_url}"},
                {'role':'user', 'content': f"task_status : {main_task.task_status}, current_page_contents : {page_content} "},
                {'role':'user', 'content': f"curr_page visual text content : {visible_text} \n currently_opened_tab_ids with urls currently opeend : {current_browser_state(browser_window)}"}
        ], format= Subtask_think.model_json_schema(),options={"temperature": 0})['message']['content']
        
        curr_subtask = Subtask_think.model_validate_json(intermediate_subtask)
        curr_subtask = Subtask(curr_subtask.endgoal, curr_subtask.description, dependent_tab=curr_subtask.dependent_tab)
        print(f"INTERMEDIATE SUBTASK : {intermediate_subtask}")
        has_valid_tab = any(
            t.tab_id == curr_subtask.dependent_tab for t in browser_window.opened_tabs
        )
        if curr_subtask.dependent_tab != -1 and has_valid_tab:
            curr_subtask_page = browser_window.switch_tab(curr_subtask.dependent_tab)
        else:
            curr_subtask_page = browser_window.get_or_create_blank_tab()
    
        while curr_subtask.status == "running":
            curr_page_url = curr_subtask_page.url
            page_content = extract_elements(curr_subtask_page)
            #next action 
            message = [
                    {'role': 'system', 'content' : CREATE_NEXT_ACTION},
                    {'role': 'user', 'content': f"current_web_page_url : {curr_page_url}, \n original user query : {query} \n page_content : {page_content} \n sub_task :{curr_subtask.description} \n task_history : {main_task.task_status} currently_opened_tab_ids with urls currently opeend : {current_browser_state(browser_window)}"}
            ]
            message_2 = [
                    {'role': 'system', 'content' : CREATE_NEXT_ACTION},
                    {'role': 'user', 'content': f" subtask_description : {curr_subtask.description} current status of the task : {main_task.task_status} \n current_web_page_url : {curr_page_url}, \n page_content : {page_content} \n previous five recently_executed_actions : {curr_subtask.executed_tasks[-5:]} currently_opened_tab_ids with urls currently opeend : {current_browser_state(browser_window)}"}
            ]

            next_action = client.chat(model=MODEL, messages= message_2,format = next_action_schema,options={"temperature": 0})['message']['content']
            #logging
            with open('input.txt', 'a', encoding='utf-8') as f:
                f.write(f"\n{datetime.datetime.now().strftime("%I:%M:%S %p")}\n {page_content}\n ACTION : {next_action} \n status : {main_task.task_status} \n {curr_subtask.description} \n last 5 : {curr_subtask.executed_tasks}")
            next_action = adapter.validate_json(next_action)
            validate_action_fields(next_action, browser_window=browser_window, curr_subtask_page= curr_subtask_page, page_content=page_content)


            before_snap = snapshot_page(curr_subtask_page, page_content)
            # automation
            if isinstance(next_action, SwitchAction):
                curr_subtask_page = browser_window.switch_tab(int(next_action.tab_id))
                curr_page_url = curr_subtask_page.url
                curr_subtask.executed_tasks.append(f"Sucessfully switched to the tab with id {next_action.tab_id} {curr_page_url}")
            elif isinstance(next_action, LocateAction):
                if curr_subtask_page.url not in ("", "about:blank"):
                    curr_subtask_page = browser_window.get_or_create_blank_tab()
                navigate_url(str(next_action.url), curr_subtask_page)
                curr_subtask.executed_tasks.append(f"Sucessfully located the page {next_action.url}")
                curr_page_url = next_action.url
            elif isinstance(next_action, (ClickAction, FillAction)):
                target_elem = next(
                    e for e in page_content
                    if e["id"] == next_action.selected_element_id
                )
                locator_elem = curr_subtask_page.locator(
                        f'[data_agent_id="{next_action.selected_element_id}"]'
                )
                if isinstance(next_action, ClickAction):
                    locator_elem.click(timeout=10000)
                    curr_subtask_page.wait_for_timeout(1500)
                    curr_subtask.executed_tasks.append(f"Sucessfully click on the element {target_elem} the page {curr_page_url}")
                else:
                    locator_elem.fill(next_action.fill_text,timeout=10000)
                    curr_subtask_page.wait_for_timeout(1500)
                    curr_subtask.executed_tasks.append(f"Sucessfully filled the text {next_action.fill_text} on the element {target_elem} on page {curr_page_url}")
            
            curr_page_url = curr_subtask_page.url
            page_content = extract_elements(curr_subtask_page)
            if isinstance(next_action, (SwitchAction, LocateAction)):
                page_changes = {
                    "url_changed": before_snap["url"] != curr_page_url,
                    "url_transition": f"{before_snap['url']} -> {curr_page_url}",
                }
            else:
                after_snap = snapshot_page(curr_subtask_page, page_content)
                page_changes = diff_snapshots(before_snap, after_snap)
            
            curr_subtask.last_page_changes = page_changes
            print(page_changes)

                
            # decision of curr_subtask being completed or not 
            messages=[
                {'role':'system', 'content':SUBTASK_COMPLETION_DECIDER},
                {'role': 'user', 'content': f"subtask description : {curr_subtask.description}, subtask_endgoal : {curr_subtask.endgoal} main task progress : {main_task.task_status} \n"},
                {'role':'user', 'content': f"page_changes_after_last_action: {page_changes}\n currnet page content : {page_content} curr_page visual text content : {extract_visible_text(curr_subtask_page)} \n previous five executed tasks : {curr_subtask.executed_tasks[-5:]} \n curr_url : {curr_page_url} ,\n currently_opened_tab_ids with urls currently opeend : {current_browser_state(browser_window)}"}
                ]
            
            subtask_decision = client.chat(model=MODEL, messages=messages, format= Decision_format.model_json_schema(),options={"temperature": 0})['message']['content']
            print(subtask_decision)
            subtask_decision = Decision_format.model_validate_json(subtask_decision)
            curr_subtask.status = "finished" if subtask_decision.decision else "error_encountered"
            if curr_subtask.status == "error_encountered":
                curr_subtask.error_occured = f"ERROR : {subtask_decision.reason} EVIDENCE SUPPORTING THAT FAILURE: {subtask_decision.evidence}"
            else:
                #store output of subtask
                messages=[
                            {'role':'system', 'content':SUBTASK_OUTPUT_FEEDER},
                            {'role': 'user', 'content': f"subtask Description : {curr_subtask.description} \n subtask expected endgoal : {curr_subtask.endgoal} \n previous five executed tasks : {curr_subtask.executed_tasks[-5:]}"},
                            {'role':'user', 'content': f"curr_url : {curr_page_url} curr_page visual text content : {extract_visible_text(curr_subtask_page)}, original query : {main_task.query} currently_opened_tab_ids with urls currently opeend : {current_browser_state(browser_window)}"}
                            ]
                output = client.chat(model=MODEL, messages=messages,options={"temperature": 0})['message']['content']
                curr_subtask.error_occured = ''
                curr_subtask.sub_task_execution_output = output
            main_task.tasks.append(curr_subtask)
#whenever something doesn't work minor tweaking it just means there is something core which is wrong
    