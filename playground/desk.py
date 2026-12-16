"""A private, composited Xfce desktop with real applications, at 1x or 2x, light or dark.

    python3 playground/desk.py --scale 2 --dark        in a window
    python3 playground/desk.py --headless              without one, for recording

Xfce comes from packages unpacked in ~/.cache/desktop-control/xfce; nothing is installed.
Prints one JSON line with the environment to use, then runs until stdin closes.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent / "fixtures")]
import sheet  # noqa: E402

HERE = Path(__file__).parent
XFCE = Path(os.environ.get("DESKTOP_CONTROL_CACHE", Path.home() / ".cache/desktop-control")) / "xfce/usr"
LIB = "lib/x86_64-linux-gnu"
WIDTH, HEIGHT = 1440, 900
CALC = (40, 92, 716, 640)
MAIL = (800, 150, 600, 600)


def free_display() -> int:
    """WSLg keeps the socket folder read-only, so X servers listen on the abstract socket only."""
    for number in range(60, 90):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            if probe.connect_ex(f"\0/tmp/.X11-unix/X{number}") and not Path(f"/tmp/.X11-unix/X{number}").exists():
                return number
    raise RuntimeError("no free X display")


def channel(name: str, props: dict) -> str:
    """One xfconf channel file from {"/a/b": value}."""
    def typed(value) -> str:
        kind = {bool: "bool", int: "int", float: "double", str: "string"}[type(value)]
        return f'type="{kind}" value="{str(value).lower() if isinstance(value, bool) else value}"'

    def emit(prefix: str) -> str:
        names = dict.fromkeys(path[len(prefix):].split("/")[0] for path in props if path.startswith(prefix))
        out = ""
        for name in names:
            value = props.get(prefix + name)
            inner = emit(prefix + name + "/")
            if isinstance(value, list):
                head, inner = 'type="array"', "".join(f"<value {typed(v)}/>" for v in value) + inner
            else:
                head = 'type="empty"' if value is None else typed(value)
            out += f'<property name="{name}" {head}>{inner}</property>'
        return out

    return f'<?xml version="1.0" encoding="UTF-8"?><channel name="{name}" version="1.0">{emit("/")}</channel>'


class Desktop:
    width, height = WIDTH, HEIGHT

    def __init__(self, scale: int = 1, dark: bool = False, headless: bool = True) -> None:
        self.scale, self.dark, self.headless = scale, dark, headless
        self.root = Path(tempfile.mkdtemp(prefix="ink-desk-"))
        self.processes: list[subprocess.Popen] = []

    def spawn(self, *argv: str, **kw) -> subprocess.Popen:
        log = open(self.root / "log.txt", "ab")
        process = subprocess.Popen(argv, env=self.env, stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=log, start_new_session=True, **kw)
        self.processes.append(process)
        return process

    def start(self) -> dict[str, str]:
        size = f"{self.width * self.scale}x{self.height * self.scale}"
        number = str(free_display())
        ready, write = os.pipe()
        if self.headless:
            server = ["Xvfb", ":" + number, "-displayfd", str(write), "-screen", "0", size + "x24", "-dpi", str(96 * self.scale)]
        else:
            server = ["Xephyr", ":" + number, "-displayfd", str(write), "-screen", size + "x24", "-dpi", str(96 * self.scale),
                      "-title", "Desktop Control", "-no-host-grab"]
        self.env = dict(os.environ)
        self.processes.append(subprocess.Popen(server + ["-nolisten", "tcp", "-noreset"], pass_fds=[write],
                                               stderr=open(self.root / "x.txt", "wb"), start_new_session=True))
        os.close(write)
        if not os.read(ready, 16).strip():
            raise RuntimeError("the X server did not start: " + (self.root / "x.txt").read_text()[-400:])
        home = self.root / "home"
        conf = home / ".config/xfce4/xfconf/xfce-perchannel-xml"
        conf.mkdir(parents=True)
        shade = "-dark" if self.dark else ""
        ground = [0.115, 0.118, 0.122, 1.0] if self.dark else [0.80, 0.805, 0.79, 1.0]
        wall = {"color-style": 0, "image-style": 0, "rgba1": ground}
        (conf / "xsettings.xml").write_text(channel("xsettings", {
            "/Net/ThemeName": "Greybird" + shade, "/Net/IconThemeName": "elementary-xfce" + shade,
            "/Xft/DPI": 96, "/Xft/Antialias": 1, "/Xft/Hinting": 0, "/Xft/RGBA": "none",
            "/Gtk/FontName": "Liberation Sans 10", "/Gtk/CursorThemeName": "Adwaita",
            "/Gtk/CursorThemeSize": 24, "/Gdk/WindowScalingFactor": self.scale,
            "/Net/EnableEventSounds": False}))
        theme = "Default-xhdpi" if self.scale == 2 else "Greybird" + shade
        (conf / "xfwm4.xml").write_text(channel("xfwm4", {
            "/general/theme": theme, "/general/use_compositing": True, "/general/vblank_mode": "off",
            "/general/title_font": "Liberation Sans Bold 9", "/general/workspace_count": 1,
            "/general/show_dock_shadow": False, "/general/button_layout": "O|HMC", "/general/raise_on_click": True}))
        (conf / "xfce4-desktop.xml").write_text(channel("xfce4-desktop", {
            "/desktop-icons/style": 0,
            **{f"/backdrop/screen0/{m}/workspace0/{k}": v for m in ("monitorscreen", "monitordefault", "monitor0")
               for k, v in wall.items()}}))
        (conf / "xfce4-panel.xml").write_text(channel("xfce4-panel", {
            "/configver": 2, "/panels": [1], "/panels/dark-mode": self.dark,
            "/panels/panel-1/position": "p=8;x=0;y=0", "/panels/panel-1/length": 100.0,
            "/panels/panel-1/position-locked": True, "/panels/panel-1/size": 34,
            "/panels/panel-1/icon-size": 16, "/panels/panel-1/plugin-ids": [1, 2, 3, 4],
            "/plugins/plugin-1": "applicationsmenu", "/plugins/plugin-2": "tasklist",
            "/plugins/plugin-3": "separator", "/plugins/plugin-3/expand": True, "/plugins/plugin-4": "clock"}))

        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "XAUTHORITY")
                    and not k.startswith(("ANTHROPIC", "CLAUDE"))}
        self.env.update({
            "DISPLAY": ":" + number, "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_CACHE_HOME": str(home / ".cache"), "XDG_DATA_HOME": str(home / ".local/share"),
            "XDG_RUNTIME_DIR": str(self.root), "XDG_CURRENT_DESKTOP": "XFCE", "XDG_SESSION_TYPE": "x11",
            "XDG_DATA_DIRS": f"{XFCE}/share:/usr/local/share:/usr/share",
            "LD_LIBRARY_PATH": f"{XFCE}/{LIB}", "PATH": f"{XFCE}/bin:" + os.environ["PATH"],
            "GTK_PATH": f"{XFCE}/{LIB}/gtk-3.0", "GDK_BACKEND": "x11", "SAL_USE_VCLPLUGIN": "gtk3",
            "XCURSOR_THEME": "Adwaita", "XCURSOR_SIZE": str(24 * self.scale), "GDK_SCALE": str(self.scale),
            "LIBGL_ALWAYS_SOFTWARE": "1", "INK_SCALE": str(self.scale), "INK_DARK": str(int(self.dark)),
            "PULSE_SERVER": os.environ.get("PULSE_SERVER", "")})
        bus = subprocess.run(["dbus-daemon", *self.bus_options(), "--fork", "--print-address=1", "--print-pid=1"],
                             env=self.env, capture_output=True, text=True, check=True).stdout.split()
        self.env["DBUS_SESSION_BUS_ADDRESS"], self.bus = bus[0], int(bus[1])
        self.session()
        return self.env

    def bus_options(self) -> list[str]:
        return ["--session"]

    def session(self) -> None:
        """The window manager, the background and the panel."""
        self.spawn(f"{XFCE}/bin/xfsettingsd", "--no-daemon", "--disable-wm-check")
        time.sleep(0.5)
        # xfwm4 and the panel read compiled-in /usr paths: show them the unpacked ones there.
        view = ["bwrap", "--dev-bind", "/", "/", "--tmpfs", "/usr/share"]
        for name in ("fonts", "X11", "icons", "glib-2.0", "mime", "fontconfig", "zoneinfo", "applications"):
            view += ["--ro-bind-try", f"/usr/share/{name}", f"/usr/share/{name}"]
        for name in ("xfwm4", "xfce4", "themes", "desktop-directories"):
            view += ["--ro-bind-try", f"{XFCE}/share/{name}", f"/usr/share/{name}"]
        plugins = f"/usr/{LIB}/xfce4"
        view += ["--ro-bind", f"{XFCE}/{LIB}/xfce4", plugins]
        self.spawn(*view, f"{XFCE}/bin/xfwm4")
        self.spawn(f"{XFCE}/bin/xfdesktop", "--disable-wm-check")
        self.spawn(*view, f"{XFCE}/bin/xfce4-panel")

    def applications(self) -> None:
        book = sheet.write(self.root / "Studio 2026.fods")
        profile = self.root / "chrome"
        page = self.root / "mail.html"
        shutil.copy(HERE / "fixtures/mail.html", page)
        self.spawn("libreoffice", "--calc", "--norestore", "--nologo", "--nofirststartwizard",
                   f"-env:UserInstallation=file://{self.root}/office", str(book))
        self.spawn("google-chrome", f"--app=file://{page}", f"--user-data-dir={profile}", "--no-first-run",
                   "--no-default-browser-check", "--disable-gpu", "--password-store=basic",
                   "--disable-sync", "--disable-background-networking", "--force-renderer-accessibility",
                   f"--force-device-scale-factor={self.scale}", *(["--force-dark-mode"] if self.dark else []))

    def arrange(self, timeout: float = 30.0) -> None:
        """Put both windows in place once they are up. Positions are the outer frame's."""
        from Xlib import X, display
        from Xlib.protocol import event
        screen = display.Display(self.env["DISPLAY"])
        root = screen.screen().root
        atom = screen.intern_atom
        want = {"libreoffice": CALC, "chrome": MAIL}
        deadline = time.monotonic() + timeout

        def send(window, kind, data):
            root.send_event(event.ClientMessage(window=window, client_type=atom(kind), data=(32, data)),
                            event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
            screen.sync()

        while want and time.monotonic() < deadline:
            time.sleep(0.4)
            listed = root.get_full_property(atom("_NET_CLIENT_LIST"), X.AnyPropertyType)
            for number in listed.value if listed else ():
                window = screen.create_resource_object("window", number)
                name = " ".join(window.get_wm_class() or ()).lower()
                title = window.get_full_text_property(atom("_NET_WM_NAME")) or ""
                key = next((k for k in want if k in name), None)
                if key is None or (key == "libreoffice" and "2026" not in title):
                    continue
                time.sleep(1.5)
                x, y, w, h = (v * self.scale for v in want.pop(key))
                send(window, "_NET_WM_STATE", [0, atom("_NET_WM_STATE_MAXIMIZED_VERT"),
                                               atom("_NET_WM_STATE_MAXIMIZED_HORZ"), 2, 0])
                time.sleep(0.4)
                send(window, "_NET_MOVERESIZE_WINDOW", [(2 << 12) | (15 << 8) | 10, x, y, w, h])
        time.sleep(1.0)
        screen.close()

    def stop(self) -> None:
        for process in reversed(self.processes):
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        try:
            os.kill(self.bus, signal.SIGTERM)
        except (ProcessLookupError, AttributeError):
            pass
        for process in self.processes:
            try:
                process.wait(3)
            except subprocess.TimeoutExpired:
                process.kill()
        shutil.rmtree(self.root, ignore_errors=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--scale", type=int, default=1, choices=(1, 2))
    parser.add_argument("--dark", action="store_true")
    parser.add_argument("--headless", action="store_true")
    options = parser.parse_args()
    desk = Desktop(options.scale, options.dark, options.headless)
    try:
        env = desk.start()
        desk.applications()
        desk.arrange()
        print(json.dumps({k: v for k, v in env.items() if os.environ.get(k) != v} | {"ROOT": str(desk.root)}), flush=True)
        sys.stdin.read()
    finally:
        desk.stop()
