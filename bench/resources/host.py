# /// script
# requires-python = ">=3.11"
# dependencies = ["websockets==17.4"]
# ///
"""Measure a release PTY host on macOS. Run: uv run host.py /path/to/westerm raw"""
import asyncio
import base64
import json
import os
from pathlib import Path
import shlex
import struct
import subprocess
import sys
import tempfile
import time
import tty
import zlib

from urllib.parse import urlencode

from websockets.asyncio.client import unix_connect

WIDTH, HEIGHT = 1920, 1080
FRAMES, FPS = 120, 30
DIMENSIONS = dict(cols=160, rows=60, width=WIDTH, height=HEIGHT)


def picture(index):
    tile = bytes(v for x in range(64) for v in (x * 4, 180 * index, 160, 255))
    return tile * (WIDTH * HEIGHT // 64)


def draw():
    """A deterministic editor fixture. Alternate two full-screen Kitty placements."""
    tty.setraw(0)
    for index in (0, 1):
        encoded = base64.b64encode(zlib.compress(picture(index)))
        for at in range(0, len(encoded), 4096):
            keys = f"a=t,f=32,s={WIDTH},v={HEIGHT},o=z,i={index + 1},q=2," if at == 0 else ""
            more = int(at + 4096 < len(encoded))
            sys.stdout.buffer.write(f"\x1b_G{keys}m={more};".encode() + encoded[at:at + 4096] + b"\x1b\\")
    sys.stdout.buffer.write(b"BENCH_READY")
    sys.stdout.buffer.flush()
    frame = 0
    while os.read(0, 1):
        print(f"\x1b[?2026h\x1b[H\x1b_Ga=p,i={1 + frame % 2},p=1,q=2;\x1b\\\x1b[?2026l", end="", flush=True)
        frame += 1


def usage(helper, pid):
    cpu, energy, peak, _ = subprocess.check_output([helper, str(pid)], text=True).split()
    return float(cpu), int(energy), int(peak)


async def send(ws, **message):
    await ws.send(json.dumps(message))


async def attach(folder, name, kind, extra=""):
    query = f"session={name}&kind={kind}&cols=160&rows=60&width={WIDTH}&height={HEIGHT}{extra}"
    query += "&" + urlencode({"cwd": str(folder)})
    ws = await unix_connect(str(folder / "host.sock"), f"ws://localhost/session?{query}",
                            compression=None, max_size=16 << 20)
    await send(ws, type="resize", **DIMENSIONS)
    assert json.loads(await ws.recv())["type"] == "ready"
    return ws


async def pixels(folder, codec, sample):
    async with asyncio.timeout(30):
        ws = await attach(folder, "seditor", "editor", "&pixels=" + codec)
        ready = b""
        while b"BENCH_READY" not in ready:
            msg = await ws.recv()
            if isinstance(msg, bytes) and msg[0] == 0:
                ready += msg[1:]
                await send(ws, type="ack", bytes=len(msg) - 1)
    expected = [zlib.crc32(picture(i)) for i in (0, 1)]
    warmup = 10
    for i in range(warmup + FRAMES):
        if i == warmup:
            start = sample()
            clock = time.monotonic()
        await send(ws, type="input", data=".")
        async with asyncio.timeout(10):
            while True:
                msg = await ws.recv()
                if isinstance(msg, bytes) and msg[0] == 1:
                    break
                if isinstance(msg, bytes):
                    await send(ws, type="ack", bytes=len(msg) - 1)
        kind, flags, w, h, count, x, y, rw, rh, size = struct.unpack_from("<BB7HI", msg)
        assert (kind, flags, w, h, count, x, y, rw, rh, size) == (
            1, int(codec == "deflate"), WIDTH, HEIGHT, 1, 0, 0, WIDTH, HEIGHT, len(msg) - 20)
        data = memoryview(msg)[20:]
        if flags:
            data = zlib.decompress(data, -15)
        assert zlib.crc32(data) == expected[i % 2]
        await send(ws, type="painted")
        if i >= warmup:
            await asyncio.sleep(max(0, clock + (i - warmup + 1) / FPS - time.monotonic()))
    return start, sample(), time.monotonic() - clock


async def idle(folder, sample):
    # A silent foreground executable named codex exercises the actual agent poll.
    (folder / "codex").symlink_to("/bin/sleep")
    sockets = []
    for i in range(8):
        ws = await attach(folder, f"sagent{i}", "shell")
        sockets.append(ws)
        command = "awk 'BEGIN {for(i=0;i<60;i++) printf \"%0150d\\n\",i}'; " + shlex.quote(str(folder / "codex")) + " 60\r"
        await send(ws, type="input", data=command)
    async def wait_for_agent(ws):
        while True:
            msg = await ws.recv()
            if isinstance(msg, bytes):
                await send(ws, type="ack", bytes=len(msg))
            else:
                event = json.loads(msg)
                if event["type"] == "agent" and (event.get("agent") or {}).get("kind") == "codex":
                    return
    await asyncio.wait_for(asyncio.gather(*(wait_for_agent(ws) for ws in sockets)), 15)
    await asyncio.sleep(4)  # Let the initial disk snapshot and foreground detection finish.
    start = sample()
    clock = time.monotonic()
    await asyncio.sleep(10)
    return start, sample(), time.monotonic() - clock


async def replay(folder, sample):
    ws = await attach(folder, "shistory", "shell")
    command = """PS1=''; awk 'BEGIN {for(i=0;i<5100;i++) printf "%0150d\\n",i}'; printf "END_%s" HISTORY\r"""
    await send(ws, type="input", data=command)

    async def read_history(ws):
        output = bytearray()
        async with asyncio.timeout(15):
            while b"END_HISTORY" not in output[-65560:]:
                msg = await ws.recv()
                if isinstance(msg, bytes):
                    output.extend(msg)
                    await send(ws, type="ack", bytes=len(msg))
        return output

    await read_history(ws)
    await ws.close()
    await asyncio.sleep(4)  # Exclude the first save from the timed reconnects.
    reference = None
    for i in range(22):
        if i == 2:
            start, clock = sample(), time.monotonic()
        ws = await attach(folder, "shistory", "shell")
        data = await read_history(ws)
        assert len(data) > 750_000 and b"0000005099" in data
        checksum = zlib.crc32(data)
        if reference is None:
            reference = checksum
        assert checksum == reference
        await ws.close()
        if i >= 2:
            await asyncio.sleep(max(0, clock + (i - 1) / 4 - time.monotonic()))
    return start, sample(), time.monotonic() - clock


async def run(binary, scenario):
    with tempfile.TemporaryDirectory(prefix="westerm-bench-", dir="/tmp") as temp:
        folder = Path(temp)
        helper = folder / "usage"
        subprocess.run(["cc", "-O2", Path(__file__).with_name("macos-usage.c"), "-o", helper], check=True)
        editor = folder / "tode"
        editor.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, str(Path(__file__).resolve()), "--draw"]) + "\n")
        editor.chmod(0o755)
        # Skip login profiles so the benchmark always invokes its own editor.
        shell = folder / "sh"
        shell.write_text('#!/bin/sh\nif [ "$1" = "-l" ]; then shift; fi\nexec /bin/sh "$@"\n')
        shell.chmod(0o755)
        env = dict(os.environ, WESTERM_STATE_DIR=temp, SHELL=str(shell), PATH=f"{temp}:/usr/bin:/bin")
        host = subprocess.Popen([binary, "host"], env=env, cwd=folder, stdout=subprocess.DEVNULL)
        try:
            async with asyncio.timeout(10):
                while not (folder / "host.sock").exists():
                    if host.poll() is not None:
                        raise RuntimeError("Host exited during startup")
                    await asyncio.sleep(0.05)
            def sample():
                return usage(helper, host.pid)
            if scenario == "idle":
                result = await idle(folder, sample)
            elif scenario == "replay":
                result = await replay(folder, sample)
            else:
                result = await pixels(folder, scenario, sample)
            start, end, seconds = result
            joules = (end[1] - start[1]) / 1e9
            print(json.dumps(dict(scenario=scenario, seconds=seconds, cpu_ms=end[0]-start[0],
                                  joules=joules, mean_watts=joules/seconds, peak_MiB=end[2]/2**20)))
        finally:
            host.terminate()
            try:
                host.wait(timeout=5)
            except subprocess.TimeoutExpired:
                host.kill()
                host.wait()


if __name__ == "__main__":
    if sys.argv[1:] == ["--draw"]:
        draw()
    elif len(sys.argv) == 3 and sys.argv[2] in ("idle", "replay", "raw", "deflate"):
        asyncio.run(run(Path(sys.argv[1]).resolve(), sys.argv[2]))
    else:
        sys.exit("Usage: uv run host.py /path/to/westerm idle|replay|raw|deflate")
