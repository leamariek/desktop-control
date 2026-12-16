"""Read-only guidance over the current window. Suggestions carry no authority."""

import http.client
import json
import math
import os
from pathlib import Path
import re
import sys


# Only apply aliases when their corresponding labeled control actually exists.
ALIASES = {
    "settings": (
        "preferences",
        "options",
        "configuration",
        "adjust the program",
        "configure",
        "adjust how",
    ),
    "home": ("main view", "main page", "starting page", "go back to the start"),
    "preview": (
        "before printing",
        "see the finished page",
        "before i print",
        "see how it looks",
    ),
    "note": ("jot down", "take notes", "write a reminder", "make a note"),
    "search": ("look up", "search for", "find a word", "search box"),
    "next": ("go to the next", "continue to the next page"),
    "previous": ("previous page", "previous step"),
    "zoom in": ("enlarge", "make this bigger", "increase the zoom"),
    "zoom out": ("shrink", "make this smaller", "decrease the zoom"),
}
ENDPOINT = "127.0.0.1"
MODEL = "nomic-embed-text:latest"
KINDS = {
    "type": "empty text field",
    "tab": "tab",
    "click": "navigation button",
    "scroll": "scroll area",
    "toggle": "display option",
}


def words(value):
    return " ".join(re.findall(r"\w+", value.casefold()))


def direct(question, items):
    text = f" {words(question)} "
    labels = []
    for item in items:
        name = words(item["name"])
        aliases = ALIASES.get(name, ())
        if (len(name) >= 3 and f" {name} " in text) or any(
            f" {a} " in text for a in aliases
        ):
            labels.append(item)
    if not labels and any(
        s in text
        for s in (" enter text ", " type here ", " empty field ", " write here ")
    ):
        labels = [row for row in items if row["kind"] == "type"]
    return labels


def enabled():
    return os.getenv("DESKTOP_CONTROL_LOCAL_GUIDE") == "1"


def describe(item):
    name = item["name"]
    aliases = ALIASES.get(words(name), ())
    return " ".join((name, KINDS[item["kind"]], *aliases))


def suggest(question, items, cancel):
    from . import access, speech

    if cancel.is_set() or not question or not access.safe_name(question):
        return []
    items = [i for i in items if i.get("kind") in KINDS and access.safe_name(i["name"])]
    exact = direct(question, items)
    if exact or not enabled() or not items or len(items) > 32:
        return exact
    # Only an explicit Guide me request may use the optional local service.
    # The worker receives no window title, IDs, field values, screenshots or audio.
    payload = json.dumps([question, [describe(i) for i in items]]).encode("ascii")
    try:
        raw = speech._run(
            [sys.executable, "-IB", str(Path(__file__).resolve())],
            7,
            "Local guide unavailable",
            pcm=payload,
            cancel=cancel,
        )
        choice = json.loads(raw)
    except (ValueError, RuntimeError, OSError):
        return []
    if cancel.is_set() or type(choice) is not int or not 0 <= choice < len(items):
        return []
    return [items[choice]]


def local(path, data):
    # No proxies, redirects, model downloads or configurable remote endpoint.
    connection = http.client.HTTPConnection(ENDPOINT, 11434, timeout=5)
    try:
        connection.request(
            "POST",
            "/api/" + path,
            json.dumps(data),
            {"Content-Type": "application/json"},
        )
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("Local model unavailable.")
        return json.loads(response.read(2_000_000))
    finally:
        connection.close()


def rank(vectors):
    """Conservative threshold and margin. A weak result gives no suggestion."""
    query = vectors[0]
    scores = []
    for index, item in enumerate(vectors[1:]):
        if len(query) != len(item) or not query:
            return None
        score = sum(x * y for x, y in zip(query, item))
        if not math.isfinite(score) or abs(score) > 1.001:
            return None
        scores.append((score, index))
    scores.sort(reverse=True)
    if not scores or scores[0][0] < 0.67:
        return None
    if len(scores) > 1 and scores[0][0] - scores[1][0] < 0.09:
        return None
    return scores[0][1]


def embed(question, labels):
    info = local("show", {"model": MODEL})
    if (
        "embedding" not in info.get("capabilities", [])
        or info.get("remote_model")
        or info.get("remote_host")
        or info.get("details", {}).get("family") != "nomic-bert"
    ):
        return None
    prompts = ["search_query: " + question] + [
        "search_document: " + label for label in labels
    ]
    result = local(
        "embed",
        {
            "model": MODEL,
            "input": prompts,
            "keep_alive": "30s",
            "options": {"num_gpu": 0, "num_thread": 4},
        },
    )
    vectors = result["embeddings"]
    return rank(vectors) if len(vectors) == len(prompts) else None


if __name__ == "__main__":
    if not enabled():
        raise SystemExit(1)
    goal, labels = json.load(sys.stdin)
    print(json.dumps(embed(goal, labels)))
