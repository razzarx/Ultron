"""window_control — move and arrange other apps' windows by the app's name.

The idea and the action names come from Mark 58 by FatihMakes (CC BY-NC 4.0);
this version is written for macOS. It works through System Events, so macOS asks
once for the Accessibility permission. Names reach the scripts as arguments,
never as part of the script text, so nothing in a name can run.
"""
from __future__ import annotations

import os
import platform
import subprocess
from dataclasses import dataclass

from core import outcome

_ACTIONS = ("list", "focus", "minimize", "maximize", "restore", "snap_left", "snap_right",
            "move_to_monitor")
_TIMEOUT = 20
_TOLERANCE = 25     # points: apps round sizes, and some keep a minimum size

_LIST = """
on run
    set sep to character id 9
    set out to ""
    tell application "System Events"
        repeat with p in (every application process whose background only is false)
            set head to ((unix id of p) as text) & sep & (name of p) & sep & ((frontmost of p) as text)
            try
                repeat with i from 1 to (count of windows of p)
                    set w to window i of p
                    set {x, y} to position of w
                    set {ww, hh} to size of w
                    set mini to false
                    try
                        set mini to value of attribute "AXMinimized" of w
                    end try
                    set out to out & head & sep & i & sep & x & sep & y & sep & ww & sep & hh & sep & mini & sep & (name of w) & linefeed
                end repeat
            end try
        end repeat
    end tell
    return out
end run
"""

_ACT = """
on run argv
    set {pidText, indexText, act, xText, yText, wText, hText} to argv
    set i to indexText as integer
    tell application "System Events"
        set p to first application process whose unix id is (pidText as integer)
        set w to window i of p
        try
            if value of attribute "AXFullScreen" of w then return "fullscreen"
        end try
        if act is "minimize" then
            set value of attribute "AXMinimized" of w to true
            delay 0.4
            return "minimized=" & (value of attribute "AXMinimized" of w)
        end if
        if value of attribute "AXMinimized" of w then
            set value of attribute "AXMinimized" of w to false
            delay 0.5
            set w to window 1 of p
        end if
        if act is "place" then
            set position of w to {xText as integer, yText as integer}
            set size of w to {wText as integer, hText as integer}
            set position of w to {xText as integer, yText as integer}
            delay 0.2
        end if
        set {x, y} to position of w
        set {ww, hh} to size of w
        try
            perform action "AXRaise" of w
        end try
        set frontmost of p to true
        delay 0.1
        return ("" & x & "," & y & "," & ww & "," & hh & "," & (frontmost of p))
    end tell
end run
"""


@dataclass(frozen=True)
class Window:
    pid: int
    app: str
    front: bool
    index: int
    rect: tuple[int, int, int, int]      # x, y, width, height
    minimized: bool
    title: str


class CannotControl(RuntimeError):
    """The system refused or could not carry out the request."""


# Where a window was before it was moved, so "restore" can put it back.
_before: dict[tuple[int, str], tuple[int, int, int, int]] = {}


def _osascript(script: str, *args) -> str:
    try:
        done = subprocess.run(["osascript", "-", *map(str, args)], input=script,
                              capture_output=True, text=True, timeout=_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise CannotControl("macOS did not answer in time") from None
    if done.returncode == 0:
        return done.stdout.strip("\n")
    error = done.stderr.strip()
    if any(code in error for code in ("-1719", "-25211", "-1743", "assistive")):
        raise CannotControl(
            "macOS does not allow it yet: in System Settings, Privacy & Security, turn on "
            "Accessibility (and Automation, System Events) for the app Ultron was started from, "
            "usually Terminal, then start Ultron again")
    raise CannotControl(error[-200:] or "macOS refused the request")


def _windows() -> list[Window]:
    """Every window of every visible app except Ultron itself, front app first."""
    out = []
    for line in _osascript(_LIST).splitlines():
        parts = line.split("\t", 9)
        if len(parts) != 10:
            continue
        try:
            pid, index, *rect = (int(parts[i]) for i in (0, 3, 4, 5, 6, 7))
        except ValueError:
            continue
        if pid != os.getpid():
            out.append(Window(pid, parts[1], parts[2] == "true", index, tuple(rect),
                              parts[8] == "true", parts[9]))
    return sorted(out, key=lambda w: not w.front)


def _screens() -> list[tuple[int, int, int, int]]:
    """The usable area of each display, left to right."""
    from PyQt6.QtGui import QGuiApplication

    areas = [s.availableGeometry() for s in QGuiApplication.screens()]
    return sorted((a.x(), a.y(), a.width(), a.height()) for a in areas)


def match_app(name: str, apps: list[str]) -> list[str]:
    """The apps `name` can mean: an exact name, else a start, else any part."""
    want = " ".join(name.casefold().split())
    for test in (lambda a: a == want, lambda a: a.startswith(want), lambda a: want in a):
        found = [a for a in apps if test(a.casefold())]
        if found:
            return found
    return []


def screen_of(rect, screens) -> int:
    """The display that holds the largest part of the window."""
    x, y, w, h = rect

    def overlap(s):
        return (max(0, min(x + w, s[0] + s[2]) - max(x, s[0]))
                * max(0, min(y + h, s[1] + s[3]) - max(y, s[1])))
    return max(range(len(screens)), key=lambda i: overlap(screens[i]))


def target_rect(action: str, rect, screens, monitor: str = "next") -> tuple[int, int, int, int]:
    """Where the window should go. ValueError when there is no such display."""
    here = screen_of(rect, screens)
    sx, sy, sw, sh = screens[here]
    if action == "maximize":
        return sx, sy, sw, sh
    if action == "snap_left":
        return sx, sy, sw // 2, sh
    if action == "snap_right":
        return sx + sw // 2, sy, sw - sw // 2, sh

    if len(screens) < 2:
        raise ValueError("only one display is connected")
    want = monitor.strip().lower() or "next"
    if want in ("next", "previous"):
        there = (here + (1 if want == "next" else -1)) % len(screens)
    elif want.isdigit() and 1 <= int(want) <= len(screens):
        there = int(want) - 1
    else:
        raise ValueError(f"there is no display '{monitor}'; {len(screens)} are connected")
    tx, ty, tw, th = screens[there]
    w, h = min(rect[2], tw), min(rect[3], th)
    # Same place relative to the display, kept fully inside it.
    x = min(max(tx + rect[0] - sx, tx), tx + tw - w)
    y = min(max(ty + rect[1] - sy, ty), ty + th - h)
    return x, y, w, h


def window_control(parameters: dict, player=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "").strip().lower()
    if action not in _ACTIONS:
        return outcome.failed("window_control", f"unknown action '{action}'")
    if platform.system() != "Darwin":
        return outcome.failed("window_control", "controlling windows by name works only on a Mac")
    try:
        return _run(action, str(p.get("app") or "").strip(), str(p.get("title") or "").strip(),
                    str(p.get("monitor") or ""))
    except (CannotControl, ValueError) as e:
        return outcome.failed("window_control", str(e), requested=action)


def _run(action: str, app: str, title: str, monitor: str) -> str:
    windows = _windows()
    if action == "list":
        rows = [f"{w.app}: {w.title or '(no title)'}{' (minimized)' if w.minimized else ''}"
                for w in windows]
        # A title is whatever the web page or document calls itself.
        return outcome.untrusted("windows", "\n".join(rows)) if rows else "No windows are open."

    if app:
        names = match_app(app, sorted({w.app for w in windows}))
        if not names:
            return outcome.failed("window_control", f"no open window belongs to '{app}'")
        if len(names) > 1:
            return outcome.ask("window_control", f"which app: {', '.join(names)}?")
        windows = [w for w in windows if w.app == names[0]]
    if title:
        windows = [w for w in windows if title.casefold() in w.title.casefold()]
    if not windows:
        return outcome.failed("window_control", "no window matches that")
    # Minimized windows matter only when they are asked for by name.
    win = next((w for w in windows if not w.minimized), windows[0])

    rect, key = win.rect, (win.pid, win.title)
    act = {"minimize": "minimize", "focus": "show", "restore": "show"}.get(action, "place")
    if act == "place":
        rect = target_rect(action, win.rect, _screens(), monitor)
    elif action == "restore" and key in _before:
        act, rect = "place", _before[key]

    answer = _osascript(_ACT, win.pid, win.index, act, *rect)
    facts = {"requested": action, "app": win.app}
    if answer == "fullscreen":
        return outcome.failed("window_control", "that window is in full screen; leave full screen first",
                              **facts)
    if act == "minimize":
        return (outcome.done("window_control", **facts) if answer == "minimized=true"
                else outcome.unverified("window_control", "the window did not report minimizing", **facts))

    *numbers, front = answer.split(",")
    if act == "place":
        if action == "restore":
            _before.pop(key, None)
        else:
            _before.setdefault(key, win.rect)
        if any(abs(int(got) - want) > _TOLERANCE for got, want in zip(numbers, rect)):
            return outcome.unverified("window_control", "the app chose a different size or place", **facts)
    elif front != "true":
        return outcome.unverified("window_control", "the app did not come to the front", **facts)
    return outcome.done("window_control", **facts)


TOOL = {
    "name": "window_control",
    "description": (
        "Another app's WINDOW, by the app's name: list (what is open), focus (bring to the "
        "front), minimize, maximize (fill the screen, not full screen), restore (undo that), "
        "snap_left / snap_right (half the screen), move_to_monitor (monitor: next, previous or a "
        "number, left to right). Use this, not keyboard shortcuts, for any window request that "
        "names an app. Leave 'app' out for the window in front. Opening an app is open_app. "
        "'done' was checked on screen; 'failed' means it did not happen, so say so."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": list(_ACTIONS)},
            "app": {"type": "STRING", "description": "The app, as the user named it"},
            "title": {"type": "STRING", "description": "Part of the window's title, when the app has several"},
            "monitor": {"type": "STRING", "description": "For move_to_monitor: next | previous | 1, 2, 3"},
        },
        "required": ["action"],
    },
    "handler": window_control,
}
