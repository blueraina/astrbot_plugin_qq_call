"""Full-duplex PCM on a private PulseAudio server. Never use host defaults."""
import asyncio
import audioop
import io
import os
import wave
from collections import deque
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

BASE = Path("/opt/alice-rtc/pulse/usr")
LIB = BASE / "lib/x86_64-linux-gnu"
SOCKET = Path("/run/alice-rtc/native")
FRAME = 640  # 20 ms, signed 16-bit mono at 16 kHz


def encode_clip(data):
    output = io.BytesIO()
    with wave.open(output, "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", ""))
        f.writeframes(data)
    return output.getvalue()


def decode_voice(path):
    with wave.open(str(path), "rb") as f:
        channels, width, rate, length = f.getparams()[:4]
        if channels not in (1, 2) or width != 2 or not 8000 <= rate <= 96000 or not 0 < length <= rate * 90:
            raise ValueError("unexpected voice format")
        data = f.readframes(length)
        if len(data) != length * channels * width:
            raise ValueError("truncated voice data")
    if channels == 2:
        data = audioop.tomono(data, 2, .5, .5)
    if rate != 24000:
        data = audioop.ratecv(data, 2, 1, rate, 24000, None)[0]
    return data


class Detector:
    """Onset and endpoint hysteresis. Continuous speech is transcribed in pieces."""
    def __init__(self, threshold=230, pause=400):
        self.threshold = threshold
        self.pause = pause // 20
        self.noise = 30
        self.pre = deque(maxlen=28)
        self.short_bursts = 0
        self.frames = []
        self.on = self.off = 0
        self.active = False

    def feed(self, frame, onset=6):
        rms = audioop.rms(frame, 2)
        voiced = rms > max(self.threshold * (.65 if self.active else 1), self.noise * 2.8)
        if not self.active:
            self.pre.append(frame)
            if not voiced:
                self.noise = min(self.threshold * 2, self.noise * .98 + rms * .02)
            # During a reply, keep a longer pre-roll so the first syllable
            # survives while we distinguish an interruption from a short sound.
            if not voiced and self.on >= 6 and onset > 6 and self.off == 0:
                self.short_bursts += 1
            self.off = 0 if voiced else self.off + 1
            self.on = self.on + 1 if voiced else max(0, self.on - 2)
            if self.on >= onset:
                self.active = True
                self.frames = list(self.pre)
                self.pre.clear()
                self.off = 0
                return "start", None
            return None, None
        self.frames.append(frame)
        self.off = 0 if voiced else self.off + 1
        end = self.off >= self.pause
        if end or len(self.frames) >= 600:
            clip = b"".join(self.frames)
            self.frames.clear()
            if end:
                self.active = False
                self.on = 0
            return ("end" if end else "more"), clip
        return None, None


def ready():
    return SOCKET.is_socket() and all(os.access(BASE / "bin" / name, os.X_OK)
                                      for name in ("parec", "pacat"))


@asynccontextmanager
async def device(record):
    if not ready():
        raise RuntimeError("isolated PulseAudio unavailable")
    cmd, dev, rate = (("parec", "speaker.monitor", 16000) if record
                      else ("pacat", "mic", 24000))
    env = {"PATH": "/usr/bin:/bin", "LD_LIBRARY_PATH": f"{LIB}:{LIB}/pulseaudio",
           "PULSE_SERVER": "unix:" + str(SOCKET), "HOME": "/nonexistent"}
    pipe, null = asyncio.subprocess.PIPE, asyncio.subprocess.DEVNULL
    # Use a longer playback queue without delaying the capture/VAD path.
    timing = (["--latency-msec=40"] if record else
              ["--latency-msec=120", "--process-time-msec=20", "--verbose"])
    env["LC_ALL"] = "C"
    spawn = asyncio.create_task(asyncio.create_subprocess_exec(
        str(BASE / "bin" / cmd), "-d", "koishi_rtc_qq_" + dev,
        "--rate=" + str(rate), "--channels=1", "--format=s16le", "--raw",
        *timing, "--client-name=AliceCall", env=env,
        stdin=null if record else pipe, stdout=pipe if record else null, stderr=null if record else pipe))
    try:
        proc = await asyncio.shield(spawn)
        yield proc
    finally:
        proc = await spawn
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.communicate()


async def capture():
    async with device(True) as proc:
        while True:
            yield await proc.stdout.readexactly(FRAME)


@dataclass
class Stats:
    streams: int = 0
    segments: int = 0
    underruns: int = 0
    late_segments: int = 0
    worst_late_ms: int = 0
    interruptions: int = 0
    recognition_errors: int = 0


async def play_stream(parts, stats, played):
    """Keep the same Pulse input open across all ready parts of a reply."""
    first = await anext(parts, None)
    if first is None:
        return
    loop = asyncio.get_running_loop()
    async with device(False) as proc:
        stats.streams += 1
        proc.stdin.transport.set_write_buffer_limits(high=5760, low=1920)
        finishing = False
        async def diagnostics():
            tail = b""
            # Pacat verbose diagnostics stay in memory. Never log raw output.
            needle = b"stream underrun"
            while block := await proc.stderr.read(2048):
                raw = tail + block.lower()
                if not finishing:
                    stats.underruns += raw.count(needle)
                tail = raw[-(len(needle)-1):]

        monitor = asyncio.create_task(diagnostics())
        end = None
        pending = deque()

        def commit(drained=False):
            while pending and (drained or loop.time() >= pending[0][0]):
                played(pending.popleft()[1])

        try:
            item = first
            while item is not None:
                tag, pcm = item
                if not pcm or len(pcm) % 2:
                    raise ValueError("invalid PCM frame")
                now = loop.time()
                commit()
                if end is not None and now - end > .060:
                    stats.late_segments += 1
                    stats.worst_late_ms = max(stats.worst_late_ms, int((now-end)*1000))
                end = max(now, end or now) + len(pcm) / 48000
                stats.segments += 1
                pending.append((end + .12, tag))
                proc.stdin.write(pcm)
                async with asyncio.timeout(len(pcm) / 48000 + 4):
                    await proc.stdin.drain()
                commit()
                item = await anext(parts, None)
            finishing = True
            proc.stdin.close()
            async with asyncio.timeout(max(0, end - loop.time()) + 5):
                await proc.stdin.wait_closed()
                if await proc.wait():
                    raise RuntimeError("playback failed")
            commit(True)
        finally:
            commit()
            monitor.cancel()
            with suppress(asyncio.CancelledError):
                await monitor


async def play(pcm):
    async def one():
        yield None, pcm
    await play_stream(one(), Stats(), lambda _: None)
