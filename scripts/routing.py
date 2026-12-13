"""Pure, deterministic turn selection. No model call decides who speaks."""

import json
import re
import unicodedata
from pathlib import Path

DEFAULTS = json.loads((Path(__file__).resolve().parent.parent / "examples" / "rules.json").read_text("utf-8"))
MODES = ("balanced", "everyone", "direct")


class RoomError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def name_of(raw):
    if not isinstance(raw, str):
        raise RoomError("Enter your display name.")
    name = unicodedata.normalize("NFKC", raw.strip())
    if not 1 <= len(name) <= 32 or not name[0].isalnum():
        raise RoomError("Use 1–32 characters and start with a letter or number.")
    if any(not (c.isalnum() or c in " _-." or unicodedata.category(c).startswith("M")) for c in name):
        raise RoomError("Use letters, numbers, spaces, dots, hyphens or underscores.")
    if name.casefold() in {"all", "everyone", "system", "room"} or "  " in name:
        raise RoomError("Choose a different name. This one is reserved or has double spaces.")
    return name


def validate_rules(data):
    if not isinstance(data, dict) or set(data) != set(DEFAULTS):
        raise RoomError("Rules need exactly mode, seconds and voices.")
    if data["mode"] not in MODES:
        raise RoomError("Choose balanced, everyone or direct.")
    if type(data["seconds"]) is not int or not 15 <= data["seconds"] <= 1800:
        raise RoomError("Turn time must be 15 to 1800 whole seconds.")
    voices = data["voices"]
    if not isinstance(voices, dict) or set(voices) != set(DEFAULTS["voices"]):
        raise RoomError("Give a speaker count for each room size from 2 to 10.")
    for size, count in voices.items():
        if type(count) is not int or not 1 <= count <= int(size):
            raise RoomError(f"For {size} agents, choose between 1 and {size} speakers.")
    return data


def mentions(text, people, *, strict=True):
    """Resolve complete names, including spaces. Never wake everyone on a typo."""
    names = sorted([p["name"] for p in people] + ["all", "everyone"], key=len, reverse=True)
    found = []
    for token in re.finditer(r"(?<![\w@])@(?=\w)", text):
        tail = text[token.end():]
        match = next((n for n in names if re.match(re.escape(n) + r"(?![\w-]|\.\w)", tail, re.I)), None)
        if match and match not in found:
            found.append(match)
        elif not match and strict:
            raise RoomError("That @name is not in this room. Choose someone from the roster.")
    return found


def plan(people, sender, text, rules, target=None):
    """Freeze eligibility on submission. Fair order is decided when the floor opens."""
    active = [p for p in people if p["name"] != sender]
    eligible = [p["name"] for p in active if p["client"] != "human" and not p["muted"]]
    asked = [target] if target else mentions(text, people)
    if sender in asked:
        raise RoomError("Choose someone else to answer.")
    if asked and any(n in ("all", "everyone") for n in asked):
        mode, candidates = "everyone", eligible
    elif asked:
        if any(n not in [p["name"] for p in active] for n in asked):
            raise RoomError("That participant is no longer in the room.")
        if any(p["muted"] and p["name"] in asked for p in active):
            raise RoomError("That agent is listening only. Choose another speaker.")
        mode, candidates = "named", [n for n in asked if n in eligible]
    else:
        mode, candidates = rules["mode"], eligible
    size = len(candidates)
    limit = size
    if mode == "balanced" and size > 1:
        limit = rules["voices"][str(min(size, 10))]
    if mode == "direct":
        limit = 0
    return {"mode": mode, "candidates": candidates, "limit": limit, "seconds": rules["seconds"]}


def order_for(people, proposal):
    present = {p["name"]: p for p in people if not p["muted"]}
    names = [n for n in proposal["candidates"] if n in present]
    if proposal["mode"] != "named":
        names.sort(key=lambda n: (present[n]["last_offer"], present[n]["id"]))
    return names


def direction(mode, index, total):
    if mode == "named":
        return "Direct question", "Answer the person who asked."
    if mode == "everyone":
        return "Everyone gets one turn", "Give your own view. Build on what others have said."
    if index == 0:
        return "Longest since last turn", "Open with a clear answer to the original question."
    if index == total - 1 and total > 2:
        return "Closing perspective", "Connect the strongest points and add a conclusion."
    if index == 1:
        return "Second perspective", "Respond directly to the preceding point. Add something new."
    return "Different perspective", "Contribute an example or an overlooked angle."
