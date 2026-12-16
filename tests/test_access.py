"""No real screen, process, or input device is required."""

import importlib.util, os, sys, time, types
from hashlib import sha256
from pathlib import Path
from threading import Event
from unittest import TestCase
from unittest.mock import patch
from desktop_control import access

LINUX = Path(access.__file__).with_name("access_linux.py")
BUS, ROOT = ":1.42", "/org/a11y/atspi/accessible/root"
MODAL, SELECTED, SHOWING = 1 << 16, 1 << 23, 1 << 25
LIVE = 1 << 8 | SHOWING | 1 << 30


class ControlTests(TestCase):
    window = {"title": "Example"}
    target = {"id": "example-1", "name": "Settings", "kind": "tab", "position": "55,66"}

    def review(self):
        with patch.object(access, "inspect", return_value=[self.target]):
            return access.Review(self.window, "Highlight the Settings tab.", Event())

    def test_ambiguous_and_missing(self):
        for choices in ([], [self.target, self.target]):
            with self.assertRaises(ValueError):
                access.match(choices, "tab", "Settings")

    def test_foreground_requires_exact_process_and_handle(self):
        match = dict(title="Notes", pid=9, handle=15)
        with patch.object(access, "windows_list", return_value=[match]) as available:
            self.assertEqual(access.resolve_foreground(Event(), (9, 15)), [match])
            self.assertEqual(available.call_args.kwargs["only"], 9)
            for ref in [(9, 17), (11, 15)]:
                self.assertEqual(access.resolve_foreground(Event(), ref), [])
        with patch.object(access, "windows_list", return_value=[match, match]):
            self.assertEqual(access.resolve_foreground(Event(), (9, 15)), [])

    def test_empty_field_label_and_literal_text(self):
        self.assertEqual(
            access.parse("Type in Note: garden plans"),
            ("type", "Note", "garden plans", 0),
        )
        for t in (
            "Type =1+1",
            "Type hello\nworld",
            "Run a command",
            "Submit",
            "Type @example",
        ):
            with self.assertRaises(ValueError):
                access.parse(t)

    def test_expired_or_canceled(self):
        with patch.object(access, "request") as call:
            r = self.review()
            e = Event()
            e.set()
            with self.assertRaises(ValueError):
                r.execute(e)
            r.expires = 0
            with self.assertRaises(ValueError):
                r.execute(Event())
            call.assert_not_called()

    def test_one_use_even_on_error(self):
        r = self.review()
        with patch.object(access, "request", side_effect=RuntimeError) as call:
            with self.assertRaises(RuntimeError):
                r.execute(Event())
            with self.assertRaises(ValueError):
                r.execute(Event())
            self.assertEqual(call.call_count, 1)

    def test_button_allowlist(self):
        rows = [
            dict(kind="click", name=x) for x in ("Next", "Send", "Delete", "Submit")
        ]
        with patch.object(access, "request", return_value={"items": rows}):
            self.assertEqual(access.inspect(self.window, Event()), rows[:1])
            self.assertFalse(access.safe_name("Password"))

    def test_only_unambiguous_display_options(self):
        rows = [
            dict(name="Dark mode", kind="toggle", checked=False),
            dict(name="Dark mode", kind="toggle", checked=None),
            dict(name="Send alerts", kind="toggle", checked=True),
        ]
        with patch.object(access, "request", return_value={"items": rows}):
            self.assertEqual(access.inspect(self.window, Event()), rows[:1])
        with self.assertRaises(ValueError):
            access.parse("Turn on Send alerts")
        self.assertEqual(
            access.parse("Turn off dark mode"), ("toggle", "dark mode", "", -1)
        )


class Node:
    """One synthetic AT-SPI object; it records calls and can run a hook."""

    def __init__(self, path, role, name="", state=LIVE, caps=(), text=None, action=""):
        self.path, self.role, self.name, self.state = path, role, name, state
        self.caps, self.text, self.action = caps, text, action
        self.children, self.parent, self.calls, self.hooks = [], None, [], {}

    def add(self, *nodes):
        for n in nodes:
            n.parent = self
            self.children.append(n)
        return self

    def _hit(self, method):
        self.calls.append(method)
        if method in self.hooks:
            self.hooks[method](self.calls.count(method))

    def GetState(self, timeout=None):
        self._hit("GetState")
        return [self.state, 0]

    def GetChildren(self, timeout=None):
        self._hit("GetChildren")
        return [(BUS, c.path) for c in self.children]

    def GetRoleName(self):
        self._hit("GetRoleName")
        return self.role

    def GetInterfaces(self):
        return ["org.a11y.atspi." + c for c in self.caps]

    def Get(self, iface, key, dbus_interface=None, timeout=None):
        return {
            "Name": lambda: self.name,
            "CharacterCount": lambda: len(self.text),
            "Parent": lambda: (BUS, self.parent.path),
        }[key]()

    def GetText(self, start, end):
        return self.text

    def InsertText(self, offset, char, size):
        self._hit("InsertText")
        assert len(char) == 1 and len(char.encode("utf-8")) == size
        self.text = self.text[:offset] + char + self.text[offset:]
        return True

    def DeleteText(self, start, end):
        self._hit("DeleteText")
        self.text = self.text[:start] + self.text[end:]
        return True

    def GetExtents(self, coords):
        return (0, 0, 10, 10)

    def GetIndexInParent(self):
        return self.parent.children.index(self)

    def GetChildAtIndex(self, i):
        return (BUS, self.children[i].path)

    def IsChildSelected(self, i):
        return bool(self.children[i].state & SELECTED)

    def SelectChild(self, i):
        self._hit("SelectChild")
        for n, c in enumerate(self.children):
            c.state = c.state | SELECTED if n == i else c.state & ~SELECTED
        return True

    def GetName(self, i):
        self._hit("GetName")
        return self.action

    def DoAction(self, i):
        self._hit("DoAction")
        return True


class LinuxAccessTests(TestCase):
    """Drive access_linux.py against a fake AT-SPI bus; no display is used."""

    def setUp(self):
        self.app = Node(ROOT, "application", "Fixture")
        self.frame = Node("/frame", "frame", "Notes")
        self.app.add(self.frame)
        registry = Node(ROOT, "desktop frame")
        registry.children = [self.app]
        nodes = {}

        def get_object(bus, path, introspect=True):
            if bus == "org.freedesktop.DBus":
                return types.SimpleNamespace(GetConnectionUnixProcessID=lambda *a, **k: 7)
            if bus == "org.a11y.atspi.Registry":
                return registry
            if path == ROOT:
                return self.app
            stack = [self.frame]
            while stack:
                n = stack.pop()
                nodes[n.path] = n
                stack.extend(n.children)
            return nodes[path]

        fake = types.ModuleType("dbus")
        fake.DBusException = RuntimeError
        fake.UInt32 = int
        fake.Interface = lambda obj, iface: obj
        fake.SessionBus = lambda: types.SimpleNamespace(
            get_object=lambda *a: types.SimpleNamespace(GetAddress=lambda **k: "")
        )
        fake.bus = types.SimpleNamespace(
            BusConnection=lambda address: types.SimpleNamespace(get_object=get_object)
        )
        with patch.dict(sys.modules, {"dbus": fake}):
            spec = importlib.util.spec_from_file_location("access_linux_fake", LINUX)
            self.linux = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.linux)
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("SSH_CONNECTION", None)
        self.window = dict(bus=BUS, path="/frame", title="Notes", pid=7)

    def call(self, op, **req):
        return self.linux.run(dict(op=op, self=1, only=None, window=self.window, **req))

    def apply(self, name, during_guard=None, **req):
        [item] = [i for i in self.call("inspect")["items"] if i["name"] == name]
        if during_guard:
            # Listing the app's windows: 1 finds the target, 2 rechecks it
            # after the scan, 3 is the guard immediately before the mutation.
            base = self.app.calls.count("GetChildren")
            self.app.hooks["GetChildren"] = lambda n: n == base + 3 and during_guard()
        return self.call(
            "apply",
            item=item,
            expires=time.time() + 30,
            file=str(LINUX),
            digest=sha256(LINUX.read_bytes()).hexdigest(),
            **req,
        )

    def entry(self):
        field = Node("/note", "entry", "Note", LIVE | 1 << 7, ("EditableText", "Text"), "")
        self.frame.add(field)
        return field

    def tabs(self):
        names = ("Draft", "Settings", "Archive")
        tabs = [Node("/tab/" + n, "page tab", n, caps=("Component",)) for n in names]
        tabs[0].state |= SELECTED
        self.frame.add(Node("/tabs", "page tab list", caps=("Selection",)).add(*tabs))
        return tabs

    def test_unchanged_targets_are_written_and_read_back(self):
        field = self.entry()
        tabs = self.tabs()
        self.assertEqual(self.apply("Note", text="plan")["result"], "verified")
        self.assertEqual(field.text, "plan")
        self.assertEqual(self.apply("Settings")["result"], "verified")
        self.assertTrue(tabs[1].state & SELECTED)

    def test_user_typing_during_modal_check_is_not_overwritten(self):
        field = self.entry()
        typed = lambda: setattr(field, "text", "user draft")
        with self.assertRaises(ValueError):
            self.apply("Note", typed, text="plan")
        self.assertEqual(field.text, "user draft")
        self.assertNotIn("InsertText", field.calls)

    def test_nested_modal_opening_during_action_lookup_blocks_click(self):
        button = Node("/next", "push button", "Next", caps=("Action",), action="click")
        self.frame.add(button)
        dialog = Node("/dialog", "dialog", "Discard changes?", LIVE | MODAL)
        button.hooks["GetName"] = lambda n: self.frame.add(dialog)
        with self.assertRaises(ValueError):
            self.apply("Next")
        self.assertNotIn("DoAction", button.calls)

    def test_hidden_nested_modal_does_not_block(self):
        button = Node("/next", "push button", "Next", caps=("Action",), action="click")
        hidden = Node("/dialog", "dialog", "Old", (LIVE | MODAL) & ~SHOWING)
        self.frame.add(button, hidden)
        self.assertEqual(self.apply("Next")["result"], "requested")
        self.assertIn("DoAction", button.calls)

    def test_title_change_during_scan_withholds_stale_items(self):
        field = self.entry()
        field.hooks["GetRoleName"] = lambda n: setattr(self.frame, "name", "Other")
        self.assertEqual(self.call("inspect"), {"error": "target"})

    def test_tab_reorder_before_selection_selects_reviewed_tab(self):
        draft, settings, archive = self.tabs()
        strip = settings.parent
        reorder = lambda: strip.children.append(strip.children.pop(1))
        self.assertEqual(self.apply("Settings", reorder)["result"], "verified")
        self.assertTrue(settings.state & SELECTED)
        self.assertFalse(archive.state & SELECTED or draft.state & SELECTED)

    def test_direct_unicode_input_and_no_bulk_fallback(self):
        field = self.entry()
        self.assertEqual(self.apply("Note", text="café")["result"], "verified")
        self.assertEqual(field.calls.count("InsertText"), 4)
        self.assertEqual(field.text, "café")

    def test_stop_when_another_writer_changes_the_prefix(self):
        field = self.entry()
        field.hooks["InsertText"] = lambda n: setattr(field, "text", "draft")
        with self.assertRaises(ValueError):
            self.apply("Note", text="plan")
        self.assertEqual(field.calls.count("InsertText"), 1)
        self.assertEqual(field.text, "pdraft")
