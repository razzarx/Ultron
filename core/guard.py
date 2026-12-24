"""
core/guard.py — which tool calls need a human before they run.

core/confirm.py is the gate; this file says what has to pass through it. The
rule: anything that executes a command or a piece of code on this computer is
shown to the user in full and waits for a click. The assistant reads web pages,
screens and files written by strangers, so a request to run something is not
proof that the user asked for it.

The check lives in the action registry, the one place every tool call passes,
rather than in each action. Two actions gate themselves instead, because what
will run is only known once they are already working: desktop_control (its code
is generated inside) and macro_protocol (a saved macro may hold a command).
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

    return None
