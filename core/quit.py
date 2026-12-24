"""
core/quit.py — making sure Ultron can always be closed.

Closing the window used to end the interface and then wait for every worker
thread, so one stuck camera read or network call kept the program alive with
nothing left to click. Three things prevent that now:

  * force_exit_after(): once quitting starts, the process ends within seconds
    whatever the other threads are doing.
  * allow_ctrl_c(): Ctrl+C in the terminal ends the process at once. Python's
    own handler has to wait for the interface thread, which is no use when that
    thread is the one that is stuck.
  * FreezeWatch: a window that has stopped responding cannot receive a key
    press at all, so it closes itself and leaves a record of where it was stuck.
"""

from __future__ import annotations

import faulthandler
import os
import signal
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

FREEZE_LOG = Path(__file__).resolve().parent.parent / "logs" / "freeze.log"


def exit_now(code: int = 0) -> None:
    """End the process without waiting for any other thread."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    os._exit(code)


def force_exit_after(seconds: float) -> None:
    timer = threading.Timer(seconds, exit_now)
    timer.daemon = True
    timer.start()


def allow_ctrl_c() -> None:
    signal.signal(signal.SIGINT, signal.SIG_DFL)


class FreezeWatch:
    """Closes the program when the interface thread stops calling beat().

    It counts its own one-second ticks instead of reading a clock, so a laptop
    waking from sleep does not look like an hour-long freeze."""

    def __init__(self, limit: int = 30, tick: float = 1.0,
                 log: Path = FREEZE_LOG, on_freeze=None):
        self._limit = limit
        self._tick = tick
        self._log = log
        self._on_freeze = on_freeze or (lambda: exit_now(1))
        self._missed = 0
        self._thread: threading.Thread | None = None

    def beat(self) -> None:
        """Called by a timer on the interface thread. The first call starts the
        watch, so a slow start-up is never mistaken for a freeze."""
        self._missed = 0
        if self._thread is None:
            self._thread = threading.Thread(target=self._watch, daemon=True,
                                            name="freeze-watch")
            self._thread.start()

    def _watch(self) -> None:
        while self._missed < self._limit:
            time.sleep(self._tick)
            self._missed += 1
        self._record()
        self._on_freeze()

    def _record(self) -> None:
        try:
            self._log.parent.mkdir(parents=True, exist_ok=True)
            with open(self._log, "a", encoding="utf-8") as f:
                f.write(f"\n=== {datetime.now():%Y-%m-%d %H:%M:%S} window stopped responding ===\n")
                f.flush()
                faulthandler.dump_traceback(file=f, all_threads=True)
            print(f"[Ultron] The window stopped responding, so Ultron closed "
                  f"itself. Details: {self._log}")
        except Exception:
            pass
