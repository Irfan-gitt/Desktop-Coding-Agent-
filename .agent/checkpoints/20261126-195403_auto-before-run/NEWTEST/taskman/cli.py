"""Command-line interface for taskman."""

import argparse
import sys

from taskman import manager, storage


def build_parser():
    parser = argparse.ArgumentParser(prog="taskman", description="Manage tasks.")
    parser.add_argument(
        "--file", default=storage.DEFAULT_PATH, help="path to the JSON task file"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_add = sub.add_parser("add", help="add a task")
    p_add.add_argument("title")
    p_add.add_argument("-p", "--priority", type=int, choices=[1, 2, 3], default=2)

    p_done = sub.add_parser("done", help="mark a task complete")
    p_done.add_argument("id", type=int)

    p_del = sub.add_parser("delete", help="delete a task")
    p_del.add_argument("id", type=int)

    p_list = sub.add_parser("list", help="list tasks")
    p_list.add_argument("--done", action="store_true", help="only completed tasks")
    p_list.add_argument("--pending", action="store_true", help="only pending tasks")
    p_list.add_argument("-p", "--priority", type=int, choices=[1, 2, 3])

    return parser


def run(argv=None):
    args = build_parser().parse_args(argv)
    tasks = storage.load_tasks(args.file)

    try:
        if args.command == "add":
            task = manager.add_task(tasks, args.title, args.priority)
            storage.save_tasks(tasks, args.file)
            print(f"Added task {task.id}: {task.title}")

        elif args.command == "done":
            task = manager.complete_task(tasks, args.id)
            storage.save_tasks(tasks, args.file)
            print(f"Completed task {task.id}: {task.title}")

        elif args.command == "delete":
            task = manager.delete_task(tasks, args.id)
            storage.save_tasks(tasks, args.file)
            print(f"Deleted task {task.id}: {task.title}")

        elif args.command == "list":
            done = True if args.done else (False if args.pending else None)
            items = manager.list_tasks(tasks, done=done, priority=args.priority)
            if not items:
                print("No tasks.")
            for t in items:
                mark = "x" if t.done else " "
                print(f"[{mark}] {t.id}. (p{t.priority}) {t.title}")

    except KeyError as e:
        print(f"Error: {e.args[0]}", file=sys.stderr)
        return 1
    return 0
