"""A small, explicit grammar for one window and at most two reviewed actions."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

from . import access


@dataclass(frozen=True)
class Handoff:
    title: str
    command: str

    def __str__(self):
        return f"{self.title} · {self.command}"


@dataclass(frozen=True)
class Plan:
    first: str
    following: str | Handoff = ""
    field: str | None = None


@dataclass(frozen=True)
class Field:
    window: dict
    item: dict
    expires: float


QUOTES = {'"': '"', "“": "”", "'": "'", "‘": "’"}
CLARIFY = (
    'Use quotes around the exact text. Try “Type in Note: "Tulips" then open Settings”.'
)
SEPARATOR = r"(?:,\s*|\s+)(?:and then|then|and)\s+"


def quoted(value):
    end = value.find(QUOTES[value[0]], 1)
    if end < 1:
        raise ValueError(CLARIFY)
    return value[1:end], value[end + 1 :]


def spoken(text):
    """Speech rarely includes quote marks. Require an explicit word boundary."""
    text = text.strip()
    match = re.fullmatch(
        r"put (.{1,140}?) there([.?!]?|(?:,\s*|\s+)(?:and then|then|and) "
        r"(?:open|select|scroll) .+)",
        text,
        re.I,
    )
    if match and match[1][0] not in QUOTES and '"' not in match[1]:
        return f'Put "{match[1]}" there{match[2]}'
    return text


def navigation(text):
    """The only allowed continuation is tab selection or a single scroll."""
    text = text.strip().rstrip(".?!")
    if re.search(
        SEPARATOR + r"(?:open|click|type|press|write|scroll|select)\b", text, re.I
    ):
        raise ValueError("Review two steps at a time.")
    m = re.fullmatch(r"(?:open|select) (?:the )?(.{1,70}?)(?: tab)?", text, re.I)
    if m:
        text = f"Open the {m[1]} tab"
    if access.parse(text)[0] not in ("scroll", "tab") or text.lower().startswith(
        "highlight "
    ):
        raise ValueError("Follow with a tab or scroll request.")
    return text


def continuation(text):
    match = re.fullmatch(r"in (.{1,110}?),\s*((?:open|select|scroll) .+)", text, re.I)
    if match:
        if not access.safe_name(match[1]):
            raise ValueError("Choose an ordinary, named destination.")
        return Handoff(match[1], navigation(match[2]))
    return navigation(text)


def parse(text, field=None):
    question = re.fullmatch(
        r"(?:where do I (?:write|type|enter)|show me|highlight|find|where is) "
        r"(?:(?:the|a|an) )?(.{1,55}?)(?: field)?[.?!]?",
        text,
        re.I,
    )
    if question and not text.rstrip(".?!").lower().endswith(" tab"):
        return Plan(text, field=question[1])

    put = re.fullmatch(r"put (.+)", text, re.I)
    write = re.fullmatch(
        r"((?:type|write)(?: (?:in|into) [^:]{1,55}:)? )(.+)", text, re.I
    )
    if put or write:
        value = put[1] if put else write[2]
        if value[0] in QUOTES:
            literal, rest = quoted(value)
            if put:
                there = re.match(r" there\b", rest, re.I)
                if not there or field is None:
                    raise ValueError(
                        "Find a field first. Try “Show me the Note field”."
                    )
                rest = rest[there.end() :]
            if not literal or literal.strip() != literal:
                raise ValueError(CLARIFY)
            first = "Type " + literal if put else write[1] + literal
            if put and field.item["name"]:
                first = "Type in " + field.item["name"] + ": " + literal
            parsed = access.parse(first)
            if parsed[2] != literal:
                raise ValueError(CLARIFY)
            following = ""
            if rest not in ("", ".", "!", "?"):
                separator = re.match(SEPARATOR, rest, re.I)
                if not separator:
                    raise ValueError(CLARIFY)
                following = continuation(rest[separator.end() :])
            return Plan(first, following)
        if put or re.search(
            SEPARATOR
            + r"(?:in|open|select|scroll|type|click|write|press|send|delete)\b",
            value,
            re.I,
        ):
            raise ValueError(CLARIFY)
    if re.match(r"open ", text, re.I):
        steps = re.split(
            SEPARATOR + r"(?=(?:scroll|in)\b)", text, maxsplit=1, flags=re.I
        )
        if len(steps) == 2:
            return Plan(navigation(steps[0]), continuation(steps[1]))
    access.parse(text)
    return Plan(text)


def fingerprint(window, item):
    data = json.dumps([window, item], sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(data).hexdigest()


class Checkpoint:
    """Remember only a pending navigation review, never a write or approval."""

    def __init__(self, path):
        self.path = Path(path)

    def clear(self):
        self.path.unlink(missing_ok=True)

    def save(self, review):
        if review.item["kind"] not in ("tab", "scroll"):
            raise ValueError("Only navigation is resumable.")
        data = {
            "target": fingerprint(review.window, review.item),
            "direction": review.direction,
            "expires": time.time() + 120,
        }
        with tempfile.NamedTemporaryFile(
            mode="w", delete=False, dir=self.path.parent, encoding="ascii"
        ) as temp:
            json.dump(data, temp)
        try:
            os.replace(temp.name, self.path)
        finally:
            Path(temp.name).unlink(missing_ok=True)

    def take(self):
        # Consume before async inspection so a late result cannot clear newer work.
        try:
            if self.path.is_symlink() or self.path.stat().st_size > 512:
                return None
            data = json.loads(self.path.read_text("ascii"))
            if (
                isinstance(data, dict)
                and isinstance(data.get("expires"), (int, float))
                and time.time() < data["expires"] <= time.time() + 120
                and data.get("direction") in (0, 1, -1)
                and "target" in data
            ):
                return data
        except (FileNotFoundError, ValueError):
            pass
        finally:
            self.clear()
        return None


def resume(window, data, event):
    matches = [
        item
        for item in access.inspect(window, event)
        if fingerprint(window, item) == data["target"]
    ]
    if len(matches) != 1 or time.time() >= data["expires"] or event.is_set():
        raise ValueError("The target changed.")
    item = matches[0]
    if item["kind"] == "tab" and data["direction"] == 0:
        command = f"Open the {item['name']} tab"
    elif item["kind"] == "scroll" and data["direction"] in (1, -1):
        command = "Scroll down" if data["direction"] == 1 else "Scroll up"
        if item["name"]:
            command += " in " + item["name"]
    else:
        raise ValueError("Only navigation is resumable.")
    review = access.Review(window, command, event)
    if review.item != item:
        raise ValueError("The target changed.")
    return review
