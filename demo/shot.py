#!/usr/bin/env python3
"""Regenerate docs/demo.png and docs/demo.gif against `issue-triage serve --demo`.

    python3 demo/shot.py
"""
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_PNG = ROOT / "docs" / "demo.png"
OUT_GIF = ROOT / "docs" / "demo.gif"
VIEWS = [
    ("01-activity.png", "#activity"),
    ("02-projects.png", "#projects"),
    ("03-models.png", "#models"),
]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def find_browser():
    for name in ("google-chrome", "chromium", "chromium-browser", "brave-browser", "brave"):
        p = shutil.which(name)
        if p:
            return p
    sys.exit("shot.py: no Chromium/Chrome/Brave binary found in PATH")


def main():
    port = free_port()
    browser = find_browser()
    srv = subprocess.Popen(
        [sys.executable, str(ROOT / "loop" / "web.py"), "--demo", "--host", "127.0.0.1", "--port", str(port)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    tmp = Path(tempfile.mkdtemp(prefix="issue-triage-shots-"))
    try:
        base = f"http://127.0.0.1:{port}/"
        for _ in range(50):
            try:
                urllib.request.urlopen(base + "api/status", timeout=1).read(64)
                break
            except Exception:
                time.sleep(0.15)
        else:
            sys.exit("shot.py: demo server did not start in time")

        OUT_PNG.parent.mkdir(parents=True, exist_ok=True)
        frames = []
        for fname, frag in VIEWS:
            out = tmp / fname
            for _ in range(4):
                subprocess.run(
                    [browser, "--headless=new", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
                     "--hide-scrollbars", "--window-size=1280,900", "--virtual-time-budget=2500", "--force-dark-mode",
                     f"--screenshot={out}", base + frag],
                    check=True, timeout=25, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                if out.is_file() and out.stat().st_size >= 30000:
                    break
                time.sleep(0.3)
            frames.append(out)

        shutil.copy2(frames[0], OUT_PNG)
        print(f"wrote {OUT_PNG} ({OUT_PNG.stat().st_size // 1024} KB)")
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            lst = tmp / "frames.txt"
            lines = []
            for f in frames:
                lines.append(f"file '{f}'")
                lines.append("duration 2.0")
            lines.append(f"file '{frames[-1]}'")
            lst.write_text("\n".join(lines) + "\n")
            pal = tmp / "palette.png"
            subprocess.run(
                [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                 "-vf", "scale=1280:-1:flags=lanczos,palettegen=max_colors=128", str(pal)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            subprocess.run(
                [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-i", str(pal),
                 "-lavfi", "scale=1280:-1:flags=lanczos[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=3",
                 "-loop", "0", str(OUT_GIF)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            print(f"wrote {OUT_GIF} ({OUT_GIF.stat().st_size // 1024} KB)")
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
