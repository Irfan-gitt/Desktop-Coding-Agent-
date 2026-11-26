"""Task operations. Functions take a task list and return results;
persistence is handled by storage.py."""

from taskman.models import Task


def _next_id(tasks):
    return max((t.id for t in tasks), default=0) + 1


def find_task(tasks, task_id):
    for t in tasks:
        if t.id == task_id:
            return t
    raise KeyError(f"no task with id {task_id}")


def add_task(tasks, title, priority=2):
    task = Task(id=_next_id(tasks), title=title, priority=priority)
    tasks.append(task)
    return task


def complete_task(tasks, task_id):
    task = find_task(tasks, task_id)
    task.done = True
    return task


def delete_task(tasks, task_id):
    task = find_task(tasks, task_id)
    tasks.remove(task)
    return task


def list_tasks(tasks, done=None, priority=None):
    result = tasks
    if done is not None:
        result = [t for t in result if t.done == done]
    if priority is not None:
        result = [t for t in result if t.priority == priority]
    return list(result)
