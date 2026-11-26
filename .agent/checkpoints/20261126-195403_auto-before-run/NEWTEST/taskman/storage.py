"""Save and load tasks to a JSON file."""

import json
import os

from taskman.models import Task

DEFAULT_PATH = "tasks.json"


def save_tasks(tasks, path=DEFAULT_PATH):
    with open(path, "w", encoding="utf-8") as f:
        json.dump([t.to_dict() for t in tasks], f, indent=2)


def load_tasks(path=DEFAULT_PATH):
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return [Task.from_dict(item) for item in data]
