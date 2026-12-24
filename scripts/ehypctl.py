#!/usr/bin/env python3
"""ehypctl.py — a tiny stdlib client for `ehyp serve` (easy-hypervisor), used by the bake scripts.

No easyvm / qemu dependency: everything (launch, screenshot, mouse/keyboard, text console, share,
agent, stop) goes through the ehyp HTTP control API (`POST /api/command`, `GET /api/screen.png`,
`GET /api/text`, `/shared/...`).
"""
from __future__ import annotations

import base64
import json
import os
import pathlib
import re
import signal
import socket
import subprocess
import time
import urllib.request

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class EhypError(RuntimeError):
    pass


class StepTimeout(EhypError):
    pass


class Frame:
    def __init__(self, png: bytes, width: int, height: int):
        self.png = png
        self.width = width
        self.height = height

    @property
    def image(self):
        from PIL import Image
        import io
        return Image.open(io.BytesIO(self.png)).convert("RGB")

    def read_text(self, rect=None) -> str:
        import pytesseract
        img = self.image
        if rect is not None:
            img = img.crop(tuple(rect))
        return pytesseract.image_to_string(img)

    def differs_from(self, reference, rect=None, *, threshold: float = 0.15,
                     design=(1920, 1080)) -> float:
        """Fraction of pixels that differ from a reference PNG by more than threshold*255.

        References are measured at `design` (1920x1080). If the guest's framebuffer is another size
        (e.g. 1280x800 for the Ubuntu live desktop under ehyp's virtio-vga), the reference rect and
        the frame crop are both resampled to the same design-space size before comparing.
        """
        import numpy as np
        from PIL import Image
        a = self.image.convert("L")
        dw, dh = design
        sx, sy = self.width / dw, self.height / dh
        b = Image.open(str(reference)).convert("L")
        if rect is not None:
            x1, y1, x2, y2 = rect
            a = a.crop((int(x1 * sx), int(y1 * sy), int(x2 * sx), int(y2 * sy)))
            b = b.crop((int(x1), int(y1), int(x2), int(y2)))
        else:
            if abs(sx - 1) > 0.01 or abs(sy - 1) > 0.01:
                a = a.resize(b.size)
        if a.size != b.size:
            a = a.resize(b.size)
        av = np.asarray(a, dtype=float)
        bv = np.asarray(b, dtype=float)
        return float((abs(av - bv) > threshold * 255.0).mean())


class Ehyp:
    """One `ehyp serve` process (or an already-running one) with its control API."""

    def __init__(self, base: str | None = None, *, binary: str | None = None,
                 work: pathlib.Path | None = None, listen: str | None = None,
                 agent_listen: str | None = None, timeout: float = 60.0):
        self.binary = binary or os.environ.get("EHYP_BIN") or "ehyp"
        self.work = pathlib.Path(work).resolve() if work else pathlib.Path("/tmp/ehyp-bake")
        self.work.mkdir(parents=True, exist_ok=True)
        self.log = self.work / "serve.log"
        self._proc: subprocess.Popen | None = None
        if base:
            self.base = base.rstrip("/")
        else:
            if listen is None:
                with socket.socket() as s:
                    s.bind(("127.0.0.1", 0))
                    port = s.getsockname()[1]
                listen = f"127.0.0.1:{port}"
            self.listen = listen
            self.base = f"http://{listen}"
        self.agent_listen = agent_listen
        self.timeout = timeout
        self._started_at = None

    # ---- process -------------------------------------------------------------------------
    def start(self, config_toml: str | pathlib.Path) -> None:
        if isinstance(config_toml, str) and "\n" in config_toml:
            cfg = self.work / "machine.toml"
            cfg.write_text(config_toml)
        else:
            cfg = pathlib.Path(config_toml)
        argv = [self.binary, "serve", "--config", str(cfg), "--listen", self.listen]
        if self.agent_listen:
            argv += ["--agent-listen", self.agent_listen]
        self._logf = open(self.log, "wb")
        env = dict(os.environ)
        env.setdefault("RUST_LOG", os.environ.get("EHYP_RUST_LOG", "warn"))
        self._proc = subprocess.Popen(argv, stdout=self._logf, stderr=subprocess.STDOUT,
                                      stdin=subprocess.DEVNULL, start_new_session=True, env=env)
        self._started_at = time.time()
        deadline = time.time() + 90
        while time.time() < deadline:
            if self._proc.poll() is not None:
                raise EhypError(f"ehyp exited early rc={self._proc.returncode}: {self._tail()}")
            try:
                st = self.state()
                if st.get("status"):
                    return
            except Exception:
                pass
            time.sleep(0.3)
        raise EhypError(f"ehyp did not answer within 90s: {self._tail()}")

    def _tail(self, n: int = 800) -> str:
        try:
            return self.log.read_text(errors="replace")[-n:]
        except Exception:
            return ""

    def close(self) -> None:
        try:
            self.cmd("stop")
        except Exception:
            pass
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.wait(timeout=5)
            except Exception:
                try:
                    os.killpg(self._proc.pid, signal.SIGKILL)
                except Exception:
                    self._proc.kill()
        try:
            if hasattr(self, "_logf"):
                self._logf.close()
        except Exception:
            pass

    # ---- HTTP ----------------------------------------------------------------------------
    def _open(self, url: str, data: bytes | None = None, timeout: float | None = None,
              method: str | None = None):
        req = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        return _OPENER.open(req, timeout=timeout or self.timeout)

    def cmd(self, body: dict, timeout: float | None = None) -> dict:
        data = json.dumps(body).encode()
        with self._open(self.base + "/api/command", data=data, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
        try:
            return json.loads(raw)
        except ValueError:
            return {"ok": False, "error": raw[:200]}

    def state(self) -> dict:
        with self._open(self.base + "/api/state", timeout=10) as r:
            doc = json.loads(r.read().decode())
        return doc.get("state", doc)

    def text(self) -> str:
        with self._open(self.base + "/api/text", timeout=15) as r:
            return r.read().decode("utf-8", "replace")

    def screenshot(self, path: str | pathlib.Path | None = None) -> Frame:
        with self._open(self.base + "/api/screen.png", timeout=30) as r:
            png = r.read()
        if not png:
            raise EhypError("empty screenshot")
        from PIL import Image
        import io
        im = Image.open(io.BytesIO(png))
        fr = Frame(png=png, width=im.size[0], height=im.size[1])
        if path:
            pathlib.Path(path).write_bytes(png)
        return fr

    def click(self, x: int, y: int) -> None:
        r = self.cmd({"command": "click", "x": int(x), "y": int(y)})
        if not r.get("ok", True):
            raise EhypError(f"click failed: {r}")

    def double(self, x: int, y: int) -> None:
        self.cmd({"command": "double", "x": int(x), "y": int(y)})

    def move(self, x: int, y: int) -> None:
        self.cmd({"command": "move", "x": int(x), "y": int(y)})

    def key(self, key: str) -> None:
        r = self.cmd({"command": "key", "key": key})
        if not r.get("ok", True):
            raise EhypError(f"key {key!r} failed: {r}")

    def type(self, text: str, gap_ms: int = 150) -> None:
        r = self.cmd({"command": "type", "text": text, "gap_ms": gap_ms},
                     timeout=max(self.timeout, len(text) * gap_ms / 1000 * 2 + 60))
        if not r.get("ok", True):
            raise EhypError(f"type failed: {r}")

    def agent(self, path: str = "/healthz", body: dict | None = None, timeout: float = 120.0) -> dict:
        payload = {"command": "agent", "text": path, "timeout_sec": int(timeout)}
        if body is not None:
            payload["agent_body"] = json.dumps(body)
        return self.cmd(payload, timeout=timeout + 10)

    def put_share(self, name: str, data: bytes | str) -> str:
        if isinstance(data, str):
            data = data.encode()
        req = urllib.request.Request(self.base + "/shared/" + name, data=data, method="POST")
        req.add_header("Content-Type", "application/octet-stream")
        with _OPENER.open(req, timeout=120) as r:
            return r.read().decode()

    def get_share(self, name: str) -> str:
        with self._open(self.base + "/shared/" + name, timeout=30) as r:
            return r.read().decode("utf-8", "replace")

    # ---- helpers -------------------------------------------------------------------------
    def wait_text(self, pattern: str, timeout: float = 300, *, poll: float = 2.0,
                  source: str = "serial", serial_path: pathlib.Path | str | None = None) -> str:
        """Wait until regex `pattern` appears in the serial log, the VGA text buffer, or OCR."""
        deadline = time.time() + timeout
        rx = re.compile(pattern, re.I)
        last = ""
        while time.time() < deadline:
            if source == "serial":
                txt = ""
                p = pathlib.Path(serial_path) if serial_path else self.work / "serial.log"
                if p.exists():
                    txt = p.read_bytes().replace(b"\x00", b"").replace(b"\r", b"\n").decode("utf-8", "replace")
            elif source == "text":
                txt = self.text()
            elif source == "ocr":
                fr = self.screenshot()
                txt = fr.read_text()
            else:
                raise EhypError(f"unknown source {source}")
            if rx.search(txt):
                return txt
            last = txt[-200:]
            time.sleep(poll)
        raise StepTimeout(f"wait_text({pattern!r}, {source}) timed out after {timeout}s; last={last!r}")

    def wait_until(self, predicate, timeout: float, *, poll: float = 2.0, desc: str = "") -> None:
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                if predicate():
                    return
            except Exception as e:  # noqa: BLE001
                last = e
            time.sleep(poll)
        raise StepTimeout(f"wait_until({desc}) timed out after {timeout}s last={last!r}")
