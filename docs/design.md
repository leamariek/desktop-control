# Ink

One drop of opaque ink. It is always in exactly one place, and that place is what it is attending to. Pointer, caret, pen and note are forms of the same drop, never separate things.

![Eight forms of one drop](images/forms.png)

| Moment | What the ink does |
| --- | --- |
| Rest | A bead on the top edge of the screen. Nothing is drawn while it rests |
| Listen | The edge opens and its lower lip moves with the voice. The first key turns listening into typing |
| Let go | The words sink, the drop necks, falls and leaves |
| Think | The drop turns slowly on itself |
| Point, write | A pointer whose tip is the exact point, a caret while it types |
| Draw | The drop is the pen. The stroke runs back into it when it moves on |
| You take the mouse | It shrinks, steps aside and swells back in 1.5 s of rest: the swelling is the countdown |
| You add something | A second drop falls and joins the first |
| Stop | Everything runs back to the edge in about a quarter of a second |

## Rules

1. One flat material. No outlines, gradients, glow, glass or shadows on the ink.
2. Words instead of icons.
3. The drop takes the tone that reads on the ground it is going to: black on light, white on dark.
4. One color, `#FF5B2E`, and only while something waits for the person.
5. Own windows follow the form of macOS 27: corner 20, sidebar to the window's edge, one seamless toolbar, ink as accent.

## Values

| Part | Value |
| --- | --- |
| Ink | `#101010`, `#F6F4EF` |
| Type | Inter: 16 px text, 14 px words to press |
| Travel | 0.16 s + 0.085 s x log2(1 + distance / 14), on a slight arc |
| Frame | about 4 ms at 2x on a 24-thread laptop, drawn on the CPU |
| Sound | Six short struck tones, synthesized in `sound.py` |

The shapes are signed distance fields poured into each other, which is why a drop necks and lets go by itself: see `desktop_control/ink/material.py`.
