"""
Undo from the terminal (no chat needed).

  python undo.py "D:\\path\\to\\project"                 -> list snapshots
  python undo.py "D:\\path\\to\\project" diff            -> what the next undo would revert
  python undo.py "D:\\path\\to\\project" undo            -> undo the latest agent change
  python undo.py "D:\\path\\to\\project" restore <id>    -> go back to a specific snapshot
"""
import sys

from history import History, HistoryError, git_available


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    if not git_available():
        sys.exit("git was not found on PATH.")
    h = History(sys.argv[1])
    cmd = sys.argv[2] if len(sys.argv) > 2 else "list"
    try:
        if cmd == "list":
            entries = h.entries(30)
            if not entries:
                print("No history yet.")
            for e in entries:
                print(f"{e['id']}  {e['time']}  [{e['kind']}] {e['label']}")
            print(f"\n(history stored in: {h.git_dir})")
        elif cmd == "diff":
            print(h.diff(sys.argv[3] if len(sys.argv) > 3 else None))
        elif cmd in ("undo", "restore"):
            ref = sys.argv[3] if len(sys.argv) > 3 else None
            if cmd == "restore" and not ref:
                sys.exit("restore needs an id. Run 'list' first.")
            print(h.diff(ref))
            if input("\nRevert these changes? [y/N] ").strip().lower() != "y":
                print("Cancelled.")
                return
            target, saved = h.restore(ref)
            print(f"Done. Restored snapshot {target['id']}." + (
                f" (previous state saved as {saved})" if saved else ""))
        else:
            sys.exit(__doc__)
    except HistoryError as e:
        sys.exit(f"Error: {e}")


if __name__ == "__main__":
    main()
