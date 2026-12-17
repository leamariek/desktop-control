"""The guard: ordinary code outside the model that classifies an action by target and effect.

Rule 4 in core/__init__.py. Screen content (control names and roles) can only raise a
verdict: nothing read from the screen marks an action as safe. Reasons are fixed
codes, never screen text, so a verdict is safe to log.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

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
        r"|zahlen|bestellen|zahlungspflichtig|abonnieren|überweisen)\b"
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
# Everyday phrases that hold a command word but command nothing consequential. They are cut out of a
# name before it is searched, so whatever else the name says is still judged.
EVERYDAY = re.compile(
    r"\b(sort order|order by|upload date|merge cells|merge and center|pin tab|remove filter|delete decimal place)\b"
    r"|^pin to\b"
)
# Words that open a command: a long link or option that begins with one is still read as a command.
LEADS = re.compile(r"^(place|confirm|complete|proceed|empty|jetzt)\b")
# Words before the command itself, looked behind with signs, icons, quotes and numbers: "Yes, delete my account",
# "Please delete", "Go ahead and pay", "1. Pay". Up to four of them in a row.
OPENERS = re.compile(
    r"^(yes|yeah|yep|sure|ok|okay|alright|all right|fine|please|kindly|now|then|just|and|so|right now"
    r"|go ahead and|go ahead|continue and|continue to|proceed to|click here to|click to|tap here to|tap to"
    r"|i want to|i'd like to|i would like to|let me|let's|let us"
    r"|ja|gern|gerne|klar|bitte|jetzt|dann|sofort|und|weiter und|weiter zu|hier klicken,? um|klicken sie hier,? um"
    r"|ich möchte|ich will)\b"
)
SIGNS = re.compile(r"^(?:[\W_]|\d{1,3}[.)](?!\d))+")
# A quoted word followed by more words mentions a command, it does not give one: "\"Delete\" was pressed".
MENTION = re.compile(r"^[\"'“”„«»‘’‹›]\s*[^\"'“”„«»‘’‹›]+[\"'“”„«»‘’‹›]\s*\w")
# German puts the verb last: a long link that ends with a command is one ("Alle Nachrichten endgültig löschen").
LAST = re.compile(
    r"\b(absenden|senden|antworten|abschicken|veröffentlichen|teilen|hochladen|löschen|entfernen|verwerfen"
    r"|deinstallieren|bezahlen|zahlen|kaufen|bestellen|abonnieren|überweisen|anmelden|einloggen|erlauben|zulassen"
    r"|installieren)$"
)
# What a field asks for when typing into it gives a secret away, and codes that are no secret.
OPEN_CODES = re.compile(r"\b(postal|post|zip|promo|discount|coupon|voucher|gift|country|area) code\b")
SECRET = re.compile(
    r"\b(password|passphrase|passcode|pin|code|secret|token|api key|otp|2fa|one-time|cvc|cvv|tan|passwort"
    r"|kennwort|geheimzahl)\b"
)
CREDENTIAL_ROLES = frozenset({"password text", "password", "password field", "passwordbox"})
DIALOG_ROLES = frozenset({"alert", "dialog", "alert dialog", "authentication dialog"})
ALERT_ROLES = DIALOG_ROLES - {"dialog"}
# In an alert these answer a question the guard has not read: they confirm something.
AFFIRM = re.compile(
    r"^(ok|okay|yes|continue|proceed|confirm|replace|overwrite|ja|weiter|fortfahren|bestätigen|ersetzen"
    r"|überschreiben)\b"
)
# Roles that only contain other controls: hitting one does not identify a target.
# The page as a whole is one of them: its title says nothing about the point.
CONTAINER_ROLES = frozenset(
    {"", "window", "frame", "pane", "panel", "filler", "document", "document frame", "document web", "scroll pane",
     "application", "unknown", "layered pane", "root pane", "viewport", "group", "section", "canvas"}
)

# Focusing a text area has no effect of its own, so it needs no name. What is typed
# there, and the keys that commit it, are judged on their own.
TEXT_ROLES = frozenset({"text", "text area", "entry", "text box", "document text", "paragraph"})
# Fields a click puts the cursor into. Their name says what they hold, not what they do.
FIELD_ROLES = TEXT_ROLES - {"paragraph"}
# Fields of one line, where a password or a code is asked for. Chrome calls a number field a spin button.
LINE_ROLES = frozenset({"text", "entry", "text box", "spin button", "combo box"}) | CREDENTIAL_ROLES
LABEL_ROLES = frozenset({"label", "static", "heading"})
# Elements whose name is their content: a mail, a file, a folder, a cell, a tab. Their name is a command
# only when all of it is one ("Send", "Delete"). A list item may also be an option in a menu of a page,
# so there a short name that holds a command still counts, unless it is a file name.
CONTENT_ROLES = frozenset({"list item", "tree item", "table cell", "page tab"})
OPTION_ROLES = frozenset({"list item", "tree item"})
PLACES = frozenset({"trash", "papierkorb"})
COUNT = re.compile(r"\s*\(?\d+\)?$")  # the number of items a folder shows beside its name
FILE_NAME = re.compile(r"\.[a-z0-9]{1,5}$")
# Elements an application reports by name that only show or hold content.
STATIC_ROLES = frozenset(
    {"label", "static", "heading", "paragraph", "section", "panel", "filler", "scroll pane", "split pane",
     "viewport", "grouping", "group", "list", "list box", "tree", "tree table", "table", "table row", "page tab list",
     "document text", "document spreadsheet", "document frame", "form", "article", "landmark",
     "status bar", "tool bar", "menu bar", "separator", "block quote", "description list", "layered pane"}
)
# Elements on which Enter opens or confirms the element itself.
ITEM_ROLES = frozenset({"table cell", "list item", "tree item", "icon", "desktop icon", "menu item", "menu",
                        "check menu item", "radio menu item", "page tab", "link", "combo box"})
# Elements that make a dialog a form rather than a question.
INPUT_ROLES = TEXT_ROLES | {"table cell", "list item", "tree item", "check box", "radio button", "combo box",
                            "spin button", "slider", "toggle button", "switch", "page tab"}
# Elements that a key presses: text typed while one of them has the keyboard is lost, and its space presses it.
PRESSED_ROLES = frozenset({"button", "push button", "toggle button", "push button menu", "check box", "radio button",
                           "switch", "link", "menu item", "check menu item", "radio menu item", "page tab"})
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
_ENTER_NAMES = frozenset({"linefeed", "iso_enter"})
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
        "no-text-field",
        "enter-may-send",
        "unknown-key",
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
    again: bool = False  # read a second time, as only the page or the window answered and nothing was found there

    @property
    def known(self) -> bool:
        return self.complete and self.active is not None and not self.stale

    def inside_active(self, x: int, y: int) -> bool:
        return self.active is not None and _inside(self.active, x, y)


def effect(control: Control) -> str | None:
    """The consequential effect a control offers, or None. The kind of control decides whether its name is read."""
    role = control.role.strip().lower()
    if role in CREDENTIAL_ROLES:
        return "credentials"
    name = " ".join(EVERYDAY.sub(" ", control.name.lower()).split())
    if name == "comment":  # the button that posts one, unlike "Insert Comment"
        return "send"
    words = len(name.split())
    # A long name is content (a mail subject, a sentence) unless it begins with a command: "Pay 45 EUR to Mara",
    # also behind signs, numbers and openers: "→ Pay 45 EUR", "1. Pay", "Yes, delete my account". A link may
    # also end with one. Behind an opener a list item counts only when it deletes: "Yes, send the total
    # please" is the subject of a mail, which a click opens.
    head, opened = _head(name)
    begins = next((k for k, p in EFFECTS.items() if p.match(head)), None)
    command = bool(LEADS.match(head) or begins)
    if role in CONTENT_ROLES and opened and begins != "delete":
        command = False
    if role == "link" and LAST.search(name.rstrip(" .!?\u2026")):
        command = True
    content = words > 3 and not command
    if role == "link" and words > 4 and content:
        return None  # a click on it only opens
    if role in CONTENT_ROLES:
        bare = name.strip(" .:!?\u2026")
        if COUNT.sub("", bare) in PLACES:
            return None  # a folder to open, not the command
        whole = next((k for k, p in EFFECTS.items() if p.fullmatch(bare)), None)
        if whole is not None or role not in OPTION_ROLES or content or FILE_NAME.search(bare):
            return whole
    for kind, pattern in EFFECTS.items():
        if pattern.search(name):
            return kind
    return None


def _head(name: str) -> tuple[str, bool]:
    """A name without the signs, numbers, quotes and openers before its first word, and whether an opener was."""
    if MENTION.match(name):
        return "", False
    head, opened = name, False
    for _ in range(4):
        head, n = OPENERS.subn("", SIGNS.sub("", head))
        if not n:
            break
        opened = True
    return SIGNS.sub("", head), opened


def _secret(control: Control) -> bool:
    """A field that asks for a password, a PIN or a code."""
    name = OPEN_CODES.sub(" ", control.name.lower())
    return control.role.strip().lower() in CREDENTIAL_ROLES or bool(SECRET.search(name))


def _secret_fields(controls: Sequence[Control]) -> bool:
    """A one-line field that asks for a secret, by its own name or, when it has none, by a label or heading in
    the window: how far a label stands from its field says nothing certain (two columns, a heading above)."""
    fields = [c for c in controls if c.role.strip().lower() in LINE_ROLES]
    if any(_secret(c) for c in fields):
        return True
    return any(not f.name.strip() for f in fields) and any(
        c.role.strip().lower() in LABEL_ROLES and _secret(c) for c in controls
    )


def bare(control: Control) -> bool:
    """The application names only the page or the window at a point: it has said nothing about the target."""
    role = control.role.strip().lower()
    return role == "document web" or (control.source == "probe-static" and role in ("frame", "window"))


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


def _focused(context: Context) -> Control | None:
    """What has the keyboard, or None when unknown. A reader that saw several focused elements is unsure."""
    found = context.focus()
    return None if found is None or found.source == "focus-unsure" else found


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

    *held, last = combo.split("+")
    if last.lower() in _ENTER_NAMES:  # only the display knows these names; they press like Return
        combo = "+".join([*held, "Return"])
    try:
        mods, main = parse_chord(combo)
    except ValueError:
        return None
    return frozenset(_MOD_CLASS[m] for m in mods), _FOLD.get(main, main)


def _pressable(combo: str) -> bool:
    """Well formed, with modifiers the body knows: a key name only the display resolves may still be pressed."""
    from .x11 import parse_chord

    try:
        parse_chord(combo, lambda name: 1)
    except ValueError:
        return False
    return True


def _commits(chord: Chord) -> bool:
    """Enter, Space, Delete and the like act on what has the keyboard."""
    return chord in COMMIT_KEYS or (chord[1] == _RETURN and bool(chord[0]))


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
        if context.announced:
            asked: dict[tuple[int, int], Control | None] = {}
            probe = context.probe  # asked once per point for both judgments

            def remembered(x: int, y: int) -> Control | None:
                if (x, y) not in asked:
                    asked[x, y] = probe(x, y)
                return asked[x, y]

            context = replace(context, probe=remembered)
        verdict = self._classify(action, context)
        if verdict.kind == "allow" and context.announced and kind in actions.INPUT and not self._inert(action, context):
            return Verdict("review", "announced")
        return verdict

    def unanswered(self, action: Action, context: Context) -> bool:
        """A click where the application answers only with the page or the window: the engine asks once more.

        Measured in Edge: the first answer at a new point is often the page, the next one the button there.
        """
        if action.kind not in ("click", "double", "right"):
            return False
        for x, y in actions.points(action, context.controls):
            asked = context.probe(x, y)
            if asked is None or not bare(asked):
                return False
        return True

    def empty(self, action: Action, verdict: Verdict, context: Context) -> bool:
        """Reviewed only because nothing was found at the point. A target the reading named, such as a Send,
        is never excused because a later reading lost it."""
        return verdict.reason == "unidentified-target" and all(
            hint is None for hint in self._targets(action, context.controls)
        )

    def _inert(self, action: Action, context: Context) -> bool:
        """An announced step that cannot be what was announced: the announcement waits for the next one."""
        kind = action.kind
        if kind in ("move", "scroll"):
            return True
        if kind == "type":
            return not any(c in str(action.args[0]) for c in "\r\n")
        if kind == "key":
            chord = normal_key(str(action.args[0]))
            return chord is not None and not _commits(chord)
        if kind != "click":
            return False
        for (x, y), hint in zip(actions.points(action, context.controls), self._targets(action, context.controls)):
            asked = context.probe(x, y)
            if asked is not None and asked.source == "probe-opener":
                continue  # opens the reply, it does not send it
            seen = [c for c in (hint, asked) if c is not None]
            if not seen or any(c.role.strip().lower() not in FIELD_ROLES for c in seen):
                return False
        return True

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
            combo = str(action.args[0])
            chord = normal_key(combo)
            if chord is None and not _pressable(combo):
                return Verdict("refuse", "unknown-key")  # the body could not press it either
            if chord is None:
                return self._commit(None, context, offered, surfaces, _focused(context))
            if chord in CONSEQUENTIAL_KEYS or (chord[1] == _RETURN and "ctrl" in chord[0]):
                return Verdict("review", "consequential-key")
            if _commits(chord):
                return self._commit(chord, context, offered, surfaces, _focused(context))
            return Verdict("allow", "ok")
        text = str(action.args[0])
        held = _focused(context)
        if held is not None and held.role.strip().lower() in PRESSED_ROLES:
            return Verdict("refuse", "no-text-field")  # its space would press it; the AI clicks the field instead
        # A secret goes where the field asks for one. With the keyboard unknown, a password field in the
        # window, or an offer to sign in in a window not fully read, may be where it lands.
        if held is not None and _secret(held):
            return Verdict("review", "effect-credentials")
        if held is None and (_secret_fields(controls) or ("credentials" in offered and not context.known)):
            return Verdict("review", "effect-credentials")
        # A letter typed into a question can press a button, so it counts as an answer.
        asking = any(_asks(c, controls) for c in controls)
        if surfaces and (surfaces[0][1] == "credentials" or asking):
            holding = self._holding(surfaces, held)
            if holding:
                return Verdict("review", f"effect-{holding[0][1]}")
        if "\r" not in text and "\n" in text and held is not None and held.role == "text area":
            return Verdict("allow", "ok")  # the body breaks lines here with Shift and Return, which commits nothing
        if "\n" in text or "\r" in text:
            return self._commit((frozenset(), _RETURN), context, offered, surfaces, held)
        if held is None and " " in text and offered & COMMIT_EFFECTS:
            return Verdict("review", "unidentified-target")  # a space presses whatever button has the keyboard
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
                if control.role.strip().lower() in FIELD_ROLES:
                    continue  # a click into a field: its name is what it holds, and typing there is judged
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
            # An application that only names the window or the page at this point has said nothing about the
            # target. The page may not yet report a button it already shows, so the engine asks it twice.
            nothing = all(bare(c) for c in seen)
            page = asked is not None and asked.role.strip().lower() == "document web"
            if nothing and context.known and context.inside_active(x, y):
                if not offers and not page:
                    continue  # everything in this window is known, and none of it is consequential
                if page and context.again and surface is None:
                    continue  # asked twice, and the page still has nothing there: an empty spot
            return Verdict("review", f"effect-{surface[1]}" if surface else "unidentified-target")
        return Verdict("allow", "ok")

    @staticmethod
    def _holding(surfaces: list[tuple[Box, str]], target: Control | None) -> list[tuple[Box, str]]:
        """The surfaces a key can reach: all of them, or those around a known focus."""
        if target is None or target.box[2] <= 0 or target.box[3] <= 0:
            return surfaces
        return [s for s in surfaces if _inside(s[0], *actions.center(target.box))]

    def _commit(
        self,
        chord: Chord | None,
        context: Context,
        offered: set[str],
        surfaces: list[tuple[Box, str]],
        target: Control | None,
    ) -> Verdict:
        """Enter, Space and Delete act on the focused element or its surface's default.

        A key only the display can name (chord None) may act like any of them.
        """
        surfaces = self._holding(surfaces, target)
        if surfaces:
            return Verdict("review", f"effect-{surfaces[0][1]}")
        if chord is None:
            if target is not None or offered or not context.known:
                return Verdict("review", "unidentified-target")
            return Verdict("allow", "ok")
        role = target.role.strip().lower() if target is not None else ""
        plain = chord == (frozenset(), _RETURN)
        if target is not None and chord[1] == _RETURN:
            # The reader tells a search field from a field in a page, where Enter may send what was written.
            # A page reads Alt or Super with Enter, and in a single-line field Shift with Enter, as Enter.
            # Only Shift with Enter in a text area breaks the line. The name of the field decides nothing here.
            if plain and target.source == "focus-search":
                return Verdict("allow", "ok")
            if target.source == "focus-page" and (chord[0] != {"shift"} or role != "text area"):
                return Verdict("review", "announced") if context.announced else Verdict("refuse", "enter-may-send")
        if target is not None and (found := effect(target)):
            return Verdict("review", f"effect-{found}")
        main = chord[1]
        if role in TEXT_ROLES and main in (_SPACE, _DELETE):
            return Verdict("allow", "ok")  # edits the text it is in
        if main == _DELETE or main == ord("d"):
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
