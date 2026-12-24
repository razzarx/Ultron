"""
actions/hive.py — hands a request to the hive in core/hive.py.

The work takes a minute or more, and the voice connection waits for a tool to
return. So the hive runs in the background and says when it is done.
Auto-discovered by core/action_loader.py.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import threading

from core import hive as engine

_REPORTS_DIR = Path(__file__).resolve().parent.parent / "memory" / "drone_reports"

_lock = threading.Lock()
_running = ""            # the request being worked on
_stage = ""
_stop = threading.Event()
_last = ""               # the last report, for reading out


def _log(player, text: str) -> None:
    print(f"[Hive] {text}")
    if player:
        try:
            player.write_log(f"[Hive] {text}")
        except Exception:
            pass


def _job(request: str, player, speak) -> None:
    global _running, _stage, _last

    def progress(text: str) -> None:
        global _stage
        _stage = text
        _log(player, text)

    try:
        report = engine.run(request, progress, _stop.is_set).report()
        try:
            _REPORTS_DIR.mkdir(parents=True, exist_ok=True)
            path = _REPORTS_DIR / f"hive_{datetime.now():%Y%m%d_%H%M%S}.md"
            path.write_text(f"# {request}\n\n{report}\n", encoding="utf-8")
        except OSError as e:
            _log(player, f"could not save the report: {e}")
        _last = report
        if player:
            player.show_content("HIVE", report)
        # Only a notice. In a voice session this arrives as if the user had said
        # it, so text that came from web pages must not be part of it.
        notice = "The hive has finished. The answer is on the screen, and I can read it out."
    except engine.Cancelled:
        notice = "The hive has stopped."
    except Exception as e:
        _log(player, f"failed: {e}")
        notice = "The hive could not finish. The reason is in the log."
    finally:
        with _lock:
            _running = ""
    _log(player, notice)
    if speak:
        speak(notice)


def hive(parameters: dict, player=None, speak=None, **_) -> str:
    global _running, _stage
    action = str(parameters.get("action") or "run").strip().lower()
    request = str(parameters.get("request") or "").strip()

    if action == "result":
        return _last or "The hive has not finished anything since the app started."
    if action == "status":
        return f"Working on '{_running}': {_stage}." if _running else "The hive is idle."
    if action == "stop":
        if not _running:
            return "The hive is idle."
        _stop.set()
        return "Stopping after the current step."
    if action != "run":
        return f"Unknown hive action '{action}'. Available: run, status, result, stop."
    if not request:
        return "Say what the hive should work on."

    with _lock:
        if _running:
            return f"The hive is still working on '{_running}'. Stop it first or wait."
        _running, _stage = request, "starting"
        _stop.clear()
    threading.Thread(target=_job, args=(request, player, speak), daemon=True, name="hive").start()
    return ("The hive has started and usually needs a minute or more. There is no answer yet: "
            "say it is being worked on, and do not make up a result. It will report when it is done.")


TOOL = {
    "name": "hive",
    "description": (
        "Hands a bigger request to a team: a coordinator splits it between the user's own Hive "
        "agents (such as researcher, builder or critic), which share one memory, then merges their work into one answer. Use it "
        "for questions that need research plus comparison, planning or code, or when the user asks for "
        "the hive, Jarvis, the swarm or several agents. For one quick fact use web_search; for one long research report or a task with a time budget use background_tasks. It works in the "
        "background: 'run' returns at once, and 'result' gives the finished answer."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING",
                       "description": "run (start) | status | result (the last finished answer) | stop"},
            "request": {"type": "STRING",
                        "description": "For run: the user's full request in English, with every "
                                       "detail that matters"},
        },
        "required": ["action"],
    },
    "handler": hive,
}
