"""Resolve questions only against controls exposed by the selected window."""

import re
import time

from . import access, tasks


KINDS = {
    "tab": "tab",
    "type": "empty field",
    "click": "button",
    "scroll": "scroll area",
    "toggle": "display setting",
}
NUMBERS = ("one", "two", "three", "four", "five", "six", "seven", "eight")
LIST = {
    "show controls",
    "list controls",
    "show numbers",
    "show labels",
    "what can i do here",
    "what's here",
    "what can you do here",
    "describe this window",
    "show me the controls",
    "what do you see",
}
CLEAR = {
    "hide numbers",
    "hide labels",
    "clear highlights",
    "clear the pointer",
    "clear pointer",
    "hide the pointer",
    "clear the screen",
    "clear marks",
}
POSITION = re.compile(r"(-?\d+),(-?\d+)")


def center(item):
    position = item.get("position")
    if isinstance(position, str) and (match := POSITION.fullmatch(position)):
        return int(match[1]), int(match[2])
    return None


def ordered(items):
    def order(item):
        xy = center(item)
        return (xy[1], xy[0]) if xy else (float("inf"), float("inf"))

    return sorted((i for i in items if i.get("kind") in KINDS), key=order)


def index(text):
    m = re.fullmatch(
        r"(?:show|highlight|find|point to)(?: me)?(?: number)? ([1-8]|[a-z]+)", text
    )
    if m and (m[1].isdigit() or m[1] in NUMBERS):
        return int(m[1]) - 1 if m[1].isdigit() else NUMBERS.index(m[1])
    return None


def label(item, limit=42):
    name = item["name"].strip()
    if len(name) > limit:
        name = name[: limit - 1] + "…"
    if item["kind"] == "toggle":
        return f"{name} · {'on' if item['checked'] else 'off'}"
    return (
        f"{name} · {KINDS[item['kind']]}" if name else KINDS[item["kind"]].capitalize()
    )


def question(text):
    option = re.fullmatch(
        r"(?:where|how) (?:do|can) i (?:turn|switch) (?:on|off) (?:the )?(.+?)",
        text.rstrip(".?!"),
        re.I,
    )
    if option:
        return option[1], "toggle"
    match = re.fullmatch(
        r"(?:where(?: is|'s| can i find| do i find)|show me|point (?:me )?to|"
        r"highlight|find|locate|how do i (?:get to|open|find|access)) "
        r"(?:the )?(.{1,110}?)",
        text.strip().rstrip("?.!"),
        re.I,
    )
    if not match:
        return None
    query = match[1]
    for suffix, kind in ((" tab", "tab"), (" field", "type"), (" button", "click")):
        if query.casefold().endswith(suffix):
            return query[: -len(suffix)], kind
    return query, None


def resolve(items, query, kind=None):
    """Favor exact names. Partial labels can only point, never choose between matches."""
    candidates = [i for i in items if not kind or i["kind"] == kind]
    query = query.casefold().strip()
    exact = [i for i in candidates if i["name"].casefold() == query]
    if exact or len(query) < 3:
        return exact
    pattern = re.compile(r"(?<!\w)" + re.escape(query) + r"(?!\w)")
    return [i for i in candidates if pattern.search(i["name"].casefold())]


def locate(window, item, event):
    if item["kind"] in ("type", "toggle"):
        return tasks.Field(window, item, time.time() + 30)
    if item["kind"] == "click":
        command = f"Click {item['name']}"
    elif item["kind"] == "tab":
        command = f"Highlight the {item['name']} tab"
    else:
        raise ValueError("Choose a tab, field or navigation button.")
    review = access.Review(window, command, event)
    if item != review.item:
        raise ValueError("Control moved. Try again.")
    return review
