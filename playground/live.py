"""Open the prepared desktop in a window and lay the ink over it, until the window closes."""
import argparse
import signal
import subprocess
import sys
from pathlib import Path

from desk import Desktop

parser = argparse.ArgumentParser()
parser.add_argument("--scale", type=int, default=2)
parser.add_argument("--dark", action="store_true")
parser.add_argument("--ai", choices=("Claude", "Codex", "Grok"), help="who decides, instead of the fixed task")
options = parser.parse_args()
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
desk = Desktop(options.scale, options.dark, headless=False)
try:
    env = desk.start()
    env["ACCESSIBILITY_ENABLED"] = "1"      # applications tell what their controls are called
    desk.applications()
    desk.arrange()
    if options.ai:
        root = Path(__file__).resolve().parent.parent
        # Your own home, so each program finds your sign-in. The display stays the private one.
        env = env | {"HOME": str(Path.home()), "PYTHONPATH": str(root)}
        env.pop("XDG_CONFIG_HOME")
        play = subprocess.Popen([str(Path(sys.executable).parents[2] / "app/bin/python"), "-m", "desktop_control.app", options.ai],
                                env=env, cwd=root)
    else:
        play = subprocess.Popen([sys.executable, str(Path(__file__).with_name("play.py"))], env=env)
    print("Ctrl+Space", flush=True)
    desk.processes[0].wait()      # the window
    play.terminate()
except KeyboardInterrupt:
    pass
finally:
    desk.stop()
