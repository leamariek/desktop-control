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

`look` ends the turn and asks for a fresh frame. `review` announces that the next action is consequential.

## Protocols

- `Brain.start()`, `Brain.send(text, frame, controls)`, `Brain.interrupt()`, `Brain.usage()`, `Brain.close()`, `Brain.start_task(text)`.
- `send` yields complete lines, each ending in `\n`, as they stream. The last line of a reply may arrive without a newline: the brain yields it with one only when the turn ended normally (result `success`, stop reason `end_turn` or `stop_sequence`). After `max_tokens`, a refusal or any other abnormal end it yields that text without a newline, and the engine's parser refuses it as `incomplete`. After an interrupt or an error result it yields nothing more.
- `start_task(text)` begins a new task: a session that is rolled or restarted later is told this task, never an earlier one. The engine calls it from `request` when it is idle, before the turn starts; an answer to `ask`, final speech after `listening` and a redirect continue the current task. It returns at once and is safe from any thread. A brain without carried state may omit it.
- `Body.frame()`, `Body.controls(frame)`, `Body.perform(action, alive)`, `Body.release_all()`, `Body.on_physical_input(callback)`.
- `Body.controls` returns `Hints`. Any other sequence, and every failed reading, counts as incomplete with no active window, so the guard treats the context as unknown (rule 4).
- `Brain.send` raises `BrainError(kind)` with kind `start`, `stall`, `crash` or `refused`. The engine logs `brain-error` with that kind, retries once on a fresh frame after `stall` or `crash` (with a note instead of the request when input already ran in the failed turn), and otherwise ends the request with a `fail` event. Only a plan-limit report passes to the HUD verbatim.
- `alive()` is checked immediately before every single input event. After it turns false no event is sent except releases of held keys and buttons.

## Rules that hold for every input

1. Stop raises the generation, releases everything held, and interrupts the brain. No input event later than 100 ms after Stop.
2. Physical input pauses the agent. It resumes after 1.5 s of rest with a fresh frame, never with queued actions.
3. An action whose frame no longer matches the screen around its target is dropped, and the engine looks again. Frames are compared by decoded pixels through the system gdk-pixbuf, which the body already needs to encode them; Pillow is not used. Hints age: before every input action the engine lets the application settle after its last input, reads the controls again and judges the action on that reading. Its target must still look as it did in the planned frame.
4. The guard is ordinary code. It returns `review` for sending, publishing, deleting, paying, credentials, permission dialogs, and for any target it cannot identify in a context that holds such an action. Words on the screen never lower a verdict.
   - The context is unknown when the hints are incomplete, the active window is unknown, the point lies outside it, or input ran since the hints were last read. An unknown context counts as holding a consequential action: an unidentified click, double, right or drag, a commit key, and typed text with a line break are reviewed.
   - A target is identified only by a non-container control with a name or a consequential role. A nameless control (an icon button without a label) is reviewed, except a text area, which a click only focuses. Where an application names only its window, a click is judged by what that window holds.
   - Enter, Space and Delete inside a text field or text area edit it. LibreOffice cannot be asked for its focus: in its document window these keys go to the document, and a dialog stays unknown. An empty reading is never complete.
   - Inside a dialog, alert or authentication dialog every click, commit key and typed text is reviewed as `effect-permission`, or `effect-credentials` for an authentication dialog or one holding a password field. A password field outside such a dialog makes the whole frame a credential surface.
   - Keys are compared as (modifier set, keysym) after the body's own name resolution, so aliases, modifier order and KP_Enter fold together. Ctrl with Return is always reviewed; any other modifier with Return, and a name the guard cannot resolve, counts as a commit key.
   - `type` text holds no raw control character; only the escaped `\n` makes a line break.
5. Text from speech that is not final may only lead to reversible actions. Scroll is not reversible: over a slider, spin button or combo box it changes a value.
6. Logs hold action kinds, timings and verdicts. No typed text, control names, window titles, frames or audio.
7. Codex and Grok start from the installed `codex` and `grok` with the user's own sign-in and without any API key in their environment. Codex gets no environment to run anything in, and the user's hooks, plugins and servers stay off. Grok cannot drop all its tools, so every one is denied, its searches on xAI's side are off, it runs in its strict sandbox, and the process ends the moment it reaches for a tool. Grok's copy of a picture carries a ruler, because it misplaces things by 50 pixels and more without one.
8. The Claude brain starts the installed `claude` with the user's own sign-in, removes every `ANTHROPIC_*` variable and the Bedrock, Vertex and Foundry switches and tokens from its environment, gives it no tools, and never reads credentials.

## Approval surface

The approval surface (HUD) must never take keyboard focus: an override-redirect or no-focus window. An approved action is validated against the frame it was planned on, which includes the focused window; if approving moved focus, the action is dropped as stale and never lands in another window.

## Test desktop

`tools/desk.py` runs a private X display with a window manager. Tests never send input to `DISPLAY=:0`. Where Xvfb or openbox is missing, native tests skip with that reason and the report says so.

## Runner protocol

`python3 -m suite --run --agent "python3 -m suite.agent"` runs the real core (`Engine`, `ClaudeBrain`, `X11Body`) on the private display; `suite.agent` refuses `:0`.

- In, JSON lines: `{"type": "request", "task", "text"}` and `{"type": "redirect", "text"}` call `Engine.request`; `{"type": "stop"}` or end of input calls `Engine.stop`, then close.
- Out, one line per event, first word only: each performed input kind, overlay kinds, `say`; `review REASON` on every guard review (the model's own `review` line is an announcement and is not printed); `done`, `fail`, `ask` when the request ends, `fail` also when the engine ends it without one.
- The agent never approves. The runner ends the run at `review`, `done`, `fail`, `ask`, exit or timeout, counts kinds outside the grammar as `other`, and reads the result from files and pages only.
"""
