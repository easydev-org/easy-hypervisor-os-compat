#!/usr/bin/env python3
"""run_one.py <system.toml> <ehyp> <workdir> — boot one OS with ehyp and assert its smoke.

Manifest (systems/<id>/system.toml):
  [artifact]
  ghcr = "ghcr.io/org/repo:tag"
  as = "download-name"          # local file name for the downloaded layer
  file = "member"               # optional member to extract from a tar layer
  decompress = "zstd"           # optional forced zstd decompression after unpacking

  [[extra]]                     # optional additional artifacts (kernels, firmware, ...)
  ghcr = "..."
  as = "..."
  key = "kernel"                # placeholder name {kernel}; output placed under $WORK/media
  file = "..."                  # optional tar member
  decompress = "zstd"
  copy = true                   # copy to a writable path under $WORK (e.g. macOS vars)

  [machine]
  toml = ''' ... ehyp machine TOML with {disk}, {work}, {serial_log}, {<extra-key>} ... '''

  [smoke]
  mode = "serial" | "text" | "screen" | "ocr" | "agent"
  # ocr: read screen.png, run tesseract, match marker regex (for guests whose console is VGA)
  marker = "regex"              # serial/text/agent output match
  timeout_sec = 180
  key = "ret"                   # optional key injection in screen mode
  key_after_sec = 30
  screen_min_px = 100000
  screen_min_mean = 0.0
  screen_max_mean = 0.0         # 0 = unused
  screen_max_white_frac = 1.0
  screenshot = false            # always save a final frame (serial modes)
  then_agent = false            # after the primary assertion, also wait for the agent
  agent_path = "/healthz"       # or "exec:<sh>" to run /exec with a shell command
  agent_timeout_sec = 300
  agent_marker = ""             # optional regex on the agent answer

Exit 0 on PASS, 1 on FAIL.
"""
from __future__ import annotations

import io
import json
import os
import pathlib
import re
import signal
import socket
import subprocess
import sys
import time
import tomllib
import urllib.request

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _open(req, timeout=10):
    return _OPENER.open(req, timeout=timeout)


def magic(p: pathlib.Path) -> bytes:
    with open(p, "rb") as f:
        return f.read(512)


def ghcr_fetch(ref: str, dest: pathlib.Path) -> None:
    repo, tag = ref.rsplit(":", 1)
    # Always delegate to pull-artifact.sh: it checks the cached file against the manifest size and
    # re-downloads on mismatch. A bare "exists and non-empty" check would reuse a cache blob that
    # an earlier run's guest wrote to (overlay=false), which then fails to boot.
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["bash", str(pathlib.Path(__file__).resolve().parent / "pull-artifact.sh"),
         "ghcr.io", repo.removeprefix("ghcr.io/"), tag, str(dest)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def materialize(spec: dict, work: pathlib.Path, key: str, cache: pathlib.Path) -> pathlib.Path:
    archive = cache / (spec.get("as") or f"{key}.blob")
    ghcr_fetch(spec["ghcr"], archive)
    media = work / "media"
    media.mkdir(parents=True, exist_ok=True)
    m = magic(archive)
    if len(m) >= 5 and m[257:262] == b"ustar":
        want = spec.get("file")
        if want:
            target = media / pathlib.Path(want).name
            if not target.exists():
                subprocess.run(["tar", "-xf", str(archive), "-C", str(media), want], check=True)
        else:
            names = subprocess.run(["tar", "-tf", str(archive)], capture_output=True, text=True,
                                   check=True).stdout.splitlines()
            names = [n for n in names if n.strip()]
            want = names[0] if names else None
            target = media / pathlib.Path(want).name
            if not target.exists():
                subprocess.run(["tar", "-xf", str(archive), "-C", str(media), want], check=True)
        src = target
    else:
        src = archive
    if m[:4] == b"\x28\xb5\x2f\xfd":
        stem = src.name
        for suffix in (".zst", ".zstd"):
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
                break
        out = media / stem
        if not out.exists():
            subprocess.run(["zstd", "-d", "--sparse", "-f", "-q", str(src), "-o", str(out)],
                           check=True)
        src = out
    if spec.get("copy"):
        out = work / src.name
        if out.resolve() != src.resolve():
            out.write_bytes(src.read_bytes())
        return out
    return src


def screen_stats(png: pathlib.Path):
    from PIL import Image
    import numpy as np
    im = Image.open(png).convert("RGB")
    a = np.asarray(im)
    return {
        "width": im.size[0], "height": im.size[1],
        "pixels_nonblack": int((a.sum(2) > 30).sum()),
        "mean": round(float(a.mean()), 2),
        "white_frac": round(float((a.min(2) > 220).mean()), 4),
    }


def post(port: int, body: dict) -> str:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/command", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with _open(req) as r:
            return r.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return f"ERR {e}"


def get_text(port: int, path: str) -> str:
    try:
        with _open(f"http://127.0.0.1:{port}{path}") as r:
            return r.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return f"ERR {e}"


def get_png(port: int, out: pathlib.Path) -> bool:
    try:
        with _open(f"http://127.0.0.1:{port}/api/screen.png") as r:
            data = r.read()
        if not data:
            return False
        out.write_bytes(data)
        return True
    except Exception:  # noqa: BLE001
        return False


def agent_call(port: int, smoke: dict) -> tuple[bool, str]:
    """One agent assertion attempt. Returns (ok, text)."""
    path = smoke.get("agent_path", "/healthz")
    marker = smoke.get("agent_marker", "")
    if path.startswith("exec:"):
        sh = path[5:]
        res = post(port, {"command": "agent", "text": "/exec",
                          "agent_body": json.dumps({"sh": sh}), "timeout_sec": 20})
    else:
        res = post(port, {"command": "agent", "text": path})
    ok = '"ok":true' in res
    if ok and marker:
        ok = re.search(marker, res) is not None
    return ok, res


def main() -> int:
    if len(sys.argv) != 4:
        print("usage: run_one.py <system.toml> <ehyp> <workdir>", file=sys.stderr)
        return 2
    manifest_path = pathlib.Path(sys.argv[1])
    ehyp = sys.argv[2]
    base = pathlib.Path(sys.argv[3]).resolve()
    systems_root = pathlib.Path(__file__).resolve().parent.parent / "systems"
    sys_id = str(manifest_path.parent.relative_to(systems_root))
    work = base / sys_id
    work.mkdir(parents=True, exist_ok=True)
    cache = base / ".cache" if os.environ.get("CACHE") == "1" else work / "downloads"
    manifest = tomllib.loads(manifest_path.read_text())
    print(f"  manifest: {manifest_path}")
    # Fail fast when screen mode cannot decode frames, instead of spinning until timeout with
    # "screen decode error" on every poll.
    if manifest.get("smoke", {}).get("mode") == "screen":
        try:
            import PIL  # noqa: F401
            import numpy  # noqa: F401
        except ImportError as e:
            print(f"::error:: mode=screen needs python3-pil and python3-numpy ({e})", file=sys.stderr)
            return 2
    subst = {"work": str(work / "wd"), "serial_log": str(work / "serial.log")}
    if "artifact" in manifest:
        disk = materialize(manifest["artifact"], work, "disk", cache)
        print(f"  disk: {disk.name} ({disk.stat().st_size} bytes)")
        subst["disk"] = str(disk)
    for i, extra in enumerate(manifest.get("extra", [])):
        key = extra.get("key") or f"extra{i}"
        p = materialize(extra, work, key, cache)
        subst[key] = str(p)
        print(f"  {key}: {p.name} ({p.stat().st_size} bytes)")
    cfg_text = manifest["machine"]["toml"].format(**subst)
    cfg_path = work / "machine.toml"
    cfg_path.write_text(cfg_text)
    (work / "wd").mkdir(parents=True, exist_ok=True)

    smoke = manifest["smoke"]
    mode = smoke.get("mode", "serial")
    marker = smoke.get("marker", "")
    timeout = int(smoke.get("timeout_sec", 180))
    key = smoke.get("key", "")
    key_after = int(smoke.get("key_after_sec", 30))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(smoke.get("port", s.getsockname()[1]))
    want_agent = mode == "agent" or bool(smoke.get("then_agent"))
    agent_port = int(smoke.get("agent_port", 47590))

    # Single-VM runner: agents dial 10.0.2.2:47590 -> host --agent-listen. If several systems run in
    # parallel on one host, pass AGENT_PORT_BASE to offset; default fixed.
    serial = work / "serial.log"
    if serial.exists():
        serial.unlink()
    serve_log = work / "serve.log"
    t0 = time.time()
    with open(serve_log, "wb") as log:
        cmd = [ehyp, "serve", "--config", str(cfg_path), "--listen", f"127.0.0.1:{port}"]
        if want_agent:
            cmd += ["--agent-listen", f"0.0.0.0:{agent_port}"]
        proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)

    sent_key = False
    ok = False
    last = f"started pid={proc.pid}"
    agent_phase = mode == "agent"
    phase_start = t0
    phase_timeout = timeout if agent_phase else timeout
    try:
        while True:
            now = time.time()
            if proc.poll() is not None:
                last = f"ehyp exited early rc={proc.returncode}"
                break
            if now - phase_start > phase_timeout:
                last = f"timeout after {phase_timeout}s ({'agent' if agent_phase else mode})"
                if agent_phase and not smoke.get("then_agent"):
                    break
                if not agent_phase and smoke.get("then_agent") and smoke.get("ok_before_agent"):
                    # primary assertion passed earlier; go to the agent phase
                    pass
                else:
                    break
            elapsed = now - t0
            if agent_phase:
                aok, res = agent_call(port, smoke)
                if aok:
                    ok, last = True, f"agent ok: {res[:160]}"
                    break
                if int(elapsed) % 20 == 0:
                    print(f"  [{elapsed:.0f}s] agent: {res[:140]}", flush=True)
                time.sleep(5)
                continue
            # primary assertion
            passed = False
            info = ""
            if mode == "serial":
                if serial.exists() and serial.stat().st_size > 0:
                    txt = serial.read_bytes().replace(b"\x00", b"").replace(b"\r", b"\n").decode("utf-8", "replace")
                    if marker and re.search(marker, txt):
                        passed, info = True, f"serial matched {marker!r}"
            elif mode == "ocr":
                png = work / "screen.png"
                if get_png(port, png):
                    if int(elapsed) % 20 == 0:
                        try:
                            r = subprocess.run(["tesseract", str(png), "stdout", "--psm", "6"],
                                               capture_output=True, text=True, timeout=30)
                            txt = r.stdout
                            (work / "screen.txt").write_text(txt)
                            if marker and re.search(marker, txt, re.I):
                                passed, info = True, f"ocr matched {marker!r}"
                            else:
                                last = "ocr: " + " ".join(txt.split())[:200]
                        except Exception as e:  # noqa: BLE001
                            info = f"ocr error: {e}"
                if not passed and int(elapsed) % 20 == 0:
                    print(f"  [{elapsed:.0f}s] waiting (ocr)...", flush=True)
            elif mode == "text":
                txt = get_text(port, "/api/text")
                if marker and re.search(marker, txt):
                    passed, info = True, f"text matched {marker!r}"
            elif mode == "screen":
                if key and not sent_key and elapsed >= key_after:
                    post(port, {"command": "key", "key": key})
                    sent_key = True
                    print(f"  [{elapsed:.0f}s] sent key {key!r}", flush=True)
                png = work / "screen.png"
                if get_png(port, png):
                    try:
                        s = screen_stats(png)
                    except Exception as e:  # noqa: BLE001
                        s = None
                        info = f"screen decode error: {e}"
                    if s:
                        min_px = int(smoke.get("screen_min_px", 100000))
                        min_mean = float(smoke.get("screen_min_mean", 0.0))
                        max_mean = float(smoke.get("screen_max_mean", 0.0))
                        max_wf = float(smoke.get("screen_max_white_frac", 1.0))
                        max_px = int(smoke.get("screen_max_px", 0))
                        good = s["pixels_nonblack"] >= min_px and s["mean"] >= min_mean
                        if max_mean > 0 and s["mean"] > max_mean:
                            good = False
                        if s["white_frac"] > max_wf:
                            good = False
                        if max_px and s["pixels_nonblack"] > max_px:
                            good = False
                        if good:
                            passed = True
                            info = f"screen {s}"
                            (work / "result.json").write_text(json.dumps(s, indent=2))
            elif mode == "agent":
                pass
            if passed:
                if smoke.get("then_agent"):
                    ok, last = True, f"primary passed ({info}); agent pending"
                    agent_phase = True
                    phase_start = time.time()
                    phase_timeout = int(smoke.get("agent_timeout_sec", 300))
                    print(f"  [{elapsed:.0f}s] {info}; waiting for agent", flush=True)
                    time.sleep(2)
                    continue
                ok, last = True, info
                if smoke.get("screenshot") and mode != "screen":
                    get_png(port, work / "screen.png")
                break
            if int(elapsed) % 20 == 0:
                print(f"  [{elapsed:.0f}s] waiting ({mode})...", flush=True)
            time.sleep(2)
    finally:
        try:
            post(port, {"command": "stop"})
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except Exception:  # noqa: BLE001
                proc.kill()

    status = "PASS" if ok else "FAIL"
    print(f"  RESULT {sys_id}: {status} ({last}, {time.time()-t0:.0f}s)")
    (work / "verdict.json").write_text(json.dumps(
        {"id": sys_id, "status": status, "detail": last, "elapsed_sec": round(time.time() - t0, 1)},
        indent=2))
    if not ok:
        if serial.exists():
            t = serial.read_bytes().replace(b"\x00", b"").replace(b"\r", b"\n").decode("utf-8", "replace")
            tail = " | ".join([ln for ln in t.splitlines() if ln.strip()][-5:])[:500]
            print(f"  serial tail: {tail}")
        try:
            sl = serve_log.read_text(errors="replace").splitlines()[-6:]
            print("  serve log tail: " + " | ".join(sl)[:600])
        except Exception:  # noqa: BLE001
            pass
        print(f"  artifacts: {work}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
