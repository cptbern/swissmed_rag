import io

from swissmed_rag.progress import NullProgress, Progress, fmt_time, make_progress


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def test_fmt_time():
    assert fmt_time(0) == "0:00:00" and fmt_time(3725) == "1:02:05"


def test_line_rate_eta_failed_label():
    clk = Clock()
    p = Progress(10, "fetch", stream=io.StringIO(), tty=False, clock=clk)
    clk.t = 20.0
    p.done, p.failed = 4, 1
    p.label = "Brufen"
    # 4 docs in 20 s = 0.2/s, 6 left -> ETA 30 s
    assert p.line() == "fetch 4/10 (40%) | 0.2/s | ETA 0:00:30 | elapsed 0:00:20 | failed 1 | Brufen"


def test_line_before_first_item_and_zero_total():
    p = Progress(0, "index", stream=io.StringIO(), tty=False, clock=Clock())
    assert p.line() == "index 0/0 (-) | elapsed 0:00:00"


def test_non_tty_writes_plain_lines_and_final_summary():
    out = io.StringIO()
    with Progress(2, "parse", stream=out, tty=False, log_interval=3600) as bar:
        bar.advance()
        bar.advance()
    lines = out.getvalue().splitlines()
    assert len(lines) == 1 and lines[0].startswith("parse 2/2 (100%)") and "\r" not in out.getvalue()


def test_tty_rewrites_in_place_and_heartbeats():
    import time
    out = io.StringIO()
    with Progress(5, "index", stream=out, tty=True, refresh=0.02) as bar:
        bar.set("embedding X")
        time.sleep(0.15)  # heartbeat thread redraws without any advance()
    text = out.getvalue()
    assert text.count("\r") >= 3 and text.endswith("\n") and "embedding X" in text


def test_quiet_factory():
    assert make_progress(True) is NullProgress and make_progress(False) is Progress
    with NullProgress(5, "x") as bar:
        bar.set("a")
        bar.advance(failed=True)


def test_functions_report_progress(tmp_path):
    from swissmed_rag.cli import parse_fetched
    from swissmed_rag.fetch import cache_path
    from swissmed_rag.index import index_parsed
    from swissmed_rag.manifest import Doc
    from swissmed_rag.store import connect, sync_manifest

    db = connect(tmp_path / "s.sqlite")
    sync_manifest(db, [Doc("u", None, "SmPC", "Human", "de", "de", "Brufen", "2025", "", "H", ["1"])])
    cache_path(tmp_path, "u").write_text("<body><p>Interaktionen</p><p>Text.</p></body>")
    db.execute("UPDATE docs SET status='fetched'")
    seen = []

    class Rec(NullProgress):
        def __init__(self, total, desc):
            seen.append(("start", desc, total))

        def advance(self, failed=False):
            seen.append("advance")

    parse_fetched(db, tmp_path, progress=Rec)
    index_parsed(db, lambda t: [[1.0, 0.0] for _ in t], progress=Rec)
    assert seen == [("start", "parse", 1), "advance", ("start", "index", 1), "advance"]


def test_label_is_shortened_to_terminal_width():
    clk = Clock()
    p = Progress(10, "parse", stream=io.StringIO(), tty=False, clock=clk)
    p.done, p.label = 1, "X" * 200
    clk.t = 10.0
    for width in (60, 80, 120):
        assert len(p.line(width)) <= width
    assert p.line(120).endswith("…")
    assert p.line(10) == p.line(10)  # no room: label dropped, no crash
    assert "X" not in p.line(10)
    assert p.line() .endswith("X" * 200)  # no width: unchanged
