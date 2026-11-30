# /// script
# requires-python = ">=3.11"
# dependencies = ["playwright==1.65.2"]
# ///
"""Run an isolated Westerm web dashboard in Google Chrome on macOS."""
import base64
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
import zlib

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent


def animate():
    # Two 640 × 360 pictures. Change the top placement 20 times per second.
    for i in (0, 1):
        image = base64.b64encode(zlib.compress(bytes([i * 255, 0, 255, 255]) * (640 * 360)))
        sys.stdout.buffer.write(f"\x1b_Ga=t,f=32,o=z,i={i+1},s=640,v=360,q=2;".encode() + image + b"\x1b\\")
    i = 0
    while True:
        print(f"\x1b[?2026h\x1b[H\x1b_Ga=p,i={i % 2 + 1},p=1,q=2;\x1b\\\x1b[?2026l", end="", flush=True)
        i += 1
        time.sleep(0.05)


def run(binary, folder):
    meter = folder / "meter"
    subprocess.run(["cc", "-O2", HERE / "macos-usage.c", "-o", meter], check=True)
    shell = folder / "sh"
    shell.write_text('#!/bin/sh\nif [ "$1" = "-l" ]; then shift; fi\nexec /bin/sh "$@"\n')
    shell.chmod(0o755)
    fixture = folder / "terminal-browser"
    fixture.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, str(Path(__file__).resolve()), "--animate"]) + "\n")
    fixture.chmod(0o755)
    env = dict(os.environ, WESTERM_STATE_DIR=str(folder), SHELL=str(shell), PATH=f"{folder}:/usr/bin:/bin")
    subprocess.run([sys.executable, HERE.parent / "pixel/e2e-layout.py", folder, "http://localhost:3000", "sbench1"],
                   check=True, stdout=subprocess.DEVNULL)
    log = folder / "server.log"
    with log.open("w") as output:
        server = subprocess.Popen([binary, "serve", "--port", "0"], env=env, cwd=folder, stdout=output, stderr=output)
    try:
        for _ in range(200):
            text = log.read_text()
            url = re.search(r"> westerm: (http://127.0.0.1:\d+)", text)
            host = re.search(r"pty host .* started \(pid (\d+)\)", text)
            if url and host:
                break
            time.sleep(0.05)
        else:
            raise RuntimeError("Dashboard did not start")
        with sync_playwright() as play:
            browser = play.chromium.launch(channel="chrome", headless=True)
            try:
                page = browser.new_page(viewport={"width": 1100, "height": 800}, locale="en-US")
                page.goto(url[1], wait_until="domcontentloaded")
                page.wait_for_function("window.__westermStats?.pixelUpdates >= 12", timeout=30000)
                single_browser = browser.new_browser_cdp_session()

                def sample():
                    processes = single_browser.send("SystemInfo.getProcessInfo")["processInfo"]
                    pids = {server.pid, int(host[1])} | {p["id"] for p in processes if p["id"] > 0}
                    entries = []
                    for pid in sorted(pids):
                        cpu, nj, _, mem = subprocess.check_output([meter, str(pid)], text=True).split()
                        entries.append((float(cpu), int(nj), int(mem)))
                    return pids, [sum(values) for values in zip(*entries)]

                metric = "window.__westermStats.pixelUpdates"
                for hidden in (False, True):
                    if hidden:
                        # Control visibility without freezing JavaScript or the frame producer.
                        page.evaluate("""() => {
                            Object.defineProperty(document, "visibilityState", {configurable:true, value:"hidden"});
                            document.dispatchEvent(new Event("visibilitychange"));
                        }""")
                    page.wait_for_timeout(1000)
                    initial, start = sample()
                    frames = page.evaluate(metric)
                    clock = time.monotonic()
                    page.wait_for_timeout(5000)
                    frames = page.evaluate(metric) - frames
                    final, end = sample()
                    seconds = time.monotonic() - clock
                    if initial != final:
                        raise RuntimeError("Chrome process set changed during the sample")
                    print(json.dumps(dict(scenario="hidden" if hidden else "visible", updates=frames,
                                          seconds=seconds, cpu_ms=end[0]-start[0],
                                          mean_watts=(end[1]-start[1])/1e9/seconds, footprint_MiB=end[2]/2**20)), flush=True)
                page.evaluate("""() => { delete document.visibilityState; document.dispatchEvent(new Event("visibilitychange")); }""")
                frames = page.evaluate(metric)
                page.wait_for_function("n => window.__westermStats.pixelUpdates >= n + 10", arg=frames, timeout=5000)
            finally:
                browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)
        subprocess.run([binary, "stop"], env=env, cwd=folder, stdout=subprocess.DEVNULL, check=True, timeout=10)


if __name__ == "__main__":
    if sys.argv[1:] == ["--animate"]:
        animate()
    elif len(sys.argv) == 2:
        with tempfile.TemporaryDirectory(prefix="westerm-ui-", dir="/tmp") as temp:
            run(Path(sys.argv[1]).resolve(), Path(temp))
    else:
        sys.exit("Usage: uv run dashboard.py /path/to/westerm")
