"""Task data model."""

VALID_PRIORITIES = (1, 2, 3)


class Task:
    def __init__(self, id, title, done=False, priority=2):
        if priority not in VALID_PRIORITIES:
            raise ValueError(f"priority must be 1, 2, or 3, got {priority!r}")
        self.id = id
        self.title = title
        self.done = bool(done)
        self.priority = priority

    def to_dict(self):
        return {
            "id": self.id,
            "title": self.title,
            "done": self.done,
            "priority": self.priority,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            id=data["id"],
            title=data["title"],
            done=data.get("done", False),
            priority=data.get("priority", 2),
        )

    def __repr__(self):
        return (
            f"Task(id={self.id!r}, title={self.title!r}, "
            f"done={self.done!r}, priority={self.priority!r})"
        )
