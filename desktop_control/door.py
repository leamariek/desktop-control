"""A door for another program on this computer, such as the one a phone talks to.

It is a local socket (a named pipe on Windows) that only the same user can open. It has no network port:
nothing outside this computer reaches it. It is closed unless the settings file says `"door": true`.

One JSON object per line. In:

    {"do": "ask", "text": "...", "ai": "Codex"}       ai is optional
    {"do": "answer", "question": 7, "yes": true}      the number comes with the question
    {"do": "stop"}        {"do": "state"}

Out: the state after every command and whenever it changes, and what happens:

    {"state": "running", "ai": "Claude", "question": {"id": 7, "text": "Send to Mara?"}}
    {"event": "done", "text": "Sent to Mara"}         also fail, ask, declined, expired

    python -m desktop_control.door ask "Answer Mara with the December total"
"""
from __future__ import annotations

import getpass
import json
import sys

from PySide6.QtCore import QObject
from PySide6.QtNetwork import QLocalServer, QLocalSocket

NAME = "desktop-control-" + "".join(c for c in getpass.getuser() if c.isalnum())
LONGEST = 4000      # characters of one request
TOLD = ("done", "fail", "ask", "declined", "expired")


class Door(QObject):
    def __init__(self, app) -> None:
        super().__init__()
        self.app, self.guests = app, []
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.setMaxPendingConnections(4)
        QLocalServer.removeServer(NAME)      # what a crashed copy left behind
        self.open = self.server.listen(NAME)
        self.server.newConnection.connect(self._let_in)
        app.told.connect(self._told)

    def _let_in(self) -> None:
        while guest := self.server.nextPendingConnection():
            if len(self.guests) >= 4:
                guest.abort()
                continue
            self.guests.append(guest)
            guest.readyRead.connect(lambda g=guest: self._read(g))
            guest.disconnected.connect(lambda g=guest: g in self.guests and self.guests.remove(g))
            self._say(guest, self.state())

    def _read(self, guest) -> None:
        while guest.canReadLine():
            line = bytes(guest.readLine()).decode("utf-8", "replace")
            if len(line) > 4 * LONGEST:
                return guest.abort()
            try:
                answer = self.handle(json.loads(line))
            except (ValueError, TypeError, AttributeError):
                answer = {"error": "not understood"}
            self._say(guest, answer)

    def _say(self, guest, message: dict) -> None:
        guest.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
        guest.flush()

    def _told(self, kind: str, data: dict) -> None:
        message = {"event": kind, "text": str(data.get("text", ""))} if kind in TOLD else \
            self.state() if kind in ("state", "review") else None
        for guest in list(self.guests) if message else ():
            self._say(guest, message)

    # -- what it knows and does

    def state(self) -> dict:
        app = self.app
        asked = {"id": app.token, "text": app.ink.question} if app.token is not None else None
        return {"state": app.state, "ai": app.ink.who, "connected": list(app.kept["connected"]), "question": asked}

    def handle(self, message: dict) -> dict:
        app, do = self.app, message.get("do")
        if do == "ask":
            text, who = str(message.get("text", "")).strip(), message.get("ai")
            if not text or len(text) > LONGEST:
                return {"error": "a request needs between 1 and 4000 characters"}
            if who is not None and who not in app.kept["connected"]:
                return {"error": f"{who} is not connected"}
            app.request(text, who)
        elif do == "answer":
            # A yes for a question that is no longer the open one must never count for the next.
            if app.token is None or message.get("question") != app.token or not isinstance(message.get("yes"), bool):
                return {"error": "that question is not open"} | self.state()
            app.answer(message["yes"])
        elif do == "stop":
            app.stop()
        elif do != "state":
            return {"error": "not understood"}
        return self.state()


def main(argv: list[str]) -> int:
    """ask TEXT [AI] | stop | state | answer ID yes|no. After ask it stays until the work ends, and prints what it is told."""
    if not argv or argv[0] not in ("ask", "stop", "state", "answer"):
        print(main.__doc__)
        return 2
    message = {"do": argv[0]}
    if argv[0] == "ask":
        message |= {"text": argv[1]} | ({"ai": argv[2]} if len(argv) > 2 else {})
    elif argv[0] == "answer":
        message |= {"question": int(argv[1]), "yes": argv[2] == "yes"}
    door = QLocalSocket()
    door.connectToServer(NAME)
    if not door.waitForConnected(2000):
        print("Desktop Control is not running, or its door is closed.", file=sys.stderr)
        return 1
    door.write((json.dumps(message) + "\n").encode())
    seen = 0
    while door.waitForReadyRead(600_000 if argv[0] == "ask" else 3000):
        while door.canReadLine():
            line = bytes(door.readLine()).decode().strip()
            seen += 1
            print(line, flush=True)
            told = json.loads(line)
            if "error" in told or seen >= 2 and argv[0] != "ask" or told.get("event") in ("done", "fail", "ask", "declined"):
                return 1 if "error" in told else 0
    return 1


if __name__ == "__main__":
    from PySide6.QtCore import QCoreApplication
    _ = QCoreApplication(sys.argv[:1])
    sys.exit(main(sys.argv[1:]))
