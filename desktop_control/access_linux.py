"""One local accessibility operation. Never inject input into the WSL host."""

import dbus, sys, json, time, os, re
from pathlib import Path
from hashlib import sha256

A = "org.a11y.atspi."
P = "org.freedesktop.DBus.Properties"
ROOT = "/org/a11y/atspi/accessible/root"
# AT-SPI state bits.
MODAL, SELECTED, SHOWING = 1 << 16, 1 << 23, 1 << 25
LIMIT = 420


def run(req):
    if os.environ.get("SSH_CONNECTION"):
        raise ValueError
    b = dbus.SessionBus()
    bus = dbus.bus.BusConnection(
        b.get_object("org.a11y.Bus", "/org/a11y/bus").GetAddress(
            dbus_interface="org.a11y.Bus"
        )
    )

    def get(ref):
        return bus.get_object(*ref, introspect=False)

    def acc(obj):
        return dbus.Interface(obj, A + "Accessible")

    def prop(obj, iface, key):
        return obj.Get(A + iface, key, dbus_interface=P, timeout=0.5)

    def name(o):
        return str(prop(o, "Accessible", "Name"))

    def active(o, state=None):
        if state is None:
            state = int(acc(o).GetState(timeout=0.6)[0])
        return all(state & (1 << n) for n in (8, 25, 30))

    def targets():
        root = get(("org.a11y.atspi.Registry", "/org/a11y/atspi/accessible/root"))
        for ref in acc(root).GetChildren():
            if req.get("window") and ref[0] != req["window"]["bus"]:
                continue
            try:
                pid = int(
                    bus.get_object(
                        "org.freedesktop.DBus", "/org/freedesktop/DBus"
                    ).GetConnectionUnixProcessID(
                        str(ref[0]), dbus_interface="org.freedesktop.DBus"
                    )
                )
                if pid == req["self"] or (req.get("only") and pid != req["only"]):
                    continue
                if re.search(
                    "terminal|xterm|konsole|password|keepass|keyring|vault|bitwarden",
                    name(get(ref)),
                    re.I,
                ):
                    continue
                for child in acc(get(ref)).GetChildren(timeout=0.6):
                    o = get(child)
                    if (
                        child[0] == ref[0]
                        and acc(o).GetRoleName() in ("frame", "window")
                        and active(o)
                    ):
                        t = name(o)
                        if t:
                            yield (
                                dict(
                                    bus=str(child[0]),
                                    path=str(child[1]),
                                    title=t,
                                    pid=pid,
                                ),
                                o,
                            )
            except dbus.DBusException:
                continue

    if req["op"] == "windows":
        return dict(windows=[x for x, _ in targets()])
    matches = [(x, o) for x, o in targets() if x == req["window"]]
    if len(matches) != 1:
        return {"error": "target"}
    [(window, top)] = matches

    def modal(ref):
        state = int(acc(get(ref)).GetState(timeout=0.6)[0])
        return state & SHOWING and state & MODAL, state

    def modal_open():
        # GTK can leave the original frame enabled underneath a file chooser.
        app = get((window["bus"], ROOT))
        for child in acc(app).GetChildren(timeout=0.6):
            if child[0] == window["bus"] and modal(child)[0]:
                return True
        # In-window dialogs (libadwaita, web content) nest inside the frame.
        todo = list(acc(top).GetChildren(timeout=0.6))
        seen = set()
        while todo:
            ref = todo.pop()
            if ref[0] != window["bus"] or ref[1] in seen:
                continue
            seen.add(ref[1])
            if len(seen) > 2 * LIMIT:
                raise ValueError
            found, state = modal(ref)
            if found:
                return True
            if state & SHOWING:
                todo.extend(acc(get(ref)).GetChildren(timeout=0.6))
        return False

    def window_current():
        return active(top) and name(top) == window["title"] and not modal_open()

    def matches_text(obj, path):
        expected = req.get("expected", "")
        if not expected:
            return int(prop(obj, "Text", "CharacterCount")) == 0
        if path != req["item"]["id"]:
            return False
        return (
            int(prop(obj, "Text", "CharacterCount")) == len(expected)
            and dbus.Interface(obj, A + "Text").GetText(0, -1) == expected
        )

    def checked(obj):
        state = acc(obj).GetState()
        # AT-SPI CHECKED is bit 4, INDETERMINATE is bit 32.
        if len(state) < 2 or int(state[1]) & 1:
            return None
        return bool(int(state[0]) & 16)

    def guard_action(ready=lambda: True):
        # Provider calls can block or open a dialog after the initial inspection.
        # The slow window checks run first; the target's own precondition runs
        # last so a user edit during the modal scan is not overwritten.
        if not window_current() or not active(o) or name(o) != item["name"]:
            raise ValueError
        result = ready()
        if not result or time.time() >= req["expires"]:
            raise ValueError
        return result

    def observe():
        todo = list(acc(top).GetChildren())
        seen = set()
        while todo:
            ref = todo.pop(0)
            if ref[0] != window["bus"] or ref[1] in seen:
                continue
            seen.add(ref[1])
            if len(seen) > LIMIT:
                raise ValueError
            o = get(ref)
            state = int(acc(o).GetState(timeout=0.6)[0])
            if state & MODAL and state & SHOWING:
                raise ValueError
            if not active(o, state):
                continue
            a = acc(o)
            role = str(a.GetRoleName())
            if role in ("password text", "terminal", "document web", "entry password"):
                continue
            caps = {str(x).split(".")[-1] for x in a.GetInterfaces()}
            kind = None
            position = None
            extra = {}
            if (
                role in ("entry", "text")
                and {"EditableText", "Text"} <= caps
                and int(a.GetState()[0]) & 128
            ):
                if matches_text(o, str(ref[1])):
                    kind = "type"
                    if "Component" in caps:
                        x, y, w, h = dbus.Interface(o, A + "Component").GetExtents(
                            dbus.UInt32(0)
                        )
                        position = f"{int(x + w // 2)},{int(y + h // 2)}"
            elif role == "page tab" and "Component" in caps:
                # GTK notebooks expose the editor beneath the selected page.
                if int(a.GetState()[0]) & SELECTED:
                    todo.extend(a.GetChildren())
                kind = "tab"
                x, y, w, h = dbus.Interface(o, A + "Component").GetExtents(
                    dbus.UInt32(0)
                )
                position = f"{int(x + w // 2)},{int(y + h // 2)}"
            elif role == "check box" and "Action" in caps:
                state = checked(o)
                if state is None:
                    continue
                kind = "toggle"
                extra["checked"] = state
                if "Component" in caps:
                    x, y, w, h = dbus.Interface(o, A + "Component").GetExtents(
                        dbus.UInt32(0)
                    )
                    position = f"{int(x + w // 2)},{int(y + h // 2)}"
            elif role in ("button", "push button") and "Action" in caps:
                kind = "click"
                if "Component" in caps:
                    x, y, w, h = dbus.Interface(o, A + "Component").GetExtents(
                        dbus.UInt32(0)
                    )
                    position = f"{int(x + w // 2)},{int(y + h // 2)}"
            elif role == "scroll bar" and "Value" in caps:
                kind = "scroll"
                position = float(prop(o, "Value", "CurrentValue"))
            else:
                todo.extend(a.GetChildren())
            if kind:
                yield (
                    dict(
                        id=str(ref[1]),
                        kind=kind,
                        name=name(o),
                        position=position,
                        **extra,
                    ),
                    o,
                )

    items = list(observe())
    # The title or a dialog can change while the scan waits on the provider.
    if not window_current():
        return {"error": "target"}
    if req["op"] == "inspect":
        return dict(items=[x for x, _ in items])
    [(item, o)] = [(x, ob) for x, ob in items if x == req["item"]]
    if (
        time.time() > req["expires"]
        or sha256(Path(req["file"]).read_bytes()).hexdigest() != req["digest"]
    ):
        raise ValueError
    if item["kind"] == "type":
        editor = dbus.Interface(o, A + "EditableText")
        reader = dbus.Interface(o, A + "Text")
        expected, desired = req.get("expected", ""), req["text"]
        # Insert directly into the reviewed field. Never fall back to paste,
        # a staging file or replacing the entire field on a failed insert.
        def unchanged():
            return int(prop(o, "Text", "CharacterCount")) == len(expected) and (
                not expected or reader.GetText(0, -1) == expected
            )

        prefix = 0
        while prefix < min(len(expected), len(desired)) and expected[prefix] == desired[prefix]:
            prefix += 1
        if prefix < len(expected):
            guard_action(unchanged)
            if not editor.DeleteText(prefix, len(expected)):
                raise ValueError
            expected = expected[:prefix]
        for char in desired[prefix:]:
            started = time.monotonic()
            guard_action(unchanged)
            if not editor.InsertText(len(expected), char, len(char.encode("utf-8"))):
                raise ValueError
            expected += char
            if len(expected) < len(desired):
                time.sleep(max(0, 0.03 - (time.monotonic() - started)))
        ok = unchanged()
    elif item["kind"] == "tab":
        def slot():
            # Address the reviewed tab by its current index, never a cached one.
            ref = prop(o, "Accessible", "Parent")
            if ref[0] != window["bus"]:
                raise ValueError
            parent = get(ref)
            i = int(acc(o).GetIndexInParent())
            if acc(parent).GetChildAtIndex(i)[1] != item["id"]:
                raise ValueError
            return dbus.Interface(parent, A + "Selection"), i

        select, i = slot()
        if not select.IsChildSelected(i):
            select, i = guard_action(slot)
            select.SelectChild(i)
        # Read the selection back from the tab itself; its index may move again.
        ok = bool(int(acc(o).GetState()[0]) & SELECTED)
    elif item["kind"] == "toggle":
        desired = req["direction"] == 1
        if checked(o) is not item["checked"]:
            raise ValueError
        if item["checked"] != desired:
            action = dbus.Interface(o, A + "Action")
            if str(action.GetName(0)).casefold() not in ("toggle", "click", "activate"):
                raise ValueError
            guard_action(lambda: checked(o) is item["checked"])
            if not action.DoAction(0):
                raise ValueError
        ok = checked(o) is desired
    elif item["kind"] == "scroll":
        v = lambda key: float(prop(o, "Value", key))
        low, high = v("MinimumValue"), v("MaximumValue")
        prev = v("CurrentValue")
        if prev != item["position"]:
            raise ValueError
        new = max(low, min(high, prev + req["direction"] * max(1, (high - low) / 10)))
        if new == prev:
            raise ValueError
        guard_action(lambda: v("CurrentValue") == prev)
        o.Set(
            A + "Value",
            "CurrentValue",
            dbus.Double(new, variant_level=1),
            dbus_interface=P,
        )
        ok = (v("CurrentValue") - prev) * req["direction"] > 0
    else:
        pattern = dbus.Interface(o, A + "Action")
        if str(pattern.GetName(0)).lower() not in ("press", "click", "activate"):
            raise ValueError
        guard_action()
        if not pattern.DoAction(0):
            raise ValueError
        ok = False
    return dict(result="verified" if ok else "requested")


if __name__ == "__main__":
    print(json.dumps(run(json.load(sys.stdin)), allow_nan=False))
