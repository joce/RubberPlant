"""Offline unit tests for NDJSON framing, timeouts, crash respawn, and worker pools."""

from __future__ import annotations

import base64
import json
import sys
import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from rubberplant_ai.bridge import (
    BatchResponse,
    BridgeError,
    CliWorker,
    CliWorkerPool,
    ProtocolError,
    ViewerWorker,
    ViewerWorkerPool,
    WorkerCrashedError,
    WorkerTimeoutError,
    default_cli_workers,
)


def _write_mock_script(tmp_path: Path, body: str) -> list[str]:
    script = tmp_path / "mock_worker.py"
    script.write_text(textwrap.dedent(body), encoding="utf-8", newline="\n")
    return [sys.executable, "-u", str(script)]


def test_batch_response_json_stdout() -> None:
    resp = BatchResponse(exit_code=0, stdout='{"a": 1}\n', stderr="")
    assert resp.ok is True
    assert resp.json_stdout() == {"a": 1}

    bad_json = BatchResponse(exit_code=0, stdout="not json", stderr="")
    with pytest.raises(ProtocolError):
        bad_json.json_stdout()

    non_obj = BatchResponse(exit_code=0, stdout="[1, 2]", stderr="")
    with pytest.raises(ProtocolError):
        non_obj.json_stdout()


def test_cli_ndjson_framing_utf8_and_nonzero_exit_preserves_pid(tmp_path: Path) -> None:
    cmd = _write_mock_script(
        tmp_path,
        """
        import json, os, sys
        for raw in sys.stdin.buffer:
            req = json.loads(raw.decode("utf-8"))
            if req["cmd"] == "quit":
                sys.stdout.buffer.write(b'{"exit":0,"stdout":"","stderr":""}\\n')
                sys.stdout.buffer.flush()
                break
            if "RP0206" in req.get("source", ""):
                resp = {"exit": 1, "stdout": "", "stderr": "<inline>: error RP0206: limit\\n"}
            else:
                resp = {"exit": 0, "stdout": f"{os.getpid()}:{req['source']}", "stderr": ""}
            sys.stdout.buffer.write((json.dumps(resp, ensure_ascii=False) + "\\n").encode("utf-8"))
            sys.stdout.buffer.flush()
        """,
    )

    with CliWorker(cmd, append_batch_args=False) as worker:
        r1 = worker.check(source='a\\b "c" \u03c0')
        assert r1.ok
        pid1 = worker.pid
        assert pid1 is not None
        child_pid1, echoed = r1.stdout.split(":", 1)
        assert echoed == 'a\\b "c" \u03c0'

        # exit=1 does NOT kill or respawn the worker
        r2 = worker.stats(source="RP0206")
        assert r2.exit_code == 1
        assert "RP0206" in r2.stderr
        assert worker.pid == pid1

        r3 = worker.check(source="ok")
        assert r3.ok
        assert worker.pid == pid1
        assert r3.stdout == f"{child_pid1}:ok"

        # NaN and unpaired surrogates are rejected client-side before writing
        with pytest.raises(ProtocolError):
            worker.request({"cmd": "check", "source": "x", "bad": float("nan")})
        with pytest.raises(ProtocolError):
            worker.check(source="\ud800")


def test_worker_timeout_kills_immediately_and_lazy_respawns(tmp_path: Path) -> None:
    cmd = _write_mock_script(
        tmp_path,
        """
        import json, os, sys, time
        for raw in sys.stdin.buffer:
            req = json.loads(raw.decode("utf-8"))
            if req["cmd"] == "quit":
                sys.stdout.buffer.write(b'{"exit":0,"stdout":"","stderr":""}\\n')
                sys.stdout.buffer.flush()
                break
            if req.get("source") == "hang":
                sys.stderr.buffer.write(b"about to stall\\n")
                sys.stderr.buffer.flush()
                time.sleep(5.0)
            resp = {"exit": 0, "stdout": str(os.getpid()), "stderr": ""}
            sys.stdout.buffer.write((json.dumps(resp) + "\\n").encode("utf-8"))
            sys.stdout.buffer.flush()
        """,
    )

    with CliWorker(cmd, timeout_s=0.25, append_batch_args=False) as worker:
        r1 = worker.check(source="fast")
        pid1 = int(r1.stdout)

        with pytest.raises(WorkerTimeoutError) as exc_info:
            worker.check(source="hang", timeout_s=0.2)
        assert exc_info.value.command == "check"
        assert "about to stall" in exc_info.value.stderr_tail
        assert worker.pid is None

        # Next request lazily spawns a fresh process
        r2 = worker.check(source="fast")
        pid2 = int(r2.stdout)
        assert pid2 != pid1


def test_crash_respawn_bounded_and_stderr_drain_buffer(tmp_path: Path) -> None:
    state_file = tmp_path / "count.txt"
    cmd = _write_mock_script(
        tmp_path,
        f"""
        import json, os, pathlib, sys
        state = pathlib.Path({str(state_file)!r})
        n = int(state.read_text()) if state.exists() else 0
        n += 1
        state.write_text(str(n))

        for raw in sys.stdin.buffer:
            req = json.loads(raw.decode("utf-8"))
            if req["cmd"] == "quit":
                sys.stdout.buffer.write(b'{{"exit":0,"stdout":"","stderr":""}}\\n')
                sys.stdout.buffer.flush()
                break
            mode = req.get("source")
            if mode == "always_crash":
                sys.stderr.buffer.write(b"X" * (140 * 1024) + b"\\nFINAL_DIAGNOSTIC\\n")
                sys.stderr.buffer.flush()
                sys.exit(7)
            if mode == "flaky" and n < 3:
                sys.stderr.buffer.write(f"crash #{{n}}\\n".encode("utf-8"))
                sys.stderr.buffer.flush()
                sys.exit(3)
            resp = {{"exit": 0, "stdout": str(n), "stderr": ""}}
            sys.stdout.buffer.write((json.dumps(resp) + "\\n").encode("utf-8"))
            sys.stdout.buffer.flush()
        """,
    )

    # Flaky process crashes twice (attempts 1 and 2) and succeeds on 3rd attempt (restarts=2)
    with CliWorker(cmd, max_restarts=2, append_batch_args=False) as worker:
        resp = worker.check(source="flaky")
        assert resp.ok
        assert resp.stdout == "3"

    # Reset counter: > 2 crashes raises WorkerCrashedError with capped stderr tail
    state_file.unlink()
    with CliWorker(cmd, max_restarts=2, append_batch_args=False) as worker:
        with pytest.raises(WorkerCrashedError) as exc_info:
            worker.check(source="always_crash")
        err = exc_info.value
        assert err.restarts == 2
        assert err.returncode == 7
        assert "FINAL_DIAGNOSTIC" in err.stderr_tail
        assert "[...stderr truncated to last 64 KiB...]" in err.stderr_tail
        assert len(err.stderr_tail.encode("utf-8")) < 70 * 1024


@pytest.mark.parametrize(
    "bad_line",
    [
        b"{not json\n",
        b"[1, 2, 3]\n",
        b'{"exit": true, "stdout": "", "stderr": ""}\n',
        b'{"exit": 0, "stdout": 123, "stderr": ""}\n',
        b'{"exit": 0, "stdout": "", "stderr": "", "png_base64": "not!base64"}\n',
        b'{"exit": 0, "stdout": "", "stderr": ""}\n',  # missing png_base64 when inline_png=True
        b"\xff\xfe\xfd\n",  # invalid UTF-8
    ],
)
def test_malformed_ndjson_responses_raise_after_restarts(
    tmp_path: Path, bad_line: bytes
) -> None:
    cmd = _write_mock_script(
        tmp_path,
        f"""
        import sys
        sys.stdin.buffer.readline()
        sys.stdout.buffer.write({bad_line!r})
        sys.stdout.buffer.flush()
        """,
    )

    with (
        CliWorker(cmd, max_restarts=0, append_batch_args=False) as worker,
        pytest.raises(WorkerCrashedError),
    ):
        worker.request({"cmd": "silhouette", "inline_png": True})


def test_unresponsive_quit_escalates_on_close(tmp_path: Path) -> None:
    cmd = _write_mock_script(
        tmp_path,
        """
        import sys, time
        for raw in sys.stdin.buffer:
            if b"quit" in raw:
                time.sleep(10.0)
            sys.stdout.buffer.write(b'{"exit":0,"stdout":"ok","stderr":""}\\n')
            sys.stdout.buffer.flush()
        """,
    )
    worker = CliWorker(cmd, append_batch_args=False)
    assert worker.check(source="ok").ok
    worker.close()
    assert worker.pid is None


def test_viewer_stateful_crash_and_atomic_load_and_silhouette(tmp_path: Path) -> None:
    state_file = tmp_path / "viewer_count.txt"
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nMOCK").decode("ascii")
    cmd = _write_mock_script(
        tmp_path,
        f"""
        import json, pathlib, sys
        state = pathlib.Path({str(state_file)!r})
        n = int(state.read_text()) if state.exists() else 0
        n += 1
        state.write_text(str(n))
        loaded = False
        for raw in sys.stdin.buffer:
            req = json.loads(raw.decode("utf-8"))
            if req["cmd"] == "quit":
                sys.stdout.buffer.write(b'{{"exit":0,"stdout":"","stderr":""}}\\n')
                sys.stdout.buffer.flush()
                break
            if req["cmd"] == "load":
                loaded = True
                sys.stdout.buffer.write(b'{{"exit":0,"stdout":"","stderr":""}}\\n')
                sys.stdout.buffer.flush()
            elif req["cmd"] == "silhouette":
                if not loaded:
                    sys.stdout.buffer.write(b'{{"exit":1,"stdout":"","stderr":"not loaded\\n"}}\\n')
                    sys.stdout.buffer.flush()
                    continue
                if n == 1:
                    sys.stderr.buffer.write(b"gl crash\\n")
                    sys.stderr.buffer.flush()
                    sys.exit(9)
                resp = {{"exit": 0, "stdout": "", "stderr": "", "png_base64": {png_b64!r}}}
                sys.stdout.buffer.write((json.dumps(resp) + "\\n").encode("utf-8"))
                sys.stdout.buffer.flush()
        """,
    )

    with ViewerWorker(cmd, max_restarts=1, append_batch_args=False) as viewer:
        # Standalone post-load crash does NOT blindly replay silhouette onto an unloaded worker
        assert viewer.load(source="axiom: F;").ok
        with pytest.raises(WorkerCrashedError) as exc_info:
            viewer.silhouette(inline_png=True)
        assert "gl crash" in exc_info.value.stderr_tail
        assert viewer.pid is None

    # Atomic load_and_silhouette retries cleanly on crash
    state_file.unlink()
    with ViewerWorker(cmd, max_restarts=1, append_batch_args=False) as viewer:
        load_resp, sil_resp = viewer.load_and_silhouette(source="axiom: F;")
        assert load_resp.ok
        assert sil_resp is not None and sil_resp.ok
        assert sil_resp.png_bytes == b"\x89PNG\r\n\x1a\nMOCK"


def test_pools_concurrency_ordering_and_validation(tmp_path: Path) -> None:
    cmd = _write_mock_script(
        tmp_path,
        """
        import json, os, sys
        for raw in sys.stdin.buffer:
            req = json.loads(raw.decode("utf-8"))
            if req["cmd"] == "quit":
                sys.stdout.buffer.write(b'{"exit":0,"stdout":"","stderr":""}\\n')
                sys.stdout.buffer.flush()
                break
            src = req.get("source", "")
            resp = {"exit": 0, "stdout": f"{os.getpid()}:{src}", "stderr": ""}
            sys.stdout.buffer.write((json.dumps(resp) + "\\n").encode("utf-8"))
            sys.stdout.buffer.flush()
        """,
    )

    assert 1 <= default_cli_workers() <= 8

    with pytest.raises(ValueError):
        CliWorkerPool(max_workers=0, binary=cmd, append_batch_args=False)
    with pytest.raises(ValueError):
        ViewerWorkerPool(max_workers=0, binary=cmd, append_batch_args=False)
    with pytest.raises(ValueError):
        ViewerWorkerPool(max_workers=9, binary=cmd, append_batch_args=False)

    with CliWorkerPool(max_workers=3, binary=cmd, append_batch_args=False) as pool:
        results = pool.map(lambda w, i: w.check(source=f"item-{i}").stdout, range(9))
        assert len(results) == 9
        for i, res in enumerate(results):
            assert res.endswith(f":item-{i}")
        pids = {res.split(":", 1)[0] for res in results}
        assert len(pids) >= 2

    # Pool rejects work after close with BridgeError
    with pytest.raises(BridgeError):
        pool.check(source="after-close")


def test_viewer_atomic_restart_count_and_config_crash_no_silent_reset(tmp_path: Path) -> None:
    count_file = tmp_path / "spawns.txt"
    cmd = _write_mock_script(
        tmp_path,
        f"""
        import json, pathlib, sys
        p = pathlib.Path({str(count_file)!r})
        n = int(p.read_text()) if p.exists() else 0
        p.write_text(str(n + 1))
        for raw in sys.stdin.buffer:
            req = json.loads(raw.decode("utf-8"))
            if req["cmd"] == "quit":
                sys.stdout.buffer.write(b'{{"exit":0,"stdout":"","stderr":""}}\\n')
                sys.stdout.buffer.flush()
                break
            if req.get("source") == "crash_load":
                sys.stderr.buffer.write(b"load boom\\n")
                sys.stderr.buffer.flush()
                sys.exit(5)
            if req["cmd"] == "grid":
                sys.stderr.buffer.write(b"grid boom\\n")
                sys.stderr.buffer.flush()
                sys.exit(6)
            sys.stdout.buffer.write(b'{{"exit":0,"stdout":"","stderr":""}}\\n')
            sys.stdout.buffer.flush()
        """,
    )

    # Atomic load_and_silhouette must bound total spawns to max_restarts + 1 = 3 (not 9)
    with (
        ViewerWorker(cmd, max_restarts=2, append_batch_args=False) as viewer,
        pytest.raises(WorkerCrashedError) as exc_info,
    ):
        viewer.load_and_silhouette(source="crash_load")
    assert exc_info.value.restarts == 2
    assert exc_info.value.returncode == 5
    assert count_file.read_text() == "3"
    assert str(exc_info.value).count("returncode=") == 1

    # Config command (grid) after a successful load must NOT silently respawn on crash
    count_file.write_text("0")
    with ViewerWorker(cmd, max_restarts=2, append_batch_args=False) as viewer:
        assert viewer.load(source="ok").ok
        with pytest.raises(WorkerCrashedError):
            viewer.grid(False)
    assert count_file.read_text() == "1"


def test_large_stdin_write_respects_wall_clock_timeout(tmp_path: Path) -> None:
    cmd = _write_mock_script(
        tmp_path,
        """
        import sys, time
        # Stall without reading stdin so >1 MiB write would block the pipe
        time.sleep(5.0)
        """,
    )

    large_source = "F" * (1024 * 1024)
    with CliWorker(cmd, timeout_s=0.15, append_batch_args=False) as worker:
        started = time.monotonic()
        with pytest.raises(WorkerTimeoutError) as exc_info:
            worker.check(source=large_source, timeout_s=0.15)
        elapsed = time.monotonic() - started
        assert exc_info.value.command == "check"
        assert elapsed < 1.5
        assert worker.pid is None


def test_viewer_atomic_load_and_render_does_not_drop_prior_config(tmp_path: Path) -> None:
    count_file = tmp_path / "spawns.txt"
    cmd = _write_mock_script(
        tmp_path,
        f"""
        import json, pathlib, sys
        p = pathlib.Path({str(count_file)!r})
        n = int(p.read_text()) if p.exists() else 0
        p.write_text(str(n + 1))
        for raw in sys.stdin.buffer:
            req = json.loads(raw.decode("utf-8"))
            if req["cmd"] == "quit":
                sys.stdout.buffer.write(b'{{"exit":0,"stdout":"","stderr":""}}\\n')
                sys.stdout.buffer.flush()
                break
            if req["cmd"] == "snapshot":
                sys.stderr.buffer.write(b"snap boom\\n")
                sys.stderr.buffer.flush()
                sys.exit(4)
            sys.stdout.buffer.write(b'{{"exit":0,"stdout":"","stderr":""}}\\n')
            sys.stdout.buffer.flush()
        """,
    )

    with ViewerWorker(cmd, max_restarts=2, append_batch_args=False) as viewer:
        assert viewer.size(128).ok
        with pytest.raises(WorkerCrashedError):
            viewer.load_and_snapshot(source="axiom: F;", inline_png=True)
    # Must NOT have respawned and silently dropped size(128)
    assert count_file.read_text() == "1"


def test_viewer_atomic_load_and_render_prevents_concurrent_interleaving(tmp_path: Path) -> None:
    cmd = _write_mock_script(
        tmp_path,
        """
        import base64, json, sys
        loaded = ""
        for raw in sys.stdin.buffer:
            req = json.loads(raw.decode("utf-8"))
            cmd_name = req["cmd"]
            if cmd_name == "quit":
                sys.stdout.buffer.write(b'{"exit":0,"stdout":"","stderr":""}\\n')
                sys.stdout.buffer.flush()
                break
            if cmd_name == "load":
                loaded = req.get("source", "")
                resp = {"exit": 0, "stdout": loaded, "stderr": ""}
            elif cmd_name in {"silhouette", "contact-sheet", "snapshot"}:
                png = base64.b64encode(f"PNG:{loaded}".encode("utf-8")).decode("ascii")
                resp = {"exit": 0, "stdout": loaded, "stderr": "", "png_base64": png}
            else:
                resp = {"exit": 1, "stdout": "", "stderr": f"unknown cmd: {cmd_name}"}
            sys.stdout.buffer.write((json.dumps(resp) + "\\n").encode("utf-8"))
            sys.stdout.buffer.flush()
        """,
    )

    # 1. Deterministic interleaving check: Thread B triggers right after Thread A enters
    # silhouette (between load and render). Thread B must block until Thread A completes.
    with ViewerWorker(cmd, append_batch_args=False) as viewer:
        orig_silhouette = viewer.silhouette
        a_ready = threading.Event()
        a_lock = threading.Lock()
        hook_active = True

        def _delayed_silhouette(*args: object, **kwargs: object) -> BatchResponse:
            if hook_active and threading.current_thread().name == "thread-a":
                a_ready.set()
                time.sleep(0.08)
            return orig_silhouette(*args, **kwargs)  # type: ignore[arg-type]

        viewer.silhouette = _delayed_silhouette  # type: ignore[method-assign]

        results: dict[str, tuple[BatchResponse, BatchResponse | None]] = {}

        def _run_a() -> None:
            with a_lock:
                results["a"] = viewer.load_and_silhouette(source="MODEL_A")

        def _run_b() -> None:
            assert a_ready.wait(timeout=2.0)
            results["b"] = viewer.load_and_silhouette(source="MODEL_B")

        t_a = threading.Thread(target=_run_a, name="thread-a")
        t_b = threading.Thread(target=_run_b, name="thread-b")
        t_a.start()
        t_b.start()
        t_a.join(timeout=5.0)
        t_b.join(timeout=5.0)
        assert not t_a.is_alive() and not t_b.is_alive()

        load_a, render_a = results["a"]
        load_b, render_b = results["b"]
        assert load_a.ok and load_a.stdout == "MODEL_A"
        assert render_a is not None and render_a.ok
        assert render_a.stdout == "MODEL_A"
        assert render_a.png_bytes == b"PNG:MODEL_A"
        assert load_b.ok and load_b.stdout == "MODEL_B"
        assert render_b is not None and render_b.ok
        assert render_b.stdout == "MODEL_B"
        assert render_b.png_bytes == b"PNG:MODEL_B"

        # 2. Direct viewer.load() from Thread B must also block until Thread A finishes rendering.
        a_ready.clear()
        direct_load_res: list[BatchResponse] = []

        def _run_a2() -> None:
            results["a2"] = viewer.load_and_silhouette(source="MODEL_A2")

        def _run_b_direct_load() -> None:
            assert a_ready.wait(timeout=2.0)
            direct_load_res.append(viewer.load(source="MODEL_B2"))

        t_a2 = threading.Thread(target=_run_a2, name="thread-a")
        t_b2 = threading.Thread(target=_run_b_direct_load, name="thread-b")
        t_a2.start()
        t_b2.start()
        t_a2.join(timeout=5.0)
        t_b2.join(timeout=5.0)
        assert not t_a2.is_alive() and not t_b2.is_alive()

        load_a2, render_a2 = results["a2"]
        assert load_a2.stdout == "MODEL_A2"
        assert render_a2 is not None and render_a2.png_bytes == b"PNG:MODEL_A2"
        assert len(direct_load_res) == 1 and direct_load_res[0].stdout == "MODEL_B2"

        # 3. Multi-threaded stress burst across all three load_and_* variants
        hook_active = False
        viewer.silhouette = orig_silhouette  # type: ignore[method-assign]

        def _worker_task(idx: int) -> tuple[str, BatchResponse, BatchResponse | None]:
            tag = f"M_{idx}"
            mod = idx % 3
            if mod == 0:
                l_r, r_r = viewer.load_and_silhouette(source=tag)
            elif mod == 1:
                l_r, r_r = viewer.load_and_contact_sheet(source=tag, inline_png=True)
            else:
                l_r, r_r = viewer.load_and_snapshot(source=tag, inline_png=True)
            return tag, l_r, r_r

        with ThreadPoolExecutor(max_workers=4) as ex:
            for tag, l_r, r_r in ex.map(_worker_task, range(24)):
                assert l_r.ok and l_r.stdout == tag
                assert r_r is not None and r_r.ok
                assert r_r.stdout == tag
                assert r_r.png_bytes == f"PNG:{tag}".encode()


def test_viewer_atomic_load_and_render_crash_retry_under_concurrency_no_deadlock(
    tmp_path: Path,
) -> None:
    spawn_file = tmp_path / "spawns.txt"
    cmd = _write_mock_script(
        tmp_path,
        f"""
        import base64, json, pathlib, sys
        p = pathlib.Path({str(spawn_file)!r})
        n = int(p.read_text()) if p.exists() else 0
        n += 1
        p.write_text(str(n))
        loaded = ""
        for raw in sys.stdin.buffer:
            req = json.loads(raw.decode("utf-8"))
            cmd_name = req["cmd"]
            if cmd_name == "quit":
                sys.stdout.buffer.write(b'{{"exit":0,"stdout":"","stderr":""}}\\n')
                sys.stdout.buffer.flush()
                break
            if cmd_name == "load":
                loaded = req.get("source", "")
                resp = {{"exit": 0, "stdout": loaded, "stderr": ""}}
            elif cmd_name == "silhouette":
                if n == 1:
                    sys.stderr.buffer.write(b"first spawn render crash\\n")
                    sys.stderr.buffer.flush()
                    sys.exit(9)
                png = base64.b64encode(f"PNG:{{loaded}}".encode("utf-8")).decode("ascii")
                resp = {{"exit": 0, "stdout": loaded, "stderr": "", "png_base64": png}}
            else:
                resp = {{"exit": 1, "stdout": "", "stderr": "unexpected"}}
            sys.stdout.buffer.write((json.dumps(resp) + "\\n").encode("utf-8"))
            sys.stdout.buffer.flush()
        """,
    )

    with ViewerWorker(cmd, max_restarts=1, append_batch_args=False) as viewer:
        barrier = threading.Barrier(2)

        def _call(tag: str) -> tuple[BatchResponse, BatchResponse | None]:
            barrier.wait(timeout=2.0)
            return viewer.load_and_silhouette(source=tag)

        with ThreadPoolExecutor(max_workers=2) as ex:
            fut_a = ex.submit(_call, "MODEL_A")
            fut_b = ex.submit(_call, "MODEL_B")
            load_a, sil_a = fut_a.result(timeout=5.0)
            load_b, sil_b = fut_b.result(timeout=5.0)

        assert load_a.ok and load_a.stdout == "MODEL_A"
        assert sil_a is not None and sil_a.ok and sil_a.png_bytes == b"PNG:MODEL_A"
        assert load_b.ok and load_b.stdout == "MODEL_B"
        assert sil_b is not None and sil_b.ok and sil_b.png_bytes == b"PNG:MODEL_B"
        assert spawn_file.read_text() == "2"


def test_cli_worker_fmt_omits_budget_args_and_pool_forwards(tmp_path: Path) -> None:
    cmd = _write_mock_script(
        tmp_path,
        """
        import json, sys
        for raw in sys.stdin.buffer:
            req = json.loads(raw.decode("utf-8"))
            if req["cmd"] == "quit":
                sys.stdout.buffer.write(b'{"exit":0,"stdout":"","stderr":""}\\n')
                sys.stdout.buffer.flush()
                break
            resp = {"exit": 0, "stdout": json.dumps(req, sort_keys=True), "stderr": ""}
            sys.stdout.buffer.write((json.dumps(resp) + "\\n").encode("utf-8"))
            sys.stdout.buffer.flush()
        """,
    )

    sample_file = tmp_path / "sample.rp"
    with CliWorker(cmd, append_batch_args=False) as worker:
        r_src = worker.fmt(source="axiom: F;")
        assert r_src.ok
        req_src = r_src.json_stdout()
        assert req_src == {"cmd": "fmt", "source": "axiom: F;"}
        assert "args" not in req_src
        assert "base_dir" not in req_src

        r_file = worker.fmt(file=sample_file)
        assert r_file.ok
        req_file = r_file.json_stdout()
        assert req_file == {"cmd": "fmt", "file": str(sample_file)}
        assert "args" not in req_file

    with CliWorkerPool(max_workers=2, binary=cmd, append_batch_args=False) as pool:
        fut = pool.fmt(source="axiom: G;")
        resp = fut.result(timeout=5.0)
        assert resp.ok
        assert resp.json_stdout() == {"cmd": "fmt", "source": "axiom: G;"}


def test_cli_worker_mutate_protocol_bounds_and_pool(tmp_path: Path) -> None:
    cmd = _write_mock_script(
        tmp_path,
        """
        import json, sys
        for raw in sys.stdin.buffer:
            req = json.loads(raw.decode("utf-8"))
            if req["cmd"] == "quit":
                sys.stdout.buffer.write(b'{"exit":0,"stdout":"","stderr":""}\\n')
                sys.stdout.buffer.flush()
                break
            args = req.get("args", [])
            op = args[args.index("--op") + 1] if "--op" in args else ""
            if op == "not_applicable_op":
                out = json.dumps({"ok": False, "reason": "not_applicable", "detail": "missing"})
                resp = {"exit": 0, "stdout": out + "\\n", "stderr": ""}
            elif op == "parse_err_op":
                resp = {"exit": 1, "stdout": "", "stderr": "<inline>(1,1): error RP0001: bad\\n"}
            else:
                out = json.dumps({
                    "ok": True,
                    "op": op,
                    "direction": "forward",
                    "before": req.get("source", ""),
                    "after": "mutated",
                    "metadata": {"echo_req": req},
                })
                resp = {"exit": 0, "stdout": out + "\\n", "stderr": ""}
            sys.stdout.buffer.write((json.dumps(resp) + "\\n").encode("utf-8"))
            sys.stdout.buffer.flush()
        """,
    )

    with CliWorker(cmd, append_batch_args=False) as worker:
        # 1. Dict-style bounds (matching corpus/manifest.json tunable_params)
        r1 = worker.mutate(
            "let a = 2.0;\naxiom: F(a);\n",
            "param_let_single",
            seed=7,
            bounds={"a": {"min": 1.0, "max": 4.0, "default": 2.0, "scale": "linear"}},
        )
        assert r1.exit_code == 0 and r1.ok
        assert r1.op == "param_let_single"
        assert r1.direction == "forward"
        assert r1.after == "mutated"
        echo = r1.metadata["echo_req"]
        assert echo["cmd"] == "mutate"
        assert "base_dir" not in echo
        assert "--max-modules" not in echo["args"]
        assert "--max-primitives" not in echo["args"]
        assert echo["args"][:4] == ["--op", "param_let_single", "--seed", "7"]
        assert echo["args"][4] == "--bounds-json"
        assert json.loads(echo["args"][5]) == [
            {"min": 1.0, "max": 4.0, "default": 2.0, "scale": "linear", "name": "a"}
        ]

        # 2. List-style bounds
        r2 = worker.mutate(
            source="axiom: F;\n",
            op="alpha_rename",
            seed=3,
            bounds=[{"name": "k", "min": 1.0, "max": 2.0, "default": 1.5, "scale": "log"}],
        )
        assert r2.ok
        echo2 = r2.metadata["echo_req"]
        assert json.loads(echo2["args"][5])[0]["name"] == "k"

        # 3. NotApplicable
        r_na = worker.mutate("axiom: F;\n", "not_applicable_op")
        assert r_na.exit_code == 0 and not r_na.ok
        assert r_na.reason == "not_applicable"
        assert r_na.detail == "missing"

        # 4. Error exit
        r_err = worker.mutate("axiom: ???;\n", "parse_err_op")
        assert r_err.exit_code == 1 and not r_err.ok
        assert r_err.reason == "error"
        assert "RP0001" in r_err.stderr

        # 5. Bool seed rejected
        with pytest.raises(ValueError, match="seed"):
            worker.mutate("axiom: F;\n", "alpha_rename", seed=True)

    with CliWorkerPool(max_workers=2, binary=cmd, append_batch_args=False) as pool:
        fut = pool.mutate("axiom: F;\n", "alpha_rename", seed=11)
        res = fut.result(timeout=5.0)
        assert res.ok and res.op == "alpha_rename"
        assert res.metadata["echo_req"]["args"] == ["--op", "alpha_rename", "--seed", "11"]


def test_cli_worker_mutate_rejects_malformed_bounds_and_response_fields(tmp_path: Path) -> None:
    cmd = _write_mock_script(
        tmp_path,
        """
        import json, sys
        for raw in sys.stdin.buffer:
            req = json.loads(raw.decode("utf-8"))
            if req["cmd"] == "quit":
                sys.stdout.buffer.write(b'{"exit":0,"stdout":"","stderr":""}\\n')
                sys.stdout.buffer.flush()
                break
            args = req.get("args", [])
            op = args[args.index("--op") + 1] if "--op" in args else ""
            if op == "missing_before":
                out = json.dumps(
                    {"ok": True, "op": op, "direction": "forward", "after": "x", "metadata": {}}
                )
            elif op == "non_str_after":
                out = json.dumps(
                    {
                        "ok": True,
                        "op": op,
                        "direction": "forward",
                        "before": "x",
                        "after": None,
                        "metadata": {},
                    }
                )
            elif op == "non_str_reason":
                out = json.dumps({"ok": False, "reason": 123, "detail": "bad"})
            else:
                out = json.dumps({"ok": "not_a_bool"})
            resp = {"exit": 0, "stdout": out + "\\n", "stderr": ""}
            sys.stdout.buffer.write((json.dumps(resp) + "\\n").encode("utf-8"))
            sys.stdout.buffer.flush()
        """,
    )

    with CliWorker(cmd, append_batch_args=False) as worker:
        # Reject str/bytes bounds and non-finite float bounds
        with pytest.raises(ValueError, match="str/bytes"):
            worker.mutate("axiom: F;\n", "param_let_single", bounds="not-a-list")  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="str/bytes"):
            worker.mutate("axiom: F;\n", "param_let_single", bounds=b"[]")  # type: ignore[arg-type]
        nan_b = {"name": "a", "min": float("nan"), "max": 2.0, "default": 1.0, "scale": "linear"}
        inf_b = {"name": "a", "min": 0.0, "max": float("inf"), "default": 1.0, "scale": "linear"}
        with pytest.raises(ValueError):
            worker.mutate("axiom: F;\n", "param_let_single", bounds=[nan_b])
        with pytest.raises(ValueError):
            worker.mutate("axiom: F;\n", "param_let_single", bounds=[inf_b])

        # Malformed ok:true / ok:false payloads raise ProtocolError
        with pytest.raises(ProtocolError, match="before"):
            worker.mutate("axiom: F;\n", "missing_before")
        with pytest.raises(ProtocolError, match="after"):
            worker.mutate("axiom: F;\n", "non_str_after")
        with pytest.raises(ProtocolError, match="reason"):
            worker.mutate("axiom: F;\n", "non_str_reason")
        with pytest.raises(ProtocolError, match="unexpected mutate"):
            worker.mutate("axiom: F;\n", "bad_ok")
