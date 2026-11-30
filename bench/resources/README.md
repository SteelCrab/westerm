# PTY host resource benchmark

Build two release binaries with the same toolchain and lockfile. In each checkout, run `npm ci` and `npm run build`. Keep each `native/target/release/westerm` executable at a separate path.

On Apple silicon with macOS, the Command Line Tools and uv, run the same copy of this driver against both binaries. These commands measure local pixel updates.

```sh
uv run bench/resources/host.py /path/to/before raw
uv run bench/resources/host.py /path/to/after raw
```

| Argument | Work per sample |
| --- | --- |
| `raw` or `deflate` | An editor fixture alternates two opaque, full-screen 1920 × 1080 Kitty placements. After 10 warm-up frames, the viewer requests 120 frames at a target of 30 Hz. It checks the rectangle header and the CRC of every decoded frame before acknowledging it. |
| `idle` | Eight 160 × 60 shells run a silent foreground process named `codex`. The viewer waits for all eight agent notifications and the initial save, then samples ten seconds. |
| `replay` | A 160 × 60 shell prints 5,100 rows. After the initial save and two warm-up reconnects, the viewer reattaches 20 times at a target of four times per second. It verifies the final row and a matching replay checksum each time. |

Each invocation starts a fresh release host with a private state folder and connects over its normal Unix WebSocket. The viewer, editor fixture, and foreground commands run in separate processes.

The driver reports the host's user plus system CPU time in milliseconds. Average CPU power is the change in macOS process energy (`ri_energy_nj`) divided by elapsed seconds. Peak memory is the host's lifetime maximum physical footprint in MiB, including startup and warm-up. For repeated comparisons, alternate the order of the binaries and compare the median for each metric.

## Dashboard and browser

With Google Chrome installed, run the web dashboard against each release.

```sh
uv run bench/resources/dashboard.py /path/to/before
uv run bench/resources/dashboard.py /path/to/after
```

A real dashboard and a fresh headless Chrome instance show a 640 × 360 animation in one browser pane. The fixture alternates two images at 20 Hz. The driver measures five seconds with the document visible, then five seconds with the Page Visibility API reporting a hidden document. JavaScript and the producer keep running. Switching back to visible must deliver ten more updates.

CPU time and average CPU power cover the dashboard, PTY host and processes reported by that Chrome instance. Memory is the sum of their physical footprints at the end of each interval. The test also reports how many pixel updates reached the page. The fixture and benchmark driver are separate processes.
