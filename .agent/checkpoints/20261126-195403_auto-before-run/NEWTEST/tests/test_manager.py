"""Plain-assert tests for taskman.manager."""

import os
import sys

# Make the NEWTEST package importable when run from any directory.
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from taskman import manager  # noqa: E402
from taskman.models import Task  # noqa: E402


def test_add_task_assigns_sequential_ids():
    tasks = []
    t1 = manager.add_task(tasks, "first")
    t2 = manager.add_task(tasks, "second", priority=3)
    assert t1.id == 1
    assert t2.id == 2
    assert t2.priority == 3
    assert len(tasks) == 2
    assert t1.done is False


def test_add_task_default_priority_is_2():
    tasks = []
    t = manager.add_task(tasks, "x")
    assert t.priority == 2


def test_complete_task_marks_done():
    tasks = []
    manager.add_task(tasks, "a")
    manager.complete_task(tasks, 1)
    assert tasks[0].done is True


def test_complete_missing_task_raises():
    tasks = []
    try:
        manager.complete_task(tasks, 99)
        assert False, "expected KeyError"
    except KeyError:
        pass


def test_delete_task_removes_it():
    tasks = []
    manager.add_task(tasks, "a")
    manager.add_task(tasks, "b")
    removed = manager.delete_task(tasks, 1)
    assert removed.title == "a"
    assert [t.id for t in tasks] == [2]


def test_delete_missing_task_raises():
    tasks = []
    try:
        manager.delete_task(tasks, 5)
        assert False, "expected KeyError"
    except KeyError:
        pass


def test_list_tasks_all():
    tasks = []
    manager.add_task(tasks, "a")
    manager.add_task(tasks, "b")
    assert len(manager.list_tasks(tasks)) == 2


def test_list_tasks_filter_by_done():
    tasks = []
    manager.add_task(tasks, "a")
    manager.add_task(tasks, "b")
    manager.complete_task(tasks, 1)
    done = manager.list_tasks(tasks, done=True)
    pending = manager.list_tasks(tasks, done=False)
    assert [t.id for t in done] == [1]
    assert [t.id for t in pending] == [2]


def test_list_tasks_filter_by_priority():
    tasks = []
    manager.add_task(tasks, "a", priority=1)
    manager.add_task(tasks, "b", priority=3)
    manager.add_task(tasks, "c", priority=1)
    p1 = manager.list_tasks(tasks, priority=1)
    assert [t.title for t in p1] == ["a", "c"]


def test_list_tasks_combined_filters():
    tasks = []
    manager.add_task(tasks, "a", priority=1)
    manager.add_task(tasks, "b", priority=1)
    manager.complete_task(tasks, 2)
    result = manager.list_tasks(tasks, done=True, priority=1)
    assert [t.title for t in result] == ["b"]


def test_invalid_priority_rejected():
    try:
        Task(id=1, title="x", priority=7)
        assert False, "expected ValueError"
    except ValueError:
        pass


if __name__ == "__main__":
    failures = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as e:
                failures += 1
                print(f"FAIL {name}: {e}")
    print("All tests passed." if failures == 0 else f"{failures} failed.")
    sys.exit(1 if failures else 0)
