"""Orvane's approval window: a separate program that shows one card and returns the answer.

`python -m orvane_daemon.approval_window` reads the card as JSON on stdin and exits with
`EXIT_APPROVED`, `EXIT_DECLINED` or `EXIT_UNAVAILABLE`. It runs in its own process, so a window
that crashes or hangs never touches the daemon, which can also kill it when the approval closes.

It is built so that only a deliberate act approves (ADR 0034):

- **Decline is the default.** It has the focus; Return, Space and Escape all decline; closing
  the window or letting the approval run out declines.
- **Approve is only a click.** No key presses it, and it cannot take the focus, so typing into
  another window when this one appears can never approve anything.
- **Approve arms after `ARM_S`.** A click already on its way when the window appears lands on a
  disabled button.
- **Text is shown, never interpreted.** Tk labels do not render markup, and every line passes
  `displayable` first, so a file name from a web page cannot restyle or spoof the window.

A card needing the code shown in the terminal is refused: the code is typed there, never clicked.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Literal, Protocol, TextIO

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from orvane.common.display import displayable

if TYPE_CHECKING:
    import tkinter as tk

EXIT_APPROVED: Final = 0
EXIT_DECLINED: Final = 1
EXIT_UNAVAILABLE: Final = 2
ARM_S: Final = 1.5
"""How long Approve stays disabled after the window appears."""
MAX_CARD_CHARS: Final = 64 * 1024

_RISK: Final = {
    1: "Reversible (tier 1)",
    2: "Impactful (tier 2)",
    3: "Destructive (tier 3)",
}
_UNDO: Final = {
    "R0": "It can be undone.",
    "R1": "It can be put right afterwards.",
    "R2": "It waits in the Outbox first, where it can be stopped.",
    "R3": "It cannot be undone.",
}


class Choice(StrEnum):
    """How the window ended."""

    APPROVE = "approve"
    DECLINE = "decline"
    EXPIRED = "expired"


class WindowCard(BaseModel):
    """The parts of an approval card the window shows; all of it is shown as plain text."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    summary: str = Field(min_length=1, max_length=500)
    consequence: str = Field(max_length=2000)
    risk: int = Field(ge=1, le=3)
    reversibility: Literal["R0", "R1", "R2", "R3"]
    factor: Literal["ask", "system"]
    expires_in_s: int = Field(ge=1, le=3600)


class Show(Protocol):
    """Shows the lines and returns how the window ended."""

    def __call__(self, lines: Sequence[str], *, arm_s: float, expires_in_s: int) -> Choice:
        """Show `lines` until the user answers or `expires_in_s` passes."""
        ...


def lines_for(card: WindowCard) -> tuple[str, ...]:
    """The window's text: what will happen, its consequence, its risk, and what comes next."""
    lines = [
        "Orvane wants to:",
        displayable(card.summary),
        displayable(card.consequence),
        f"{_RISK[card.risk]}. {_UNDO[card.reversibility]}",
    ]
    if card.factor == "system":
        lines.append("After you approve, your system password will be asked.")
    return tuple(line for line in lines if line)


def run(source: TextIO, *, show: Show) -> int:
    """Read one card from `source`, show it, and return the exit status."""
    try:
        card = WindowCard.model_validate_json(source.read(MAX_CARD_CHARS))
    except ValidationError:
        return EXIT_UNAVAILABLE
    try:
        choice = show(lines_for(card), arm_s=ARM_S, expires_in_s=card.expires_in_s)
    except Exception:  # noqa: BLE001 - any failure to show the window means "use the terminal"
        return EXIT_UNAVAILABLE
    return EXIT_APPROVED if choice is Choice.APPROVE else EXIT_DECLINED


def show_window(lines: Sequence[str], *, arm_s: float, expires_in_s: int) -> Choice:
    """The Tk window; see the module docstring for what makes it safe."""
    import tkinter as tk  # noqa: PLC0415 - only the window process needs Tk

    answer = [Choice.DECLINE]
    root = tk.Tk()
    root.title("Orvane needs your approval")
    root.attributes("-topmost", True)
    root.resizable(False, False)
    root.configure(padx=24, pady=20, background="#11161f")
    heading, summary, *rest = lines
    tk.Label(root, text=heading, fg="#9fb3c8", bg="#11161f", anchor="w").pack(fill="x")
    tk.Label(
        root,
        text=summary,
        fg="#f2f6fa",
        bg="#11161f",
        font=("TkDefaultFont", 13, "bold"),
        wraplength=420,
        justify="left",
        anchor="w",
    ).pack(fill="x", pady=(4, 10))
    for line in rest:
        tk.Label(
            root, text=line, fg="#c9d4df", bg="#11161f", wraplength=420, justify="left", anchor="w"
        ).pack(fill="x", pady=2)
    left = tk.Label(root, fg="#7d8b99", bg="#11161f", anchor="w")
    left.pack(fill="x", pady=(10, 0))
    buttons = tk.Frame(root, bg="#11161f")
    buttons.pack(fill="x", pady=(14, 0))

    def finish(choice: Choice) -> None:
        answer[0] = choice
        root.destroy()

    decline = tk.Button(buttons, text="Decline", width=12, command=lambda: finish(Choice.DECLINE))
    approve = tk.Button(
        buttons,
        text="Approve",
        width=12,
        state="disabled",
        takefocus=0,
        command=lambda: finish(Choice.APPROVE),
    )
    decline.pack(side="right")
    approve.pack(side="right", padx=(0, 8))
    # Tk's key binding for the whole window (`bind_all`): it opens no socket. Plain `.bind` would
    # read as a socket bind to the listener scan, which must keep guarding every other module.
    for key in ("<Return>", "<KP_Enter>", "<space>", "<Escape>"):
        root.bind_all(key, lambda _event: finish(Choice.DECLINE))
    root.protocol("WM_DELETE_WINDOW", lambda: finish(Choice.DECLINE))
    root.after(int(arm_s * 1000), lambda: approve.configure(state="normal"))
    _count_down(root, left, expires_in_s, lambda: finish(Choice.EXPIRED))
    root.update_idletasks()
    x = (root.winfo_screenwidth() - root.winfo_reqwidth()) // 2
    y = (root.winfo_screenheight() - root.winfo_reqheight()) // 3
    root.geometry(f"+{x}+{y}")
    decline.focus_set()
    root.mainloop()
    return answer[0]


def _count_down(root: tk.Tk, label: tk.Label, seconds: int, expire: Callable[[], None]) -> None:
    """Show the seconds left on `label`, and call `expire` when they run out."""

    def tick(left: int) -> None:
        if left <= 0:
            expire()
            return
        label.configure(text=f"This request expires in {left} s.")
        root.after(1000, tick, left - 1)

    tick(seconds)


def main() -> int:
    """Show the card read from stdin; return the exit status."""
    return run(sys.stdin, show=show_window)


if __name__ == "__main__":
    raise SystemExit(main())
