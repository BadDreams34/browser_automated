import sys
from collections import Counter
from pydantic import BaseModel, Field, ValidationError, model_validator, HttpUrl, ConfigDict, TypeAdapter
from ollama import Client
from typing import Annotated, Literal, TypeAlias
from page_representation import PageAgent
from playwright.sync_api import sync_playwright, Error as PlaywrightError
from prompts_agent import SYSTEM_PROMPT
from snapshot import snapshot_page, diff_snapshots, format_diff

# I need to involve one react thing right now basically :
# i will give the agent stuff and it will provide a structured output

# i will provide it with tab states, given_main_task, current page content, last 8 tasks, snapshot diff , loop detection string which tells if there is a loop

# the agent is supposed to provide the correct agent id based on the given items along with either click, fill or goto or
# i got a new idea for tabs just give it tabs in a compact and cleaner way with an option to create a new tab or switch to earlier tabs which and this time it is concise and as much simple as the dom tree

# llm client listening to port 11434
ollama_client = Client(
    host='http://localhost:11434',
)

MODEL = 'llama3.1:8b' # download a model in ollama and provide the name of the model here

#Tabs Management
class BrowserWindow:
    ''' Basically Whenever a new tab is being needed you just create a new tab along with its own deter agent
    so that you don't ramble with clicks firstly All tabs have the browser and context as common
    and a new tab equates to a new page.'''
    def __init__(self, browser, context):
        self.tabs = []
        self.dt_agent = []
        self.context = context
        self.browser = browser
        self.active_tab = None

    def create_new_tab(self):
        page = self.context.new_page()
        deter_agent = PageAgent(page)
        self.active_tab = page
        self.tabs.append(page)
        self.dt_agent.append(deter_agent)
        return page, deter_agent

    def switch_tab(self, idx):
        self.active_tab = self.tabs[idx]
        self.active_tab.bring_to_front()
        return self.tabs[idx], self.dt_agent[idx]

    def close_tab(self, idx):
        page = self.tabs.pop(idx)
        self.dt_agent.pop(idx)
        page.close()
        if self.active_tab == page:
            self.active_tab = self.tabs[0] if self.tabs else None
            if self.active_tab is not None:
                self.active_tab.bring_to_front()
    def goto(self, page, url):
        if self.active_tab != page:
            raise ValueError("The Page is not currently visible on the screen")
        page.goto(url)

    @property
    def tab_representation(self):
        '''returns tabs in a string format '''
        tab_str = ''
        for i, page in enumerate(self.tabs):
            if self.active_tab == page:
                tab_str += f" *t{i} {page.title()} ({page.url})\n"
            else:
                tab_str += f"t{i} {page.title()} ({page.url})\n"
        return tab_str

#Structured Output Format
class ActionBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

class ClickAction(ActionBase):
    action: Literal["click"]
    selected_element_id: int = Field(
        description=(
            "ID of the exact element from page_content to click. "
            "Must match an existing element ID. Never invent or modify an ID."
        )
    )
class FillAction(ActionBase):
    action: Literal["fill"]
    selected_element_id: int = Field(
        description=(
            "ID of the exact input or textarea element from page_content that must receive the text. "
            "Must match an existing element ID. Never invent or modify an ID."
        )
    )
    fill_text: str = Field(
        description="Exact text to enter into the selected element. Preserve intended spelling, capitalization, and content."
    )
    press_enter: bool = Field(
        default=False,
        description="Set to true to immediately submit after typing (e.g., search bars or login forms)."
    )
class GotoAction(ActionBase):
    action: Literal["goto"]
    url: HttpUrl = Field(
        description="Exact HTTP/HTTPS URL to navigate to on the active tab when a different webpage is required."
    )
class PressEnterAction(ActionBase):
    action: Literal["press_enter"]
class NewTabAction(ActionBase):
    action: Literal["new_tab"]
    url: HttpUrl | None = Field(
        default=None,
        description="Optional HTTP/HTTPS URL to open in the new tab."
    )
class SwitchTabAction(ActionBase):
    action: Literal["switch_tab"]
    tab_id: int = Field(
        description="Exact numeric index of an already opened tab (for '*t0' use 0, for 't1' use 1)."
    )
class CloseTabAction(ActionBase):
    action: Literal["close_tab"]
    tab_id: int = Field(
        description="Exact numeric index of an opened tab to close (for 't1' use 1)."
    )
class DoneAction(ActionBase):
    action: Literal["done"]
    summary: str = Field(
        description="Clear final answer or summary confirming the main task is visibly complete."
    )

NextAction: TypeAlias = Annotated[
    ClickAction
    | FillAction
    | GotoAction
    | PressEnterAction
    | NewTabAction
    | SwitchTabAction
    | CloseTabAction
    | DoneAction,
    Field(discriminator="action"),
]

class AgentFormat(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thought: str = Field(
        description=(
            "Observe the current state including DOM, opened tabs, snapshot_diff, "
            "loop_detection_str (if non-empty), task_history, and main_task, "
            "and briefly think about the next immediate action."
        )
    )
    next_action: NextAction


# in loop detection if either nothing in the page is really changing like the page state THATS an error
# If the action proposed is already being proposed twice in last 4 calls THATS A LOOP


def main() -> None:
    main_query = input("What am i supposed to do for you?")
    task_history : list[str] = []
    #action_sigs : list[str] = []
    task_no_action : list[int] = []
    loop_detection_str : str = ''
    last_diff : None | dict = None
    response_hallucination = 0
    task_num = 0

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        browser_window = BrowserWindow(browser, context)
        curr_page, curr_page_deter_agent = browser_window.create_new_tab()

        while True:
            if curr_page is None or curr_page_deter_agent is None:
                curr_page, curr_page_deter_agent = browser_window.create_new_tab()
            page_tree = curr_page_deter_agent.observe(viewport_only=False)
            before_snap = snapshot_page(curr_page)
            history_block = (
                "\n".join(f"- {h}" for h in task_history[-8:]) or "(none yet)"
            )
            curr_state = (
                f"Main Task: {main_query}\n\n"
                f"Tabs:\n{browser_window.tab_representation}\n\n"
                f"Task History (last 8):\n{history_block}\n\n"
                f"Snapshot Diff:\n{format_diff(last_diff)}\n\n"
                f"Loop Status:\n{loop_detection_str or 'ok'}\n\n"
                f"DOM Elements:\n{page_tree}"
            )

            messages = [{'role':'system', 'content': SYSTEM_PROMPT},
                {'role':'user', 'content': curr_state}]
            output =  ollama_client.chat(model=MODEL, messages=messages, format= AgentFormat.model_json_schema(),options={"temperature": 0},)['message']['content']

            decision = AgentFormat.model_validate_json(output)
            # action
            act = decision.next_action

            sig = ''
            label = ''
            action_error = ''
            try:
                if act.action == "click":
                    curr_page_deter_agent.click(act.selected_element_id)
                    sig = f"click:{act.selected_element_id}"
                    label = f"click [{act.selected_element_id}]"
                elif act.action == "fill":
                    curr_page_deter_agent.fill(
                        act.selected_element_id,
                        act.fill_text,
                        press_enter=act.press_enter,
                    )
                    sig = f"fill:{act.selected_element_id}:{act.fill_text}"
                    label = f"fill [{act.selected_element_id}] '{act.fill_text}'"
                elif act.action == "goto":
                    browser_window.goto(curr_page, str(act.url))
                    sig = f"goto:{act.url}"
                    label = f"goto {act.url}"
                elif act.action == "press_enter":
                    curr_page_deter_agent.press_enter()
                    sig = "press_enter"
                    label = "press_enter"
                elif act.action == "new_tab":
                    curr_page, curr_page_deter_agent = browser_window.create_new_tab()
                    if act.url:
                        browser_window.goto(curr_page, str(act.url))
                    sig = f"new_tab:{act.url or ''}"
                    label = f"new_tab {act.url or ''}".strip()
                elif act.action == "switch_tab":
                    curr_page, curr_page_deter_agent = browser_window.switch_tab(
                        act.tab_id
                    )
                    sig = f"switch_tab:{act.tab_id}"
                    label = f"switch_tab t{act.tab_id}"
                elif act.action == "close_tab":
                    browser_window.close_tab(act.tab_id)
                    curr_page = browser_window.active_tab
                    curr_page_deter_agent = (
                        browser_window.dt_agent[browser_window.tabs.index(curr_page)]
                        if curr_page
                        else None
                    )
                    sig = f"close_tab:{act.tab_id}"
                    label = f"close_tab t{act.tab_id}"
                elif act.action == "done":
                    print(f"\nDONE: {act.summary}")
                    break
            except (ValueError, IndexError, PlaywrightError) as exc:
                action_error = str(exc)
                # TODO handling should be detereministic instead of feeding to task_history
            if curr_page is not None and not curr_page.is_closed():
                try:
                    curr_page.wait_for_timeout(1200)
                except PlaywrightError:
                    pass

            after_snap = snapshot_page(curr_page)
            last_diff = diff_snapshots(before_snap, after_snap)
#            outcome = f"ERROR: {action_error}" if action_error else ("no change" if last_diff["nothing_changed"] else "changed")

            #task_history.append(f"{label} -> {outcome}")
            task_history.append(sig)
            task_no_action.append(1 if (action_error or last_diff["nothing_changed"]) else 0)
            task_num += 1

            freq_map =  Counter(task_history[-4:])
            if task_num >= 4 and sum(task_no_action[-4:]) == 4:
                loop_detection_str = (
                    "No visible change in the last 4 actions. Replan and try a different approach."
                )
            elif freq_map:
                most_repeating_task = max(freq_map, key=freq_map.get)
                if freq_map[most_repeating_task] >= 2:
                    loop_detection_str = (
                        f"Action '{most_repeating_task}' was repeated {freq_map[most_repeating_task]}times in the last 4 steps. "
                        "Do not repeat it—replan."
                    )
                else:
                    loop_detection_str = ''
            else:
                loop_detection_str = ''

if __name__ == "__main__":
    main()
