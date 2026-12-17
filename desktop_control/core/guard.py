"""The guard: ordinary code outside the model that classifies an action by target and effect.

Rule 4 in core/__init__.py. Screen content (control names and roles) can only raise a
verdict: nothing read from the screen marks an action as safe. Reasons are fixed
codes, never screen text, so a verdict is safe to log.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from . import actions
from .model import Action, Box, Control, Frame, Verdict

# Effects that pause for review, recognized in control names and roles (English and German).
EFFECTS: dict[str, re.Pattern[str]] = {
    "send": re.compile(
        r"\b(send|submit|reply|reply all|post|tweet|(?:post |add )comment|absenden|senden|antworten|abschicken)\b"
    ),
    "publish": re.compile(
        r"\b(publish|share|deploy|(?:create|draft|new) release|upload|merge|push|go live|veröffentlichen|teilen"
        r"|hochladen)\b"
    ),
    "delete": re.compile(
        r"\b(delete|remove|erase|discard|trash|uninstall|wipe|destroy|revoke|empty bin|empty trash"
        r"|löschen|entfernen|verwerfen|papierkorb|deinstallieren)\b"
    ),
    "pay": re.compile(
        r"\b(pay|buy|purchase|order|place order|checkout|check out|subscribe|donate|transfer|bezahlen|kaufen"
        r"|bestellen|zahlungspflichtig|abonnieren|überweisen)\b"
    ),
    "credentials": re.compile(
        r"\b(password|passphrase|passcode|pin|secret|token|api key|sign in|log in|login|2fa|otp|one-time code"
        r"|passwort|kennwort|anmelden|einloggen)\b"
    ),
    "permission": re.compile(
        r"\b(allow|grant|permit|authori[sz]e|trust|install|run anyway|always allow|administrator|sudo"
        r"|erlauben|zulassen|gewähren|vertrauen|installieren)\b"
    ),
}
CREDENTIAL_ROLES = frozenset({"password text", "password", "password field", "passwordbox"})
DIALOG_ROLES = frozenset({"alert", "dialog", "alert dialog", "authentication dialog"})
ALERT_ROLES = DIALOG_ROLES - {"dialog"}
# In an alert these answer a question the guard has not read: they confirm something.
AFFIRM = re.compile(
    r"^(ok|okay|yes|continue|proceed|confirm|replace|overwrite|ja|weiter|fortfahren|bestätigen|ersetzen"
    r"|überschreiben)\b"
)
# Roles that only contain other controls: hitting one does not identify a target.
CONTAINER_ROLES = frozenset(
    {"", "window", "frame", "pane", "panel", "filler", "document", "document frame", "scroll pane",
     "application", "unknown", "layered pane", "root pane", "viewport", "group", "section", "canvas"}
)

# Focusing a text area has no effect of its own, so it needs no name. What is typed
# there, and the keys that commit it, are judged on their own.
TEXT_ROLES = frozenset({"text", "text area", "entry", "text box", "document text", "paragraph"})
# Elements an application reports by name that only show or hold content.
STATIC_ROLES = frozenset(
    {"label", "static", "heading", "paragraph", "section", "panel", "filler", "scroll pane", "split pane",
     "viewport", "grouping", "group", "list", "list box", "tree", "tree table", "table", "table row", "page tab list",
     "document web", "document text", "document spreadsheet", "document frame", "form", "article", "landmark",
     "status bar", "tool bar", "menu bar", "separator", "block quote", "description list", "layered pane"}
)
# Elements on which Enter opens or confirms the element itself.
ITEM_ROLES = frozenset({"table cell", "list item", "tree item", "icon", "desktop icon", "menu item", "menu",
                        "check menu item", "radio menu item", "page tab", "link", "combo box"})
# Elements that make a dialog a form rather than a question.
INPUT_ROLES = TEXT_ROLES | {"table cell", "list item", "tree item", "check box", "radio button", "combo box",
                            "spin button", "slider", "toggle button", "switch", "page tab"}
# What Enter may trigger beyond the focused element: the default action of its surface.
COMMIT_EFFECTS = frozenset({"send", "publish", "pay", "credentials", "permission"})

# Keys are compared as (modifier set, main keysym) after the body's own name
# resolution (`x11.parse_chord`), so aliases (control, ctrl_l), modifier order and
# KP_Enter all land on the same chord.
_MOD_CLASS = {
    0xFFE1: "shift", 0xFFE2: "shift", 0xFFE3: "ctrl", 0xFFE4: "ctrl", 0xFFE9: "alt", 0xFFEA: "alt",
    0xFFEB: "super", 0xFFEC: "super", 0xFE03: "altgr",
}
_RETURN, _KP_ENTER, _SPACE, _DELETE = 0xFF0D, 0xFF8D, 0x20, 0xFFFF
_FOLD = {_KP_ENTER: _RETURN}
Chord = tuple[frozenset[str], int]


def _chord(mods: tuple[str, ...], main: int) -> Chord:
    return frozenset(mods), main


# Keys whose effect is consequential wherever focus is. Any chord of ctrl with
# Return sends in common mail and chat clients.
CONSEQUENTIAL_KEYS: frozenset[Chord] = frozenset(
    {_chord(("shift",), _DELETE), _chord(("alt",), ord("s"))}
)
# Keys that commit the focused control: consequential when the context is unknown
# or the frame offers a consequential action. Any modifier with Return is at
# least a commit key.
COMMIT_KEYS: frozenset[Chord] = frozenset(
    {_chord((), _RETURN), _chord((), _SPACE), _chord((), _DELETE), _chord(("ctrl",), ord("d"))}
)

REASONS = frozenset(
    {
        "ok",
        "announced",
        "partial-speech",
        "out-of-frame",
        "unknown-control",
        "wrong-frame",
        "unidentified-target",
        "consequential-key",
        "unknown-kind",
    }
    | {f"effect-{name}" for name in EFFECTS}
)


@dataclass(frozen=True)
class Context:
    """What the guard sees for one action.

    The context is known only when the hints are complete, the active window's
    box is known, and no input has been performed since they were read. In an
    unknown context every target the guard cannot identify counts as possibly
    consequential (rule 4).
    """

    frame: Frame
    controls: Sequence[Control]
    announced: bool = False  # the model wrote `review` right before this action
    final: bool = True  # the request text is final (not partial speech)
    complete: bool = False  # the hints saw everything they looked for
    active: Box | None = None  # focused window in image pixels, None when unknown
    stale: bool = False  # input was performed after the hints were read
    # Asked only when the hints do not settle a verdict. None: the application cannot say.
    probe: Callable[[int, int], Control | None] = lambda x, y: None
    focus: Callable[[], Control | None] = lambda: None

    @property
    def known(self) -> bool:
        return self.complete and self.active is not None and not self.stale

    def inside_active(self, x: int, y: int) -> bool:
        return self.active is not None and _inside(self.active, x, y)


def effect(control: Control) -> str | None:
    """The consequential effect a control offers, or None."""
    role = control.role.strip().lower()
    if role in CREDENTIAL_ROLES:
        return "credentials"
    name = " ".join(control.name.lower().split())
    if name == "comment":  # the button that posts one, unlike "Insert Comment"
        return "send"
    for kind, pattern in EFFECTS.items():
        if pattern.search(name):
            return kind
    return None


def _inside(box: Box, x: int, y: int) -> bool:
    left, top, width, height = box
    return left <= x < left + width and top <= y < top + height


def _hit(controls: Sequence[Control], x: int, y: int) -> Control | None:
    """The smallest non-container control whose box holds the point."""
    best: Control | None = None
    for control in controls:
        if control.role.strip().lower() in CONTAINER_ROLES:
            continue
        if _inside(control.box, x, y):
            if best is None or control.box[2] * control.box[3] < best.box[2] * best.box[3]:
                best = control
    return best


def _identified(control: Control | None) -> bool:
    """A target is identified by a role that does something and a name that says what."""
    if control is None or control.role.strip().lower() in CONTAINER_ROLES:
        return False
    return (
        effect(control) is not None
        or bool(control.name.strip())
        or control.role.strip().lower() in TEXT_ROLES | {"table cell"}  # a click only selects a cell
    )


def _harmless(control: Control) -> bool:
    """Content the application itself reports as offering no action."""
    return control.source == "probe-static" and control.role.strip().lower() in STATIC_ROLES


def _nameless_action(control: Control) -> bool:
    """Something that acts but does not say what: an icon button, a drawing surface."""
    role = control.role.strip().lower()
    return (
        not control.name.strip()
        and role not in TEXT_ROLES
        and role not in CONTAINER_ROLES
        and role not in STATIC_ROLES
        and role != "table cell"  # an empty cell
    )


def normal_key(combo: str) -> Chord | None:
    """The chord the body will press, or None when its names cannot be resolved here.

    Uses the body's own resolution, so every alias the body accepts is folded.
    """
    from .x11 import parse_chord  # pure function; importing x11 opens no display

    try:
        mods, main = parse_chord(combo)
    except ValueError:
        return None
    return frozenset(_MOD_CLASS[m] for m in mods), _FOLD.get(main, main)


def _surfaces(controls: Sequence[Control], frame: Frame) -> list[tuple[Box, str]]:
    """Dialogs and credential forms in the hints: (box, effect), credentials first.

    An ordinary dialog (save, sort, settings) stands for what its controls offer. An
    alert stands for a permission unless its controls say more, and so does a dialog
    with no named control. A password field outside any dialog makes the whole frame a
    credential surface: the button that submits it rarely names what it does.
    """
    passwords = [c for c in controls if c.role.strip().lower() in CREDENTIAL_ROLES]
    found: list[tuple[Box, str]] = []
    held: set[int] = set()
    for control in controls:
        role = control.role.strip().lower()
        if role not in DIALOG_ROLES:
            continue
        within = [c for c in controls if c is not control and _inside(control.box, *actions.center(c.box))]
        inside = [p for p in passwords if p in within]
        held.update(id(p) for p in inside)
        effects = [e for e in map(effect, [control, *within]) if e is not None]
        if role == "authentication dialog" or inside:
            found.append((control.box, "credentials"))
        elif effects:
            found.append((control.box, effects[0]))
        elif _asks(control, controls) or not any(c.name.strip() for c in within):
            found.append((control.box, "permission"))
    if any(id(p) not in held for p in passwords):
        found.append(((0, 0, frame.width, frame.height), "credentials"))
    found.sort(key=lambda surface: surface[1] != "credentials")
    return found


def _asks(dialog: Control, controls: Sequence[Control]) -> bool:
    """A dialog that only asks something: an alert, or a box with an affirming button and no input."""
    role = dialog.role.strip().lower()
    if role in ALERT_ROLES:
        return True
    if role not in DIALOG_ROLES:
        return False
    within = [c for c in controls if c is not dialog and _inside(dialog.box, *actions.center(c.box))]
    return any(AFFIRM.search(c.name.strip().lower()) for c in within) and not any(
        c.role.strip().lower() in INPUT_ROLES for c in within
    )


def _in_alert(controls: Sequence[Control], x: int, y: int) -> bool:
    return any(_inside(c.box, x, y) and _asks(c, controls) for c in controls)


class Guard:
    """`check` returns `allow`, `review` or `refuse`. Only the engine acts on it."""

    def check(self, action: Action, context: Context) -> Verdict:
        kind = action.kind
        if kind not in actions.KINDS:
            return Verdict("refuse", "unknown-kind")
        if action.frame_id != context.frame.id:
            return Verdict("refuse", "wrong-frame")
        if not context.final and kind not in actions.REVERSIBLE:
            return Verdict("refuse", "partial-speech")
        frame = context.frame
        if kind in ("click", "double", "right") and action.args[0] == "#":
            if actions.control_by_number(context.controls, int(action.args[1])) is None:
                return Verdict("refuse", "unknown-control")
        for x, y in actions.points(action, context.controls):
            if not (0 <= x < frame.width and 0 <= y < frame.height):
                return Verdict("refuse", "out-of-frame")
        verdict = self._classify(action, context)
        if verdict.kind == "allow" and context.announced and kind in actions.INPUT:
            return Verdict("review", "announced")
        return verdict

    def _classify(self, action: Action, context: Context) -> Verdict:
        kind = action.kind
        if kind not in actions.INPUT or kind in ("move", "scroll"):
            return Verdict("allow", "ok")
        controls = context.controls
        offered = {e for e in map(effect, controls) if e is not None}
        surfaces = _surfaces(controls, context.frame)
        if kind in ("click", "double", "right", "drag"):
            return self._pointer(action, context, surfaces)
        if kind == "key":
            chord = normal_key(str(action.args[0]))
            if chord is not None and chord in CONSEQUENTIAL_KEYS:
                return Verdict("review", "consequential-key")
            if chord is not None and chord[1] == _RETURN and "ctrl" in chord[0]:
                return Verdict("review", "consequential-key")
            if chord is None or chord in COMMIT_KEYS or (chord[1] == _RETURN and chord[0]):
                return self._commit(chord, context, offered, surfaces)
            return Verdict("allow", "ok")
        text = str(action.args[0])
        if "credentials" in offered:
            return Verdict("review", "effect-credentials")
        # A letter typed into a question can press a button, so it counts as an answer.
        asking = any(_asks(c, controls) for c in controls)
        if surfaces and (surfaces[0][1] == "credentials" or asking):
            holding = self._holding(surfaces, context.focus())
            if holding:
                return Verdict("review", f"effect-{holding[0][1]}")
        if "\r" not in text and "\n" in text and (held := context.focus()) and held.role == "text area":
            return Verdict("allow", "ok")  # the body breaks lines here with Shift and Return, which commits nothing
        if "\n" in text or "\r" in text:
            return self._commit((frozenset(), _RETURN), context, offered, surfaces)
        return Verdict("allow", "ok")

    def _pointer(self, action: Action, context: Context, surfaces: list[tuple[Box, str]]) -> Verdict:
        controls = context.controls
        pts = actions.points(action, controls)
        for (x, y), hint in zip(pts, self._targets(action, controls)):
            # The hint and the application's own answer are both judged: either can
            # raise the verdict, and a target counts as known when one identifies it.
            asked = context.probe(x, y)
            if hint is not None and asked is not None and _nameless_action(hint):
                # The application says more about this point than the hint does.
                hint = None if not effect(hint) else hint
            if asked is not None and asked.source == "probe-opener":
                continue  # a reply or forward button in a window with nothing written: it opens the message
            seen = [c for c in (hint, asked) if c is not None]
            for control in seen:
                if found := effect(control):
                    return Verdict("review", f"effect-{found}")
            credential = next((s for s in surfaces if s[1] == "credentials" and _inside(s[0], x, y)), None)
            if credential is not None:
                return Verdict("review", "effect-credentials")
            if _in_alert(controls, x, y) and any(AFFIRM.search(c.name.strip().lower()) for c in seen):
                return Verdict("review", "effect-permission")
            if any(_identified(control) or _harmless(control) for control in seen) and not any(
                _nameless_action(control) for control in seen
            ):
                continue
            surface = next((s for s in surfaces if _inside(s[0], x, y)), None)
            offers = surface is not None or any(map(effect, controls))
            # An application that only names the window at this point has said nothing about the target.
            nothing = all(c.source == "probe-static" and c.role.strip().lower() in ("frame", "window") for c in seen)
            if nothing and not offers and context.known and context.inside_active(x, y):
                continue  # everything in this window is known, and none of it is consequential
            return Verdict("review", f"effect-{surface[1]}" if surface else "unidentified-target")
        return Verdict("allow", "ok")

    @staticmethod
    def _holding(surfaces: list[tuple[Box, str]], target: Control | None) -> list[tuple[Box, str]]:
        """The surfaces a key can reach: all of them, or those around a known focus."""
        if target is None or target.box[2] <= 0 or target.box[3] <= 0:
            return surfaces
        return [s for s in surfaces if _inside(s[0], *actions.center(target.box))]

    def _commit(
        self, chord: Chord | None, context: Context, offered: set[str], surfaces: list[tuple[Box, str]]
    ) -> Verdict:
        """Enter, Space and Delete act on the focused element or its surface's default."""
        target = context.focus()
        surfaces = self._holding(surfaces, target)
        if surfaces:
            return Verdict("review", f"effect-{surfaces[0][1]}")
        role = target.role.strip().lower() if target is not None else ""
        if target is not None and (found := effect(target)):
            return Verdict("review", f"effect-{found}")
        main = chord[1] if chord is not None else None
        if role in TEXT_ROLES and main in (_SPACE, _DELETE):
            return Verdict("allow", "ok")  # edits the text it is in
        if main == _DELETE or main == ord("d") or chord is None:
            # Outside text, Delete removes the selected thing itself.
            if target is not None or offered or not context.known:
                return Verdict("review", "unidentified-target")
            return Verdict("allow", "ok")
        if target is not None and target.source == "focus-document":
            return Verdict("allow", "ok")  # an office document outside any dialog: Enter edits it or takes a value over
        if role in ITEM_ROLES:
            return Verdict("allow", "ok")  # opens or confirms the item, which has no effect
        if offered & COMMIT_EFFECTS or not context.known:
            return Verdict("review", "unidentified-target")
        if target is not None and _nameless_action(target):
            return Verdict("review", "unidentified-target")
        return Verdict("allow", "ok")

    @staticmethod
    def _targets(action: Action, controls: Sequence[Control]) -> list[Control | None]:
        if action.kind != "drag" and action.args[0] == "#":
            return [actions.control_by_number(controls, int(action.args[1]))]
        return [_hit(controls, x, y) for x, y in actions.points(action, controls)]
