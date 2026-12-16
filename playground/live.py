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
options = parser.parse_args()
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
desk = Desktop(options.scale, options.dark, headless=False)
try:
    env = desk.start()
    desk.applications()
    desk.arrange()
    play = subprocess.Popen([sys.executable, str(Path(__file__).with_name("play.py"))], env=env)
    print("Ctrl+Space", flush=True)
    desk.processes[0].wait()      # the window
    play.terminate()
except KeyboardInterrupt:
    pass
finally:
    desk.stop()
