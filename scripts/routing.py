"""Pure, deterministic turn selection. No model call decides who speaks."""

import json
import re
import unicodedata
from pathlib import Path

DEFAULTS = json.loads((Path(__file__).resolve().parent.parent / "examples" / "rules.json").read_text("utf-8"))
MODES = ("balanced", "everyone", "direct", "open")
CONTEXT = 12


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


def automatic(slot):
    return {"speaker": None, "replyTo": "question" if slot == 1 else "previous"}


def validate_slots(rows, limit, start=1):
    """Targets are one-based, earlier slots. No cycles and no repeated speakers."""
    if not isinstance(rows, list) or len(rows) != limit - start + 1:
        raise RoomError("Provide one route per speaking slot.")
    seen = set()
    checked = []
    for i, row in enumerate(rows, start):
        if not isinstance(row, dict) or set(row) != {"speaker", "replyTo"}:
            raise RoomError(f"Slot {i} needs speaker and replyTo.")
        name, target = row["speaker"], row["replyTo"]
        if name is not None:
            name = name_of(name)
            if name.casefold() in seen:
                raise RoomError(f"Choose a different speaker for slot {i}. Each agent speaks once.")
            seen.add(name.casefold())
        if target != "question" and not (i > 1 and
                (target == "previous" or type(target) is int and 1 <= target < i)):
            raise RoomError(f"Slot {i} can answer the question or an earlier slot.")
        checked.append({"speaker": name, "replyTo": target})
    return checked


def validate_rules(data):
    required = {"mode", "seconds", "voices"}
    if not isinstance(data, dict) or not required <= set(data) <= required | {"slots", "discussion"}:
        raise RoomError("Rules need mode, seconds, voices and optionally slots and discussion.")
    if data["mode"] not in MODES:
        raise RoomError("Choose balanced, open, everyone or direct.")
    if "discussion" in data or data["mode"] == "open":
        options = data.get("discussion")
        if (not isinstance(options, dict) or not {"turns", "order"} <= set(options) <= {"turns","order","linkLaps"}
                or options["order"] not in ("free", "loop") or type(options.get("linkLaps", False)) is not bool):
            raise RoomError("Choose free handoffs or a repeating slot plan and set a turn limit.")
        turns = options["turns"]
        if turns is not None and (type(turns) is not int or not 1 <= turns <= 10000):
            raise RoomError("Choose 1–10,000 turns or Unlimited.")
    if type(data["seconds"]) is not int or not 15 <= data["seconds"] <= 1800:
        raise RoomError("Turn time must be 15 to 1800 whole seconds.")
    voices = data["voices"]
    if not isinstance(voices, dict) or set(voices) != set(DEFAULTS["voices"]):
        raise RoomError("Give a speaker count for each room size from 2 to 10.")
    for size, count in voices.items():
        if type(count) is not int or not 1 <= count <= int(size):
            raise RoomError(f"For {size} agents, choose between 1 and {size} speakers.")
    if "slots" not in data:
        return data
    routes = data["slots"]
    if not isinstance(routes, dict) or not set(routes).issubset(voices):
        raise RoomError("Slot plans use room sizes 2 through 10.")
    return dict(data, slots={n: validate_slots(rows, voices[n]) for n, rows in routes.items()})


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
    proposal = {"mode": mode, "candidates": candidates, "limit": limit, "seconds": rules["seconds"]}
    slots = rules.get("slots", {}).get(str(size))
    if mode == "open":
        if size < 2:
            raise RoomError("Open discussion needs at least two available agents. Ask one directly instead.")
        proposal.update(limit=rules["discussion"]["turns"], order=rules["discussion"]["order"])
        if proposal["order"] == "loop":
            width = rules["voices"][str(min(size, 10))]
            if width < 2:
                raise RoomError("Set at least two speaking slots to repeat a loop.")
            proposal.update(width=width, slots=slots or [], linkLaps=rules["discussion"].get("linkLaps",False))
    if mode == "balanced" and slots:
        proposal["slots"] = slots
    return proposal


def order_for(people, proposal):
    present = {p["name"]: p for p in people if not p["muted"]}
    names = [n for n in proposal["candidates"] if n in present]
    if proposal["mode"] != "named":
        names.sort(key=lambda n: (present[n]["last_offer"], present[n]["id"]))
    return names


def positions(proposal, history):
    # Older rounds have consecutive positions. Gaps can occur when a preferred
    # speaker leaves and the only agents still available have reserved slots.
    return proposal.get("positions", list(range(1, len(history)+1)))


def route_rows(proposal, history, invited=None):
    """Project the same one-turn-at-a-time schedule used by the dispatcher."""
    limit = proposal["limit"]
    rows = proposal.get("slots") or [automatic(i) for i in range(1, limit+1)]
    issued = dict(zip(positions(proposal, history), history))
    opened = max(issued, default=0)
    used = {t["speaker"] for t in history}
    available = {n.casefold(): n for n in proposal["candidates"] if n not in used}
    reserved = {(r["speaker"] or "").casefold() for r in rows[opened:]}
    free = [name for key, name in available.items() if key not in reserved]
    result = []
    for i, row in enumerate(rows, 1):
        preferred = row["speaker"]
        target = row["replyTo"] if proposal["mode"] == "balanced" else "question"
        source = "rotation"
        if i <= opened:
            speaker = issued[i]["speaker"] if i in issued else None
        else:
            speaker = available.get((preferred or "").casefold())
            if speaker:
                source = "preferred"
            elif free:
                if invited in free and not preferred:
                    speaker, source = invited, "invited"
                else:
                    speaker = free[0]
                    if preferred:
                        source = "substitute"
                free.remove(speaker)
            if speaker:
                invited = None
        result.append({"slot": i, "speaker": speaker, "replyTo": target,
                       "preferred": preferred, "source": source})
    return result


def prepare_loop(proposal):
    """Resolve preferences just once. Each lap uses the same seats, even after a pass."""
    if proposal.get("order") == "loop":
        draft = dict(proposal, mode="balanced", limit=proposal["width"])
        proposal["cycle"] = route_rows(draft, [])


def next_in_discussion(proposal, history, root, people, last_answer):
    """Return at most one new offer. Neither unlimited nor a handoff fans out."""
    last = history[-1] if history else None
    count = last["ordinal"] if last else 0
    limit = proposal["limit"]
    if limit is not None and count >= limit:
        return None, "Turn limit reached"
    cycle = proposal.get("cycle")
    names = order_for(people, proposal)
    if cycle:
        seats = [s["speaker"] for s in cycle]
        names = [n for n in names if n in seats]
    if len(names) < 2:
        return None, "Fewer than two speakers available"
    quiet = set()
    for turn in reversed(history):
        if turn["result"]:
            break
        quiet.add(turn["speaker"])
    if all(n in quiet for n in names) or len(history) == CONTEXT and not last_answer:
        return None, "No more replies"
    parent = last_answer["id"] if last_answer else root
    fixed = False
    if cycle:
        start = seats.index(last["speaker"])+1 if last else 0
        index = next((start+i) % len(seats) for i in range(len(seats)) if seats[(start+i)%len(seats)] in names)
        row = cycle[index]
        speaker, target = row["speaker"], row["replyTo"]
        reason = "Repeating slot " + str(row["slot"])
        if target == "question":
            if index or not proposal.get("linkLaps"):
                parent = root
        elif target != "previous":
            parent = root
            for turn in reversed(history):
                pos = seats.index(turn["speaker"])
                if pos >= index:
                    break
                if cycle[pos]["slot"] == target:
                    parent = turn["result"] or root
                    break
    else:
        options = [n for n in names if not last or n != last["speaker"]]
        override = proposal.get("override")
        invited = last_answer.get("to") if last and last["result"] else None
        if override and last and override["after"] == last["id"] and override["speaker"] in options:
            speaker, parent = override["speaker"], override["parent"] or parent
            reason, fixed = "Host handoff", True
        elif invited in options:
            speaker, reason = invited, "Invited by the previous speaker"
        else:
            speaker, reason = options[0], "Least recently offered a turn"
    if last_answer and parent == last_answer["id"] and speaker == last_answer["from"]:
        parent = root
    return {"speaker":speaker, "parent":parent, "slot":count+1, "fixed":fixed, "reason":reason}, None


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
