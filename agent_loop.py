from collections import Counter
from pydantic import BaseModel, Field, ValidationError, HttpUrl, ConfigDict
from ollama import Client
from typing import Annotated, Literal, TypeAlias
from page_representation import PageAgent
from playwright.sync_api import sync_playwright, Error as PlaywrightError
from prompts_agent import SYSTEM_PROMPT,DONE_CHECK_PROMPT
from snapshot import snapshot_page, diff_snapshots, format_diff, pause_if_blocked


# llm client listening to port 11434
ollama_client = Client(
    host='http://localhost:11434',
)

MODEL = 'qwen3:30b' # download a model in ollama and provide the name of the model here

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
class PressEnterAction(ActionBase):
    action: Literal["press_enter"]
class GotoAction(ActionBase):
    action: Literal["goto"]
    url: HttpUrl = Field(
        description="HTTP/HTTPS URL to open in the new tab."
    )
class SwitchTabAction(ActionBase):
    action: Literal["switch_tab"]
    tab_id: int = Field(
        description="Exact numeric index of an already opened tab (for '*t0' use 0, for 't1' use 1)."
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
    | SwitchTabAction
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
    memory_note: str | None = Field(
        default=None,
        description=(
            "Optional concise fact extracted from the current page to remember across "
            "steps and tabs (e.g., an OTP code, email address, price, or title). "
            "Leave null if there is no new useful info to save."
        ),
    )
    next_action: NextAction

class DoneCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_complete: bool = Field(
        description=(
            "True ONLY if every part of the Main Task is visibly complete on screen "
            "(or already fully answered in Saved Memory). False if any step remains."
        )
    )
    reason: str = Field(
        description=(
            "Brief explanation of what proves completion, OR exactly what step is still missing."
        )
    )


def main() -> None:
    main_query = input("What am i supposed to do for you? > ")
    task_history : list[str] = []
    main_task_history : list[str] = []
    task_no_action : list[int] = []
    loop_detection_str : str = ''
    last_diff : None | dict = None
    error = ''
    task_num = 0
    memory: list[str] = []

    with sync_playwright() as playwright:

        browser = playwright.chromium.connect_over_cdp("http://localhost:9222")
        #browser = playwright.chromium.launch(headless=False)
        context = browser.contexts[0] if browser.contexts else browser.new_context(viewport={"width": 1280, "height": 800})
        browser_window = BrowserWindow(browser, context)
        curr_page, curr_page_deter_agent = browser_window.create_new_tab()

        while task_num < 35:
            if curr_page is None or curr_page_deter_agent is None:
                curr_page, curr_page_deter_agent = browser_window.create_new_tab()
            page_tree = curr_page_deter_agent.observe(viewport_only=False)
            before_snap = snapshot_page(curr_page)
            memory_block = "\n".join(f"- {m}" for m in memory[-10:]) or "(empty)"
            history_block = (
                "\n".join(f"- {h}" for h in main_task_history[-8:]) or "(none yet)"
            )
            curr_state = (
                f"Main Task: {main_query}\n\n"
                f"Tabs:\n{browser_window.tab_representation}\n\n"
                f"Saved Memory:\n{memory_block}\n\n"
                f"Task History (last 8):\n{history_block}\n\n"
                f"Snapshot Diff:\n{format_diff(last_diff)}\n\n"
                f"Loop Status:\n{loop_detection_str or 'ok'}\n\n"
                f"error in previous response (if any) : \n {error} \n\n"
                f"DOM Elements:\n{page_tree}"
            )

            messages = [{'role':'system', 'content': SYSTEM_PROMPT},
                {'role':'user', 'content': curr_state}]
            resp =  ollama_client.chat(model=MODEL, messages=messages, format= AgentFormat.model_json_schema(),options={"temperature": 0, "num_ctx": 16384},)['message']['content']

            task_num += 1
            try:
                decision = AgentFormat.model_validate_json(resp)
            except ValidationError as e:
                error = str(e)
                continue
            error = ''
            if decision.memory_note:
                note = decision.memory_note.strip()
                if note and note not in memory:
                    memory.append(note)
                    print(f"[MEMORY SAVED] {note}")
            # action
            act = decision.next_action

            sig = f'{curr_page.url}:'
            label = ''
            action_error = ''
            try:
                if act.action == "click":
                    curr_page_deter_agent.click(act.selected_element_id)
                    sig += f"click:{act.selected_element_id}"
                    label = f"click [{act.selected_element_id}]"
                elif act.action == "fill":
                    curr_page_deter_agent.fill(
                        act.selected_element_id,
                        act.fill_text,
                        press_enter=act.press_enter,
                    )
                    sig += f"fill:{act.selected_element_id}:{act.fill_text}:enter={act.press_enter}"
                    label = f"fill [{act.selected_element_id}] '{act.fill_text}:enter={act.press_enter}'"
                elif act.action == "goto":
                    curr_page, curr_page_deter_agent = browser_window.create_new_tab()
                    if act.url:
                        browser_window.goto(curr_page, str(act.url))
                    sig += f"new_tab:{act.url}"
                    label = f"new_tab {act.url}".strip()
                elif act.action == "press_enter":
                    curr_page_deter_agent.press_enter()
                    sig += "press_enter"
                    label = "press_enter"
                elif act.action == "switch_tab":
                    curr_page, curr_page_deter_agent = browser_window.switch_tab(
                        act.tab_id
                    )
                    sig += f"switch_tab:{act.tab_id}"
                    label = f"switch_tab t{act.tab_id}"
                elif act.action == "done":
                    # recheck with another llm call if it is actually done?
                    check_state = (
                        f"Main Task: {main_query}\n\n"
                        f"Agent's Claimed Summary: {act.summary}\n\n"
                        f"Tabs:\n{browser_window.tab_representation}\n\n"
                        f"Saved Memory:\n{memory_block}\n\n"
                        f"Task History (last 8):\n{history_block}\n\n"
                        f"DOM Elements:\n{page_tree}"
                    )
                    check_messages = [
                        {"role": "system", "content": DONE_CHECK_PROMPT},
                        {"role": "user", "content": check_state},
                    ]
                    check_raw = ollama_client.chat(
                        model=MODEL,
                        messages=check_messages,
                        format=DoneCheck.model_json_schema(),
                        options={"temperature": 0, "num_ctx": 16384},
                    )["message"]["content"]
                    verdict = DoneCheck.model_validate_json(check_raw)
                    if verdict.is_complete:
                        print(f"\nDONE (verified): {act.summary}")
                        break
                    print(f"[DONE REJECTED] {verdict.reason}")
                    error = f"You called 'done' too early. Verifier feedback: {verdict.reason}"
                    sig += "done:rejected"
                    label = f"done (rejected: {verdict.reason})"

            except (ValueError, IndexError, PlaywrightError) as exc:
                action_error = str(exc)
            if curr_page is not None and not curr_page.is_closed():
                try:
                    curr_page.wait_for_timeout(1200)
                except PlaywrightError:
                    pass

            after_snap = pause_if_blocked(curr_page, snapshot_page(curr_page))
            if act.action in ['switch_tab','goto']:
                last_diff = None
                outcome = f"ERROR: {action_error}" if action_error else "tab_changed"
                task_no_action.append(1 if action_error else 0)
            else:
                last_diff = diff_snapshots(before_snap, after_snap)
                print(last_diff)
                outcome = f"ERROR: {action_error}" if action_error else ("no change" if last_diff["nothing_changed"] else "changed")
                task_no_action.append(1 if (action_error or last_diff["nothing_changed"]) else 0)

            main_task_history.append(f"{label} -> {outcome}")
            task_history.append(sig)
            print(sig)

            freq_map =  Counter(task_history[-4:])
            if task_num >= 4 and sum(task_no_action[-4:]) == 4:
                loop_detection_str = (
                    "No visible change in the last 4 actions. Replan and try a different approach."
                )
            elif freq_map:
                most_repeating_task = max(freq_map, key=freq_map.get)
                if freq_map[most_repeating_task] >= 2:
                    loop_detection_str = (
                        f"Action '{most_repeating_task}' was repeated {freq_map[most_repeating_task]} times in the last 4 steps. "
                        "Do not repeat it—replan."
                    )
                else:
                    loop_detection_str = ''
            else:
                loop_detection_str = ''
            #DEBUG
            print(decision.thought)
            print(f"LOOP :{loop_detection_str}")

if __name__ == "__main__":
    main()
