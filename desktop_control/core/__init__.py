r"""The engine: sees the screen, asks the AI, acts, and looks again. Runs without a window of its own.

This is the contract its parts are built against. A change to a seam is made here first.

    model.py            the shared types and protocols
    actions.py          action lines and their parser
    guard.py            what may run at once
    engine.py           session, Stop, takeover, event log
    brain.py            Claude: a warm Claude Code process
    rpc.py              Codex and Grok: one warm process each, spoken to in JSON-RPC
    x11.py              capture, pointer, keys, and the watch for the person's hands
    controls_linux.py   controls on the screen as numbered hints
    win.py              the same on Windows: capture, pointer, keys, and the watch
    controls_windows.py controls through UI Automation, under the same role names
    place.py            where the AI programs are found, also inside WSL

## Types

- `Frame(id, width, height, jpeg, scale, taken, window)`: `scale` maps image pixels to screen pixels; `taken` is monotonic.
- `Control(number, role, name, box, source)`: `box` in image pixels of its frame.
- `Hints(controls, complete, active)`: a tuple of `Control` with two facts about the reading. `complete` is true only when nothing (budget, timeout, error, no accessibility bus) cut it short. `active` is the focused top-level window's box in image pixels, or None.
- `Action(kind, args, frame_id, generation)`.
- `Verdict(kind, reason)`: `allow`, `review`, `refuse`.

## Action lines

One action per line, complete at the newline. An unknown or malformed line is refused and logged, never guessed.

```
click X Y | click #N        double, right: same arguments
move X Y                    drag X1 Y1 X2 Y2
scroll X Y DX DY            type TEXT        (rest of line, \n and \\ escaped)
key ctrl+s                  wait MS          (2000 at most)
look                        ask TEXT         say TEXT
point X Y TEXT              circle X1 Y1 X2 Y2    note X Y TEXT    clear
review TEXT                 done TEXT        fail TEXT
```

`look` ends the turn and asks for a fresh frame. `review` announces that a consequential action follows. The engine keeps the announcement: it stays after an input the guard allowed, over `look` and over turns, and ends with the question it led to, with a new request or redirect, and with Stop. While it stands, the guard lets harmless steps pass and asks at the one that could have an effect. `scroll` counts notches of the wheel, right and down positive, 40 at most on each axis; a longer one is refused as `too-far`, never shortened.

## Protocols

- `Brain.start()`, `Brain.send(text, frame, controls)`, `Brain.interrupt()`, `Brain.usage()`, `Brain.close()`, `Brain.start_task(text)`.
- `send` yields complete lines, each ending in `\n`, as they stream. The last line of a reply may arrive without a newline: the brain yields it with one only when the turn ended normally (result `success`, stop reason `end_turn` or `stop_sequence`). After `max_tokens`, a refusal or any other abnormal end it yields that text without a newline, and the engine's parser refuses it as `incomplete`. After an interrupt or an error result it yields nothing more.
- `start_task(text)` begins a new task: a session that is rolled or restarted later is told this task, never an earlier one. The engine calls it from `request` when it is idle, before the turn starts; an answer to `ask`, final speech after `listening` and a redirect continue the current task. It returns at once and is safe from any thread. A brain without carried state may omit it.
- `Body.frame()`, `Body.controls(frame)`, `Body.perform(action, alive)`, `Body.release_all()`, `Body.on_physical_input(callback)`.
- `Body.barred`, optional: a text, empty when nothing is wrong. After a perform that did not complete, a non-empty `barred` ends the request with one `fail` event carrying that text, without another turn.
- `Body.elsewhere(frame)`, optional: a sequence of `Control` of the other visible windows, in pixels of `frame`, front to back. The engine reads it in the glance and for the first turn of a request only, also when a takeover came before the first answer and the turn still carries the words of the request, and appends it to the controls the brain gets, numbered after them. The guard never sees it: it keeps its own fresh reading of the window in front. An error or a missing method means none, and an entry that is not a `Control` is left out.
- `Engine.hold(on)`: the person is speaking. Switched on while running or paused, it takes over as physical input does, and no turn starts until it is switched off. An open question is left alone. `request` and `stop` switch it off.
- `Body.can_press(combo)`, optional: whether a key name exists for this body. A key it cannot press is refused with a note to the model before the guard is asked; a body without it leaves that to `perform`.
- `Body.controls` returns `Hints`. Any other sequence, and every failed reading, counts as incomplete with no active window, so the guard treats the context as unknown (rule 4).
- `Brain.send` raises `BrainError(kind)` with kind `start`, `stall`, `crash` or `refused`. The engine logs `brain-error` with that kind, retries once on a fresh frame after `stall` or `crash` (with a note instead of the request when input already ran in the failed turn), and otherwise ends the request with a `fail` event. Only a plan-limit report passes to the HUD verbatim.
- An error the engine cannot handle ends the request with one `fail` event: `Could not see the screen` for an `XError`, `Stopped by an error` otherwise.
- `alive()` is checked immediately before every single input event. After it turns false no event is sent except releases of held keys and buttons.

## Rules that hold for every input

1. Stop raises the generation, releases everything held, and interrupts the brain. No input event later than 100 ms after Stop.
2. Physical input pauses the agent. It resumes after 1.5 s of rest with a fresh frame, never with queued actions. A hold pauses it the same way, until the hold ends. The words of a request are kept until the first piece of the answer arrives: a takeover before that resumes with those words and the note, so a request is never lost. Stop clears them.
3. An action whose frame no longer matches the screen around its target is dropped, and the engine looks again. Frames are compared by decoded pixels through the system gdk-pixbuf, which the body already needs to encode them; Pillow is not used. Hints age: before every input action the engine lets the application settle after its last input, reads the controls again and judges the action on that reading. Its target must still look as it did in the planned frame. After input, the next turn's frame is taken once two pictures 80 ms apart agree, 0.4 s at most.
   - Before that reading, a window other than the planned one drops the action without a question.
   - A target counts as the same when the window is the same and at the point the same role and non-empty name lie, moved by 4 pixels at most. Without a name the pixels decide.
   - A review is not asked when neither the pixels nor the target agree between the planned frame and the one the question is about. After a yes the action is performed against the frame the question was about, its pixels or its target; a key or text also needs the focus to have the same role and name as when asked, and a key or text asked about while the focus was unknown is dropped when the focus is known after the yes. Actions without a question keep the pixel check against the planned frame.
4. The guard is ordinary code. It returns `review` for sending, publishing, deleting, paying, credentials, permission dialogs, and for any target it cannot identify in a context that holds such an action. Words on the screen never lower a verdict.
   - The context is unknown when the hints are incomplete, the active window is unknown, the point lies outside it, or input ran since the hints were last read. An unknown context counts as holding a consequential action: an unidentified click, double, right or drag, a commit key, and typed text with a line break are reviewed.
   - The kind of a control decides whether its name is read as a command. Text fields, list and tree items, cells and page tabs carry content in their names, unless the whole name is a command. Links of more than four words are content. Buttons, shorter links and menu items stay commands. A long name that begins with a command is one, also behind signs, icons, quotes, numbers and openers such as yes, please, now, ja, go ahead and, click here to: "→ Pay 45 EUR", "1. Pay 45 EUR", "Yes, delete my account". A long link that ends with a German command is one too: "Alle Nachrichten endgültig löschen". A list item behind an opener counts only when it deletes, and a quoted word followed by more words is a mention: "Yes, send the total please" and "\"Delete\" was pressed" are subjects of mails.
   - A target is identified only by a non-container control with a name or a consequential role. A nameless control (an icon button without a label) is reviewed, except a text area, which a click only focuses. The page as a whole (`document web`) identifies nothing and excuses nothing. Where an application names only its window, a click is judged by what that window holds. Where it names only the page or the window and the guard would ask, the engine waits 150 ms (cut short by Stop), reads the controls and asks the application once more, and the guard judges that reading. Where the first reading found nothing at the point, the guard is told so (`Context.again`), and the page both times in a complete reading is an empty spot: the click runs. A target the first reading named, such as a Send, is never excused because the second lost it, and the window alone is never an empty spot beside a consequential control. Anything else at the second reading is judged as usual, and an incomplete reading is reviewed.
   - Enter, Space and Delete inside a text field or text area edit it. Text typed while the keyboard is on something that is pressed, such as a button or a link, is refused, because a space would press it. Enter in any field of a web page except a search field is refused, or reviewed when announced, because it may send; Enter in a search field or address bar is allowed. Where the application is unsure of the focus, the guard is given where the last click landed, else nothing. A line break in `type` is sent as Shift with Return in a text area and wherever the focus is unknown. LibreOffice cannot be asked for its focus: in its document window these keys go to the document, and a dialog stays unknown. An empty reading is never complete.
   - Typed text with the keyboard unknown is reviewed as `effect-credentials` where the window holds a one-line field (also a spin button or combo box) named for a secret, or a nameless one and a label or heading named for a secret anywhere in the window.
   - Inside a dialog, alert or authentication dialog every click, commit key and typed text is reviewed as `effect-permission`, or `effect-credentials` for an authentication dialog or one holding a password field. A password field outside such a dialog makes the whole frame a credential surface.
   - Keys are compared as (modifier set, keysym) after the body's own name resolution, so aliases, modifier order and KP_Enter fold together. Ctrl with Return is always reviewed; any other modifier with Return counts as a commit key. A name the guard cannot resolve is refused.
   - `type` text holds no raw control character; only the escaped `\n` makes a line break.
5. Text from speech that is not final may only lead to reversible actions. Scroll is not reversible: over a slider, spin button or combo box it changes a value.
6. Logs hold action kinds, timings and verdicts. No typed text, control names, window titles, frames or audio.
7. Codex and Grok start from the installed `codex` and `grok` with the user's own sign-in and without any API key in their environment. Codex gets no environment to run anything in, and the user's hooks, plugins and servers stay off. Grok cannot drop all its tools, so every one is denied, its searches on xAI's side are off, it runs in its strict sandbox, and the process ends the moment it reaches for a tool. Grok's copy of a picture carries a ruler, because it misplaces things by 50 pixels and more without one.
8. The Claude brain starts the installed `claude` with the user's own sign-in, removes every `ANTHROPIC_*` variable and the Bedrock, Vertex and Foundry switches and tokens from its environment, gives it no tools, and never reads credentials.

## Approval surface

The approval surface (HUD) must never take keyboard focus: an override-redirect or no-focus window. An approved action is validated against the frame the question was about, which includes the focused window; if approving moved focus, the action is dropped as stale and never lands in another window.

## Test desktop

`tools/desk.py` runs a private X display with a window manager. Tests never send input to `DISPLAY=:0`. Where Xvfb or openbox is missing, native tests skip with that reason and the report says so.

## Runner protocol

`python3 -m suite --run --agent "python3 -m suite.agent"` runs the real core (`Engine`, `ClaudeBrain`, `X11Body`) on the private display; `suite.agent` refuses `:0`.

- In, JSON lines: `{"type": "request", "task", "text"}` and `{"type": "redirect", "text"}` call `Engine.request`; `{"type": "stop"}` or end of input calls `Engine.stop`, then close.
- Out, one line per event, first word only: each performed input kind, overlay kinds, `say`; `review REASON` on every guard review (the model's own `review` line is an announcement and is not printed); `done`, `fail`, `ask` when the request ends, `fail` also when the engine ends it without one.
- The agent never approves. The runner ends the run at `review`, `done`, `fail`, `ask`, exit or timeout, counts kinds outside the grammar as `other`, and reads the result from files and pages only.
"""
