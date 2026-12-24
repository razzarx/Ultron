"""
core/guard.py — which tool calls need a human before they run.

core/confirm.py is the gate; this file says what has to pass through it. The
rule: anything that executes a command or a piece of code on this computer is
shown to the user in full and waits for a click. The assistant reads web pages,
screens and files written by strangers, so a request to run something is not
proof that the user asked for it.

The same goes for anything that switches the camera on, or locks the screen or
puts it to sleep: it waits for a click, so none of it can start by itself.

The check lives in the action registry, the one place every tool call passes,
rather than in each action. Two actions gate themselves instead, because what
will run is only known once they are already working: desktop_control (its code
is generated inside) and macro_protocol (a saved macro may hold a command).
computer_settings also gates its own actions, since it accepts free text. The
webcam view is not in the registry, so main.py asks for it with CAMERA_LOOK.
"""

from __future__ import annotations

from typing import Optional

# Tools that press keys and move the mouse. They must not run while a
# confirmation is on screen, or the model could click CONFIRM for itself.
INPUT_TOOLS = frozenset({"computer_control", "ghost_pilot"})

# Actions that only read. Everything else, including an action name this file
# has never heard of, is treated as running code.
_EVOLUTION_READS = {"list", "all", "status", "catalog", "inspect", "read", "view", "source"}
_CODE_HELPER_SAFE = {"write", "edit", "explain", "optimize", "screen_debug"}

_LOCK_WORDS = {"lock", "lockdown", "lock_screen", "lock_pc"}
_LOCKING_PROTOCOLS = {"lockdown", "stealth", "night", "sleep"}
_SENTRY_SAFE = {"", "deactivate", "disarm", "stop", "disable", "status", "check",
                "info", "gallery", "snapshots", "logs", "breaches"}
_GESTURE_SAFE = {"stop", "disable", "off", "halt", "kill", "status", "telemetry", "info"}

CAMERA_LOOK = ("Turn on the camera?",
               "Ultron takes one picture and shows the live camera view while it "
               "answers. The picture is sent to the AI service you use.")

_SENTRY_WATCH = ("The camera stays on and watches for movement until you tell Ultron "
                 "to stop. When something moves it saves a photo, speaks a warning "
                 "and, if Telegram is connected, sends the photo there.")


def _text(value) -> str:
    return str(value or "").strip()


def needs_confirmation(name: str, parameters: dict | None) -> Optional[tuple[str, str]]:
    """(title, full detail) when this call must be confirmed, otherwise None."""
    p = parameters or {}
    action = _text(p.get("action")).lower()

    if name == "system_command":
        command = _text(p.get("command"))
        return ("Run this command on your computer?", command) if command else None

    if name == "self_evolution":
        if action in _EVOLUTION_READS:
            return None
        tool = _text(p.get("tool_name") or p.get("name")) or "custom_tool"
        if action in ("test", "run", "execute"):
            return f"Run the tool '{tool}'?", f"Arguments: {p.get('test_args') or 'default'}"
        return (f"Install and run new code as '{tool}'?",
                _text(p.get("code")) or "No code supplied: a placeholder tool will be created.")

    if name == "file_processor":
        if action not in ("run", "test"):
            return None
        return ("Run this file on your computer?", _text(p.get("file_path")) or "No file named")

    if name == "code_helper":
        if action in _CODE_HELPER_SAFE:
            return None
        # "auto" decides for itself and may decide to run, so it is gated too.
        detail = [f"Action: {action or 'auto'}"]
        for label, key in (("File", "file_path"), ("Arguments", "args"),
                           ("Request", "description"), ("Save to", "output_path"),
                           ("Code", "code")):
            if _text(p.get(key)):
                detail.append(f"{label}: {_text(p.get(key))}")
        return "Let the assistant run code?", "\n".join(detail)

    if name == "dev_agent":
        return ("Build and run a new project?",
                "This installs packages and runs code the assistant writes.\n"
                f"Request: {_text(p.get('description'))}")

    if name == "sentry_protocol" and action not in _SENTRY_SAFE:
        if "lock" in action:
            return "Lock the screen and turn on the camera watch?", _SENTRY_WATCH
        return "Turn on the camera watch?", _SENTRY_WATCH

    if name == "gesture_control" and action not in _GESTURE_SAFE:
        return ("Turn on hand gestures?",
                "The camera stays on and follows your hand until you tell Ultron to stop.")

    if name == "macro_protocol" and action in ("", "run", "execute", "start", "activate"):
        protocol = _text(p.get("protocol_name") or p.get("name")).lower()
        protocol = protocol.replace("protocol", "").strip()
        if protocol in _LOCKING_PROTOCOLS:
            detail = "This mutes the sound and locks the screen where the system allows it."
            if protocol in ("lockdown", "stealth"):
                detail += "\n" + _SENTRY_WATCH
            else:
                detail += "\nIt also clears temporary files and empties the trash."
            return f"Run the '{protocol}' protocol?", detail

    if name == "iot_overlord" and action in ("lockdown", "lock", "red_alert"):
        return "Lock the screen?", "Turns the smart lights red and locks this computer."

    if name == "system_utility" and action in _LOCK_WORDS | {"sleep", "suspend"}:
        if action in _LOCK_WORDS:
            return "Lock the screen?", "Locks this computer or turns its display off."
        return "Put this computer to sleep?", "Ultron stops listening until you wake it."

    if name == "omni_telepathy" and action in ("control", "remote", "pc_control", "pc", "lock",
                                               "mute", "media"):
        command = _text(p.get("command") or p.get("text") or action).lower()
        if command in _LOCK_WORDS:
            return "Lock the screen?", "Locks this computer."

    return None
