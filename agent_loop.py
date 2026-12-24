
from page_representation import PageAgent
from playwright.sync_api import sync_playwright, Error as PlaywrightError

# I need to involve one react thing right now basically :
# i will give the agent stuff and it will provide a structured output

# i will provide it with tab states, given_main_task, current page content, last 8 tasks, snapshot diff , loop detection string which tells if there is a loop

# the agent is supposed to provide the correct agent id based on the given items along with either click, fill or goto or
# i got a new idea for tabs just give it tabs in a compact and cleaner way with an option to create a new tab or switch to earlier tabs which and this time it is concise and as much simple as the dom tree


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


# Tasks State
task_history = []
main_query = input("What am i supposed to do for you?")
loop_detection_str = ''
#TO DO : CONTINUE THE REST OF THE CODE FROM HERE


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=False)
    context = browser.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()

