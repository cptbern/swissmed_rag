"""Progress line with heartbeat for long-running commands (fetch, parse, index).

On a terminal the line is rewritten in place and refreshed every second by a
background thread, so elapsed time keeps ticking during one slow step. When
output is not a terminal (log file, pipe) a plain line is written every
`log_interval` seconds instead. `quiet` disables all of it.
"""
import shutil
import sys
import threading
import time


def fmt_time(seconds):
    s = int(max(0, seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


class Progress:
    def __init__(self, total, desc, stream=None, tty=None, refresh=1.0, log_interval=30.0, clock=time.monotonic):
        self.total, self.desc = total, desc
        self.stream = stream or sys.stderr
        self.tty = self.stream.isatty() if tty is None else tty
        self.refresh, self.log_interval, self.clock = refresh, log_interval, clock
        self.done = self.failed = 0
        self.label = ""
        self.start = self.last_log = clock()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._width = 0

    def line(self, width=None):
        """Status text; with `width`, the label is shortened so the line fits one terminal row."""
        elapsed = self.clock() - self.start
        pct = f"{100 * self.done // self.total}%" if self.total else "-"
        parts = [f"{self.desc} {self.done}/{self.total} ({pct})"]
        if self.done and elapsed > 0:
            rate = self.done / elapsed
            parts.append(f"{rate:.1f}/s" if rate >= 0.1 else f"{rate * 60:.1f}/min")
            if self.total > self.done:
                parts.append(f"ETA {fmt_time((self.total - self.done) / rate)}")
        parts.append(f"elapsed {fmt_time(elapsed)}")
        if self.failed:
            parts.append(f"failed {self.failed}")
        text = " | ".join(parts)
        if self.label:
            room = (width - len(text) - 3) if width else None
            if room is None:
                text += " | " + self.label
            elif room >= 4:
                label = self.label if len(self.label) <= room else self.label[: room - 1] + "…"
                text += " | " + label
        return text

    def _write(self, final=False):
        if self.tty:
            text = self.line(shutil.get_terminal_size((100, 20)).columns - 1)
        else:
            text = self.line()
        if self.tty:
            self.stream.write("\r" + text.ljust(self._width))
            self._width = len(text)
            if final:
                self.stream.write("\n")
        else:
            self.stream.write(text + "\n")
        self.stream.flush()

    def _loop(self):
        interval = self.refresh if self.tty else self.log_interval
        while not self._stop.wait(interval):
            with self._lock:
                self._write()

    def __enter__(self):
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()
        with self._lock:
            self._write(final=True)

    def set(self, label):
        """Heartbeat label: what is being worked on right now."""
        with self._lock:
            self.label = label

    def advance(self, failed=False):
        with self._lock:
            self.done += 1
            self.failed += failed


class NullProgress:
    """Same interface, does nothing (--quiet, tests, library use)."""

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def set(self, label):
        pass

    def advance(self, failed=False):
        pass


def make_progress(quiet):
    """Factory used by the CLI: make_progress(quiet)(total, desc) -> context manager."""
    return NullProgress if quiet else Progress
