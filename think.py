from playwright.sync_api import sync_playwright, Error as PlaywrightError
from ollama import Client

query = input("What should i do > ")

client = Client(
    host='http://localhost:11434',
)

MODEL = 'llama3.1:8b' # download a model in ollama and provide the name of the model here 
curr_page_url = ''


#task management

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
            }
            if i == last_idx:
                entry["previously_executed_action"] = 
                entry["last_page_changes"] = subtask.last_page_changes
            subtasks[subtask.subtask_id] = entry
        return {
            "query": self.query,
            "completed": self.completed,
            "subtasks": subtasks,
        }

class Subtask:
    '''Class holding metadata about each subtask required during the execution'''
    _counter = 1
    def __init__(self,  description, dependent_tab = -1, status = "running") -> None:
        self.subtask_id = Subtask._counter
        Subtask._counter += 1
        self.description = description
        self.dependent_tab = dependent_tab 
        #even this as just for current subtask self.status = status