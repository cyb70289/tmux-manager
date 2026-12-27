from .config import Entry


class EntryOrder:
    """Stage only IDs; edits and frame saves keep using the live entries."""

    def __init__(self, entries: list[Entry]) -> None:
        self.ids = list(dict.fromkeys(entry.id for entry in entries))

    def apply(self, entries: list[Entry]) -> list[Entry]:
        rank = {eid: i for i, eid in enumerate(self.ids)}
        # Stable sort keeps new entries at the end in config order.
        return sorted(entries, key=lambda entry: rank.get(entry.id, len(rank)))

    def move(self, eid: str, left: float, right: float, centers: list[float]) -> bool:
        # Use the leading edge in either direction so wide and narrow pills
        # can pass each other without oscillating between slots.
        if len(centers) != len(self.ids) or eid not in self.ids:
            return False
        start = target = self.ids.index(eid)
        while target > 0 and left < centers[target - 1]:
            target -= 1
        if target == start:
            while target + 1 < len(centers) and right > centers[target + 1]:
                target += 1
        if target == start:
            return False
        self.ids.insert(target, self.ids.pop(start))
        return True
