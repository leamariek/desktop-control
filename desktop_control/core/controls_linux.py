"""Accessibility controls as numbered hints, read over AT-SPI. Seams: core/__init__.py.

Hints cover the active window and its open popups, web content included. Reading is
bounded by nodes, children per node, depth and time, so a large window yields the
hints found within the budget instead of an error. A provider that answers slowly
or not at all costs at most one call timeout past the budget.

Pixels stay the primary channel: any failure here yields fewer hints, never an
exception for the engine. Names are read; text contents never are.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Protocol

from .model import Box, Control, Frame

# AT-SPI state bits (AtspiStateType).
ACTIVE, EDITABLE, ENABLED, FOCUSABLE, FOCUSED = 1, 7, 8, 11, 12
MULTI_LINE, SENSITIVE, SHOWING, VISIBLE = 17, 24, 25, 30

# Roles that are controls whenever they are showing.
CONTROL_ROLES = frozenset({
    "push button", "button", "toggle button", "check box", "radio button", "switch",
    "menu item", "check menu item", "radio menu item", "menu", "page tab", "link",
    "entry", "password text", "combo box", "list item", "tree item", "slider",
    "spin button", "push button menu", "toggle", "icon", "desktop icon",
})
# Not controls to press, but the guard judges everything inside them by what they are.
SURFACE_ROLES = frozenset({"dialog", "alert", "alert dialog", "authentication dialog"})
# Roles that are controls only when focusable or editable (web generics, cells, text).
MAYBE_ROLES = frozenset({
    "text", "table cell", "image", "section", "label", "paragraph", "heading",
    "list box", "tree table", "panel", "canvas",
})
# AtspiRole numbers for the Collection fast path, by role name.
ROLE_NUMBERS = {
    "alert": 2, "dialog": 16, "check box": 7, "check menu item": 8, "combo box": 11, "icon": 26, "image": 27,
    "label": 29, "list item": 32, "menu": 33, "menu item": 35, "page tab": 37,
    "password text": 40, "push button": 43, "radio button": 44, "radio menu item": 45,
    "slider": 51, "spin button": 52, "table cell": 56, "text": 61, "toggle button": 62,
    "paragraph": 73, "entry": 79, "heading": 83, "section": 85, "link": 88, "tree item": 91, "document web": 95,
}
TOP_ROLES = frozenset({"frame", "window", "dialog", "alert", "file chooser"})
POPUP_ROLES = frozenset({"window", "popup menu", "menu", "tool tip", "dialog", "alert"})
MAX_NAME = 80
SIDE_BY_SIDE = 8  # connections a reader reads over at once
AGAIN = 30.0  # seconds until an application whose Collection did not answer is asked again
# These open a message where nothing is written yet, and send one where something is.
OPENERS = frozenset({"reply", "reply all", "forward", "antworten", "allen antworten", "weiterleiten"})


@dataclass(frozen=True)
class Limits:
    """How much of a tree one reading may visit."""

    nodes: int = 1500
    children: int = 400  # of a node with more children, only this many are read (huge tables, logs)
    depth: int = 64
    controls: int = 300
    seconds: float = 1.5
    call_timeout: float = 0.4
    collection: int = 600  # matches asked from the Collection fast path


@dataclass(frozen=True)
class Node:
    """What one accessible says about itself. `box` is in screen pixels."""

    ref: Any
    role: str
    name: str
    states: int
    box: Box | None
    child_count: int


class Tree(Protocol):
    def node(self, ref: Any, want_box: bool) -> Node | None: ...
    def children(self, ref: Any, limit: int | None = None) -> Sequence[Any]: ...


def has(states: int, bit: int) -> bool:
    return bool(states >> bit & 1)


def is_control(node: Node) -> bool:
    role, states = node.role, node.states
    if not has(states, SHOWING):
        return False
    if role in CONTROL_ROLES or role in SURFACE_ROLES:
        return True
    if role in MAYBE_ROLES:
        return has(states, FOCUSABLE) or has(states, EDITABLE)
    return False


def wants_box(role: str) -> bool:
    return role in CONTROL_ROLES or role in MAYBE_ROLES or role in SURFACE_ROLES


def _outside(box: Box | None, screen: tuple[int, int]) -> bool:
    if box is None:
        return False
    x, y, w, h = box
    if w <= 0 or h <= 0:
        return False  # unknown extents: do not prune on them
    return x + w <= 0 or y + h <= 0 or x >= screen[0] or y >= screen[1]


def _folded(node: Node) -> bool:
    """A menu bar of no height or no width. LibreOffice keeps such a second one, whose entries
    report the boxes of an older layout: File twice, and Help where Window lies."""
    if node.role != "menu bar" or node.box is None:
        return False
    w, h = node.box[2:]
    return min(w, h) <= 0 < max(w, h)


PORTION = 32  # elements read side by side between two looks at the clock
LATE = object()  # a reading that did not start because the time was up, or that failed


class Pool:
    """Trees that read side by side, each over its own connection and each used by one thread only.

    `make` opens one tree; a thread opens its own on its first task, so nothing is
    opened before the first reading. A task that starts after `late()` says so, and
    one silent application costs one call timeout, not one per element.
    """

    def __init__(self, make: Callable[[], Any], size: int = 8):
        from concurrent.futures import ThreadPoolExecutor

        self._make = make
        self._local = threading.local()
        self._opened: list[Any] = []
        self._executor = ThreadPoolExecutor(size, thread_name_prefix="atspi")

    def _run(self, call: Callable[[Any, Any], Any], item: Any, late: Callable[[], bool]) -> Any:
        if late():
            return LATE
        try:
            tree = getattr(self._local, "tree", None)
            if tree is None:
                tree = self._local.tree = self._make()
                self._opened.append(tree)
            return call(tree, item)
        except Exception:
            return LATE

    def each(self, call: Callable[[Any, Any], Any], items: Sequence[Any], late: Callable[[], bool]) -> list[Any]:
        """`call(tree, item)` for every item, side by side; the answers in the order of `items`."""
        return list(self._executor.map(lambda item: self._run(call, item, late), items))

    def close(self) -> None:
        self._executor.shutdown(wait=True, cancel_futures=True)
        for tree in self._opened:
            getattr(tree, "close", lambda: None)()
        self._opened.clear()


def _each(tree: Tree, pool: Pool | None, call: Callable[[Any, Any], Any], items: Sequence[Any],
          late: Callable[[], bool]) -> list[Any]:
    if pool is None:
        return [call(tree, item) for item in items]
    return pool.each(call, items, late)


def _below(node: Node, depth: int, limits: Limits, screen: tuple[int, int]) -> tuple[bool, int | None, bool]:
    """Whether the walk reads the children of `node`, how many at most, and whether it cuts some."""
    if is_control(node) and node.role not in SURFACE_ROLES | {"menu", "combo box", "list item", "tree item", "page tab"}:
        return False, None, False  # a button's inner label is not another control
    if _outside(node.box, screen) or _folded(node):
        return False, None, False
    if depth + 1 > limits.depth:
        return False, None, True
    if node.child_count > limits.children:
        return True, limits.children, True  # huge tables and lists: the first children only, and say so
    return node.child_count > 0, None, False


def walk(
    tree: Tree,
    roots: Iterable[Any],
    limits: Limits,
    screen: tuple[int, int],
    clock: Callable[[], float] = time.monotonic,
    pool: Pool | None = None,
) -> tuple[list[Node], bool]:
    """Breadth-first read of showing nodes under `roots`. Returns controls and completeness.

    Nodes that are not showing are not entered; neither are containers whose
    extents lie wholly off screen. Of a node with more than `limits.children`
    children only the first ones are read. Stops at the node, depth, control or
    time limit; any of these cuts reports the reading as incomplete.

    With a `pool`, portions of the queue are read side by side and the clock is
    looked at between them; the result is the one a reading one by one gives.
    """
    deadline = clock() + limits.seconds
    late = lambda: clock() >= deadline  # noqa: E731
    step = PORTION if pool is not None else 1
    queue: deque[tuple[Any, int]] = deque((r, 0) for r in roots)
    seen: set[Any] = set()
    found: list[Node] = []
    visited = 0
    complete = True
    while queue:
        if visited >= limits.nodes or len(found) >= limits.controls or late():
            return found, False
        portion: list[tuple[Any, int]] = []
        while queue and len(portion) < min(step, limits.nodes - visited):
            ref, depth = queue.popleft()
            if ref not in seen:
                seen.add(ref)
                portion.append((ref, depth))
        visited += len(portion)
        nodes = _each(tree, pool, lambda t, item: t.node(item[0], want_box=True), portion, late)
        plans = [
            _below(node, depth, limits, screen) if node is not None and node is not LATE and has(node.states, SHOWING)
            else (False, None, False)
            for (_, depth), node in zip(portion, nodes)
        ]
        wanted = [(i, portion[i][0], limit) for i, (read, limit, _) in enumerate(plans) if read]
        lists = _each(tree, pool, lambda t, job: t.children(job[1]) if job[2] is None
                      else t.children(job[1], job[2])[: job[2]], wanted, late)
        children = {i: found_ for (i, _, _), found_ in zip(wanted, lists)}
        for i, ((_, depth), node) in enumerate(zip(portion, nodes)):
            if node is LATE or (i and len(found) >= limits.controls):
                return found, False
            if node is None or not has(node.states, SHOWING):
                continue
            if is_control(node):
                found.append(node)
            complete = complete and not plans[i][2]
            below = children.get(i, ())
            if below is LATE:
                return found, False
            for child in below:
                queue.append((child, depth + 1))
    return found, complete


def number(nodes: Iterable[Node], frame: Frame, limit: int, source: str = "atspi") -> list[Control]:
    """Controls in image pixels of `frame`, clipped, deduplicated, numbered in reading order."""
    boxes: list[tuple[int, int, int, int, str, str]] = []
    seen: set[tuple[str, Box]] = set()
    for n in nodes:
        if n.box is None:
            continue
        x, y, w, h = n.box
        if w <= 0 or h <= 0:
            continue
        left = max(0, round(x / frame.scale))
        top = max(0, round(y / frame.scale))
        right = min(frame.width, round((x + w) / frame.scale))
        bottom = min(frame.height, round((y + h) / frame.scale))
        if right - left < 2 or bottom - top < 2:
            continue
        box = (left, top, right - left, bottom - top)
        if (n.role, box) in seen:
            continue
        seen.add((n.role, box))
        name = " ".join(n.name.split())[:MAX_NAME]
        boxes.append((*box, n.role, name))
    # Reading order: rows of about 12 image pixels, then left to right.
    boxes.sort(key=lambda b: ((b[1] + b[3] // 2) // 12, b[0], b[1]))
    return [
        Control(i, role, name, (left, top, w, h), source)
        for i, (left, top, w, h, role, name) in enumerate(boxes[:limit], start=1)
    ]


def role_bits(names: Iterable[str]) -> list[int]:
    """AT-SPI Collection role set: bit r of word r // 32, as signed 32-bit words."""
    words = [0, 0, 0, 0]
    for name in names:
        r = ROLE_NUMBERS.get(name)
        if r is not None:
            words[r // 32] |= 1 << (r % 32)
    return [w - (1 << 32) if w >= 1 << 31 else w for w in words]


Active = tuple[int | None, Box | None]  # focused window's process id and screen box


def _overlap(a: Box | None, b: Box | None) -> int:
    if a is None or b is None:
        return 0
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return max(0, w) * max(0, h)


def _matches(pid: int, box: Box | None, active: Active) -> bool:
    """A frame of process `pid` at `box` is the window system's focused window.

    The process must be known and equal: a box alone can coincide with a window
    of another display. A box, when known, must overlap.
    """
    focus_pid, focus_box = active
    if focus_pid is None or pid != focus_pid:
        return False
    return focus_box is None or _overlap(box, focus_box) > 0


def _with_popups(tops: list[tuple[Any, Node]], main: Any) -> list[Any]:
    """The main frame first, then the application's showing popups."""
    return [main] + [r for r, n in tops if r != main and n.role in POPUP_ROLES and n.role not in TOP_ROLES - {"window"}]


# ---------------------------------------------------------------- AT-SPI over D-Bus

A = "org.a11y.atspi."
PROPS = "org.freedesktop.DBus.Properties"
REGISTRY = ("org.a11y.atspi.Registry", "/org/a11y/atspi/accessible/root")
NULL_PATH = "/org/a11y/atspi/null"


class AtspiTree:
    """`Tree` over the accessibility bus. Every call carries a timeout."""

    def __init__(self, bus, timeout: float):
        import dbus

        self.dbus = dbus
        self.bus = bus
        self.timeout = timeout

    def close(self) -> None:
        self.bus.close()

    def _obj(self, ref):
        return self.bus.get_object(ref[0], ref[1], introspect=False)

    def _call(self, ref, iface: str, method: str, *args):
        return self._obj(ref).get_dbus_method(method, A + iface)(*args, timeout=self.timeout)

    def node(self, ref, want_box: bool = True) -> Node | None:
        dbus = self.dbus
        try:
            obj = self._obj(ref)
            props = obj.GetAll(A + "Accessible", dbus_interface=PROPS, timeout=self.timeout)
            name = str(props.get("Name", ""))
            child_count = int(props.get("ChildCount", 0))
            role = str(obj.GetRoleName(dbus_interface=A + "Accessible", timeout=self.timeout))
            raw = obj.GetState(dbus_interface=A + "Accessible", timeout=self.timeout)
            states = int(raw[0]) | (int(raw[1]) << 32 if len(raw) > 1 else 0)
            box = None
            if want_box and has(states, SHOWING) and (wants_box(role) or child_count):
                try:
                    x, y, w, h = obj.GetExtents(dbus.UInt32(0), dbus_interface=A + "Component", timeout=self.timeout)
                    box = (int(x), int(y), int(w), int(h))
                except dbus.DBusException:
                    box = None
            return Node(ref, role, name, states, box, child_count)
        except dbus.DBusException:
            return None
        except (TypeError, ValueError):
            return None

    def children(self, ref, limit: int | None = None) -> Sequence[Any]:
        """Child references. With `limit`, the first ones by index, without listing all of them."""
        try:
            if limit is None:
                found = self._call(ref, "Accessible", "GetChildren")
            else:
                found = [self._call(ref, "Accessible", "GetChildAtIndex", self.dbus.Int32(i)) for i in range(limit)]
            return [(str(b), str(p)) for b, p in found if str(p) != NULL_PATH]
        except self.dbus.DBusException:
            return []

    def at(self, ref, x: int, y: int) -> Any | None:
        """The child the application itself reports at a screen point, or None."""
        try:
            b, p = self._call(ref, "Component", "GetAccessibleAtPoint",
                              self.dbus.Int32(x), self.dbus.Int32(y), self.dbus.UInt32(0))
        except (self.dbus.DBusException, TypeError, ValueError):
            return None
        found = (str(b), str(p))
        return None if not found[0] or found[1] == NULL_PATH or found == ref else found

    def heavy(self, ref) -> bool:
        """LibreOffice answers a Collection query by visiting every cell of a sheet, which
        freezes the application itself. It is always walked."""
        try:
            app = self._call(ref, "Accessible", "GetApplication")
            name = str(self._obj((str(app[0]), str(app[1]))).Get(
                A + "Accessible", "Name", dbus_interface=PROPS, timeout=self.timeout))
        except (self.dbus.DBusException, TypeError, ValueError):
            return False
        return name.lower().startswith(("soffice", "libreoffice"))

    def clickable(self, ref) -> bool:
        """Whether the element itself offers an action. Unknown counts as yes."""
        try:
            faces = {str(i).rsplit(".", 1)[-1] for i in self._call(ref, "Accessible", "GetInterfaces")}
            if "Action" not in faces:
                return False
            return int(self._obj(ref).Get(A + "Action", "NActions", dbus_interface=PROPS, timeout=self.timeout)) > 0
        except (self.dbus.DBusException, TypeError, ValueError):
            return True

    def matches(
        self, ref, roles: Sequence[str], count: int, state: int = SHOWING, timeout: float = 0.3
    ) -> list[Any] | None:
        """Collection.GetMatches: nodes with this state and any of these roles (all when
        empty), in one round trip. None if unsupported or slow."""
        dbus = self.dbus
        states = [1 << state, 0]
        rule = dbus.Struct(
            (
                dbus.Array(states, signature="i"), dbus.Int32(1),  # all of these states
                dbus.Dictionary({}, signature="ss"), dbus.Int32(1),
                dbus.Array(role_bits(roles), signature="i"), dbus.Int32(2 if roles else 1),  # any of these roles
                dbus.Array([], signature="s"), dbus.Int32(1),
                dbus.Boolean(False),
            ),
            signature="aiia{ss}iaiiasib",
        )
        try:
            found = self._obj(ref).GetMatches(
                rule, dbus.UInt32(1), dbus.Int32(count), dbus.Boolean(True),
                dbus_interface=A + "Collection", timeout=timeout,
            )
        except dbus.DBusException:
            return None
        return [(str(b), str(p)) for b, p in found if str(p) != NULL_PATH]

    def parent(self, ref) -> Any | None:
        found = self._obj(ref).Get(A + "Accessible", "Parent", dbus_interface=PROPS, timeout=self.timeout)
        found = (str(found[0]), str(found[1]))
        return None if found[1] == NULL_PATH or found == REGISTRY else found

    def attributes(self, ref) -> dict[str, str]:
        """The toolkit's object attributes, such as Chrome's `tag`, `xml-roles` and `text-input-type`."""
        try:
            return {str(k): str(v) for k, v in self._call(ref, "Accessible", "GetAttributes").items()}
        except self.dbus.DBusException:
            return {}

    def pid(self, bus_name: str) -> int | None:
        try:
            return int(
                self.bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus").GetConnectionUnixProcessID(
                    bus_name, dbus_interface="org.freedesktop.DBus", timeout=self.timeout
                )
            )
        except self.dbus.DBusException:
            return None


def bus_address() -> str:
    """The accessibility bus's address, asked of the session bus."""
    import dbus

    session = dbus.SessionBus(private=True)
    try:
        return str(session.get_object("org.a11y.Bus", "/org/a11y/bus").GetAddress(dbus_interface="org.a11y.Bus", timeout=2))
    finally:
        session.close()


def connect(address: str | None = None):
    """The accessibility bus: from `address`, else asked of the session bus."""
    import dbus

    return dbus.bus.BusConnection(address or bus_address())


class Reader:
    """Reads numbered hints for a frame. One instance keeps one bus connection, and from its
    first reading on a pool of `SIDE_BY_SIDE` more; `close` or dropping it closes them."""

    def __init__(
        self,
        address: str | None = None,
        limits: Limits = Limits(),
        exclude_pids: Iterable[int] = (),
        clock: Callable[[], float] = time.monotonic,
    ):
        self.address = address
        self.limits = limits
        self.exclude = {os.getpid(), *exclude_pids}
        self.clock = clock
        self._tree: AtspiTree | None = None
        self._pool: Pool | None = None
        self.complete = True  # whether the last reading saw everything it looked for
        self._focused: Any = None  # the element `focus` found last
        self.path = ""  # "collection", "walk" or "" (nothing read); for tests and diagnostics
        self._slow: dict[str, float] = {}  # application -> until when its Collection is not asked

    def _is_slow(self, application: str) -> bool:
        return self._slow.get(application, 0.0) > self.clock()

    def _connect(self) -> AtspiTree:
        if self._tree is None:
            self.address = self.address or bus_address()
            self._tree = AtspiTree(connect(self.address), self.limits.call_timeout)
        return self._tree

    def _side_by_side(self) -> Pool:
        if self._pool is None:
            address, timeout = self.address, self.limits.call_timeout  # the pool must not hold the reader
            self._pool = Pool(lambda: AtspiTree(connect(address), timeout), SIDE_BY_SIDE)
        return self._pool

    def close(self) -> None:
        pool, tree, self._pool, self._tree = self._pool, self._tree, None, None
        if pool is not None:
            pool.close()
        if tree is not None:
            tree.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def roots(
        self, tree, deadline: float, screen: tuple[int, int] = (1 << 30, 1 << 30), active: Active | None = None
    ) -> list[Any]:
        """The active top-level and the showing popups of the same application.

        A toolkit marks its focused frame ACTIVE. When the window system names the
        focused window (`active`: its process and screen box), a marked frame counts
        only if its process is that one and its box overlaps that box: an ACTIVE flag
        on another bus, another display or a stale application never chooses the
        reading. Where no matching frame is marked (Chrome under some window managers),
        the frame of that process that best covers the box is taken. Where the window
        system names no focused window, or nothing matches, the reading is empty and
        the context counts as unknown.
        """
        by_app: list[tuple[int, list[tuple[Any, Node]]]] = []
        for app in tree.children(REGISTRY):
            if self.clock() >= deadline:
                break
            pid = tree.pid(app[0])
            if pid is None or pid in self.exclude or (active is not None and pid != active[0]):
                continue  # never chosen, and not asked: an application that hangs costs only its own reading
            tops: list[tuple[Any, Node]] = []
            for ref in tree.children(app):
                if ref[0] != app[0]:
                    continue
                node = tree.node(ref, want_box=True)
                if node is None or not has(node.states, SHOWING) or _outside(node.box, screen):
                    continue
                tops.append((ref, node))
            by_app.append((pid, tops))
            marked = next((r for r, n in tops if n.role in TOP_ROLES and has(n.states, ACTIVE)
                           and (active is None or _matches(pid, n.box, active))), None)
            if marked is not None:
                return _with_popups(tops, marked)
        if active is None:
            return []
        for app_pid, tops in by_app:
            frames = [(r, n) for r, n in tops if n.role in TOP_ROLES and _matches(app_pid, n.box, active)]
            if not frames:
                continue
            best = max(frames, key=lambda t: _overlap(t[1].box, active[1]))
            return _with_popups(tops, best[0])
        return []

    def controls(self, frame: Frame, active: Active | None = None) -> list[Control]:
        try:
            tree = self._connect()
            pool = self._side_by_side()
        except Exception:
            self.complete, self.path = False, ""
            return []
        return self.read(tree, frame, active, pool)

    def read(self, tree, frame: Frame, active: Active | None = None, pool: Pool | None = None) -> list[Control]:
        """The controls of the active window. With a `pool`, elements are read side by side."""
        limits = self.limits
        start = self.clock()
        deadline = start + limits.seconds
        screen = (round(frame.width * frame.scale), round(frame.height * frame.scale))
        roots = self.roots(tree, deadline, screen, active)
        nodes: list[Node] = []
        complete = True
        path = "walk"
        fast = getattr(tree, "matches", None)
        refs: list[Any] = []
        if fast is not None and roots:
            for root in roots:
                if not self._is_slow(root[0]) and getattr(tree, "heavy", lambda _: False)(root):
                    self._slow[root[0]] = float("inf")
                if self._is_slow(root[0]):
                    refs = []
                    break
                found = fast(root, sorted(CONTROL_ROLES | MAYBE_ROLES | SURFACE_ROLES), limits.collection)
                if found is None:
                    # A huge table, no Collection, or an application that hangs: walk, and ask again later.
                    self._slow[root[0]] = self.clock() + AGAIN
                    refs = []
                    break
                refs.extend(found)
            if len(refs) >= limits.collection:
                complete = False
        if refs:
            path = "collection"
            late = lambda: self.clock() >= deadline  # noqa: E731
            step, start, cut = (PORTION if pool is not None else 1), 0, False
            while start < len(refs) and not cut:
                if late() or len(nodes) >= limits.controls:
                    cut = True
                    break
                read = _each(tree, pool, lambda t, ref: t.node(ref, want_box=True), refs[start:start + step], late)
                start += step
                for i, node in enumerate(read):
                    if node is LATE or (i and len(nodes) >= limits.controls):
                        cut = True
                        break
                    if node is not None and is_control(node) and not _outside(node.box, screen):
                        nodes.append(node)
            complete = complete and not cut
            # A match lists what lies below a root, not the root itself.
            tops = [tree.node(root) for root in roots]
            nodes = [n for n in tops if n is not None and n.role in SURFACE_ROLES and n.box] + nodes
        if not nodes:
            path = "walk"
            budget = Limits(
                nodes=limits.nodes, children=limits.children, depth=limits.depth,
                controls=limits.controls, seconds=max(0.0, deadline - self.clock()),
                call_timeout=limits.call_timeout, collection=limits.collection,
            )
            nodes, complete = walk(tree, roots, budget, screen, self.clock, pool)
        self.complete, self.path = complete, path
        return number(nodes, frame, limits.controls)

    def probe(self, frame: Frame, x: int, y: int, active: Active | None = None) -> Control | None:
        """What the application itself reports at an image point, or None when it cannot say.

        Descends by the application's own hit test and, where that stops early, by the
        boxes of the children. A named ancestor within a few levels that offers an action
        (the button around a label) stands for its inner parts. `source` is "probe" for
        an element that offers an action and "probe-static" for one that offers none.
        """
        try:
            tree = self._connect()
            deadline = self.clock() + 0.4
            px, py = round(x * frame.scale), round(y * frame.scale)
            screen = (round(frame.width * frame.scale), round(frame.height * frame.scale))
            roots = self.roots(tree, deadline, screen, active)
            # An open popup lies above the window that opened it.
            for root in reversed(roots):
                node = tree.node(root)
                if node is None or not _holds(node.box, px, py):
                    continue
                path = [node]
                while len(path) < 48 and self.clock() < deadline:
                    ref = tree.at(path[-1].ref, px, py)
                    step = tree.node(ref) if ref is not None else None
                    if step is None and 0 < path[-1].child_count <= self.limits.children:
                        for child in reversed(tree.children(path[-1].ref)):
                            inner = tree.node(child)
                            if inner is not None and has(inner.states, SHOWING) and _holds(_box(tree, inner), px, py):
                                step = inner
                                break
                            if self.clock() >= deadline:
                                return None
                    if step is None or any(step.ref == p.ref for p in path):
                        break
                    path.append(step)
                if self.clock() >= deadline:
                    return None
                found = self._judge(tree, path, frame)
                if found.name.strip().lower() in OPENERS and not self._editable(tree, root):
                    found = replace(found, source="probe-opener")
                return found
        except Exception:
            return None
        return None

    @staticmethod
    def _editable(tree, root: Any) -> bool:
        """Whether a window shows a field to write in. Unknown counts as yes."""
        found = tree.matches(root, ("entry", "text", "paragraph", "section"), 24, state=EDITABLE)
        if found is None or len(found) >= 24:
            return True
        return any(n is not None and has(n.states, EDITABLE) and has(n.states, SHOWING) for n in map(tree.node, found))

    def _judge(self, tree, path: list[Node], frame: Frame) -> Control | None:
        leaf = path[-1]
        for node in reversed(path[-5:]):
            if node.role in ("list item", "tree item", "link", "table cell") and not node.name.strip():
                node = replace(node, name=self._inner_name(tree, node))
            if node.role in CONTROL_ROLES and (node.name.strip() or node is leaf):
                return _as_control(node, _box(tree, node), frame, "probe")
        live = any(tree.clickable(node.ref) for node in path[-3:] if node.role not in TOP_ROLES)
        return _as_control(leaf, _box(tree, leaf), frame, "probe" if live else "probe-static")

    @staticmethod
    def _inner_name(tree, node: Node) -> str:
        """What a nameless item shows: the names of the labels inside it, never text contents."""
        names: list[str] = []
        queue = deque(tree.children(node.ref, min(node.child_count, 8)))
        for _ in range(12):
            if not queue:
                break
            inner = tree.node(queue.popleft(), want_box=False)
            if inner is None:
                continue
            if inner.name.strip():
                names.append(inner.name.strip())
            elif inner.child_count:
                queue.extend(tree.children(inner.ref, min(inner.child_count, 8)))
        return " ".join(names)

    def focus(self, frame: Frame, active: Active | None = None) -> Control | None:
        """The element with keyboard focus in the active window, or None when unknown."""
        try:
            tree = self._connect()
            deadline = self.clock() + 0.4
            screen = (round(frame.width * frame.scale), round(frame.height * frame.scale))
            for root in reversed(self.roots(tree, deadline, screen, active)):
                if self._is_slow(root[0]) or tree.heavy(root):
                    # LibreOffice cannot be asked. In its document window the keys go to the document;
                    # a dialog is a window of its own and stays unknown.
                    top = tree.node(root)
                    if top is not None and top.role in ("frame", "window") and tree.heavy(root):
                        return Control(0, "document text", "", (0, 0, 0, 0), "focus-document")
                    return None
                found = tree.matches(root, (), 8, state=FOCUSED)
                if found is None:
                    return None
                nodes = [n for n in map(tree.node, found) if n is not None and has(n.states, FOCUSED)]
                if nodes:
                    node = nodes[-1]
                    self._focused = node.ref
                    node, source = self._field(tree, root, node, deadline)
                    if len(nodes) > 1:
                        source = "focus-unsure"  # Chrome keeps the old focus marked: the address bar or the page
                    return _as_control(node, _box(tree, node), frame, source)
        except Exception:
            return None
        return None

    def _field(self, tree, root: Any, node: Node, deadline: float) -> tuple[Node, str]:
        """The focused node as the guard needs it, and where it lies.

        `focus-search` is a search field, or a single-line field of a browser outside its page
        (the address bar). `focus-page` is any other field inside a page, where Enter may send.
        `focus` is everything else. `focus-unsure` is a field whose place could not be read.
        """
        editable = node.role in ("section", "paragraph") and has(node.states, EDITABLE)
        if node.role not in ("entry", "text", "password text") and not editable:
            return node, "focus"
        page = self._in_page(tree, node.ref, deadline)
        if page is None:
            # Too deep or too slow to read up to the page: a window that holds one counts as a page.
            found = tree.matches(root, ("document web",), 1, timeout=self._left(deadline))
            if found is None:
                return node, "focus-unsure"
            page = True if found else None
        if node.role in ("entry", "text") and has(node.states, MULTI_LINE):
            node = replace(node, role="text area")  # Shift with Return only breaks the line here
        elif editable and page:
            node = replace(node, role="text area")  # a page's own editor: several lines
        attributes = tree.attributes(node.ref)
        if attributes.get("text-input-type") == "search" or "searchbox" in attributes.get("xml-roles", "").split():
            return node, "focus-search"
        if page:
            return node, "focus-page"
        if page is False and node.role == "entry" and tree.matches(root, ("document web",), 1,
                                                                   timeout=self._left(deadline)):
            return node, "focus-search"
        return node, "focus"

    def _left(self, deadline: float) -> float:
        """The time a last question may take: what is left, but at least 0.1 s."""
        return max(0.1, deadline - self.clock())

    def _in_page(self, tree, ref: Any, deadline: float) -> bool | None:
        """Whether an element lies inside a web page, or None when that could not be read in time."""
        try:
            for _ in range(48):
                ref = tree.parent(ref)
                if ref is None:
                    return False
                if self.clock() >= deadline:
                    return None
                above = tree.node(ref, want_box=False)
                if above is None:
                    return None
                if above.role == "document web":
                    return True
                if above.role in ("frame", "application"):
                    return False  # not "dialog": a page holds dialogs of its own
        except Exception:
            return None
        return None

    def caret(self, frame: Frame, active: Active | None = None) -> tuple[int, int, int] | None:
        """Where the text cursor stands: left edge, top and height in screen pixels, or None."""
        try:
            tree = self._connect()
            if self._focused is None and self.focus(frame, active) is None:
                return None
            ref, whole = self._focused, tree.dbus.UInt32(0)
            at = int(tree._obj(ref).Get(A + "Text", "CaretOffset", dbus_interface=PROPS, timeout=0.3))
            x, y, w, h = map(int, tree._call(ref, "Text", "GetCharacterExtents", tree.dbus.Int32(at), whole))
            if h <= 0 or (x, y) == (0, 0):  # past the last character: stand behind the one before
                x, y, w, h = map(int, tree._call(ref, "Text", "GetCharacterExtents", tree.dbus.Int32(at - 1), whole))
                x += w
            return (x, y, h) if h > 0 else None
        except Exception:
            self._focused = None
            return None


def _holds(box: Box | None, x: int, y: int) -> bool:
    return box is not None and box[0] <= x < box[0] + box[2] and box[1] <= y < box[1] + box[3]


def _box(tree, node: Node) -> Box | None:
    """The node's box; `node` leaves it out for roles that hold no control."""
    if node.box is not None:
        return node.box
    try:
        x, y, w, h = tree._call(node.ref, "Component", "GetExtents", tree.dbus.UInt32(0))
        return int(x), int(y), int(w), int(h)
    except Exception:
        return None


def _as_control(node: Node, box: Box | None, frame: Frame, source: str) -> Control:
    x, y, w, h = box or (0, 0, 0, 0)
    scaled = (round(x / frame.scale), round(y / frame.scale), round(w / frame.scale), round(h / frame.scale))
    return Control(0, node.role, " ".join(node.name.split())[:MAX_NAME], scaled, source)
