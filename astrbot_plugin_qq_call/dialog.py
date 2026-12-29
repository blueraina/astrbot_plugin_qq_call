"""One short-lived dialogue per verified, connected call."""
import asyncio
import re
import time
from contextlib import aclosing
from . import audio


def chunks(buffer, final=False):
    parts = []
    while buffer:
        match = re.search(r"[。！？!?；\n]|(?<=.{23})[，,、：]", buffer)
        if not match and len(buffer) < 52 and not final:
            break
        pos = min(52, match.end() if match else len(buffer))
        if pos == 52:
            # Avoid cutting a single word or phrase at the fixed length boundary.
            pause = max(buffer.rfind(c, 18, pos) for c in "，、, ：")
            if pause >= 18:
                pos = pause + 1
        phrase = buffer[:pos].strip()
        buffer = buffer[pos:]
        if phrase and re.search(r"\w", phrase):
            parts.append(phrase)
    return parts, buffer


class Dialog:
    def __init__(self, speech, config, report):
        self.speech, self.report = speech, report
        self.vad = audio.Detector(config["threshold"], config["pause_ms"])
        self.inputs = asyncio.Queue(maxsize=10)
        self.history = []
        self.waiting = []
        self.job = None
        self.generation = 0
        self.stats = audio.Stats()
        self.onset = 17 if getattr(getattr(speech, "scope", None), "group", "") else 12
        self.tasks = set()
        self.play_lock = asyncio.Lock()
        self.closed = False
        self.read_mode = False
        self.backchannel = config.get("backchannel", True)
        self.cue = None
        self.cue_job = None
        self.last_cue = -100.0
        self.started = 0.0

    async def brief_ack(self, epoch):
        # A single quiet acknowledgement for a long, uninterrupted monologue.
        # It never suspends recognition or triggers the text model.
        try:
            if not self.cue:
                self.cue = await self.speech.ack()
                if not self.cue:
                    return
            if (self.vad.active and self.vad.off < 6 and epoch == self.generation
                    and not self.closed and not self.play_lock.locked()):
                async with self.play_lock:
                    if len(self.cue) < 48000 * 1.6:
                        await audio.play(audio.audioop.mul(self.cue, 2, .55))
        except Exception:
            pass

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def interrupt(self):
        self.generation += 1
        if self.cue_job and not self.cue_job.done():
            self.cue_job.cancel()
        self.cue_job = None
        if self.job and not self.job.done():
            self.job.cancel()
        self.job = None

    def change_voice(self, binding):
        self.interrupt()
        self.cue = None
        self.speech.binding = binding
        self.speech.guard.recent.clear()
        self.speech.degraded = False
        self.speech.last_reason = ""
        self.speech.last_route = ""

    def typed(self, text, read=False):
        if self.closed or not text.strip() or self.inputs.full():
            return False
        self.interrupt()
        self.inputs.put_nowait(("read" if read or self.read_mode else "text", text[:500]))
        return True

    async def capture(self):
        async with aclosing(audio.capture()) as stream:
            async for frame in stream:
                answering = self.job is not None and not self.job.done()
                state, clip = self.vad.feed(frame, self.onset if answering else 6)
                if state == "start":
                    if self.play_lock.locked():
                        self.stats.interruptions += 1
                    self.interrupt()
                    self.started = time.monotonic()
                elif (not clip and self.backchannel and self.vad.active and
                      not self.speech.scope.group and not self.cue_job and
                      time.monotonic() - self.started > 5.2 and
                      time.monotonic() - self.last_cue > 40):
                    self.last_cue = time.monotonic()
                    self.cue_job = self.spawn(self.brief_ack(self.generation))
                elif clip:
                    if self.inputs.full():
                        raise RuntimeError("voice backlog")
                    self.inputs.put_nowait((state, clip))

    async def process(self):
        while True:
            kind, item = await self.inputs.get()
            if kind in ("more", "end"):
                try:
                    async with asyncio.timeout(9):
                        item = await self.speech.hear(item)
                except Exception as exc:
                    self.stats.recognition_errors += 1
                    self.report("识别", exc)
                    item = ""
                if item:
                    self.waiting.append(("voice", item))
            else:
                self.waiting.append((kind, item))
            self.waiting = self.waiting[-8:]
            if self.vad.active or kind == "more" or not self.inputs.empty() or not self.waiting:
                continue
            # Let a typing burst or a quick mid-sentence continuation coalesce.
            await asyncio.sleep(.12 if kind == "text" else .04)
            if self.vad.active or not self.inputs.empty():
                continue
            self.interrupt()
            pending, self.waiting = self.waiting, []
            self.job = self.spawn(self.respond(pending, self.generation))

    async def words(self, items):
        if items[-1][0] == "read":
            for kind, text in items:
                if kind == "read":
                    yield text
            return
        if items[-1][0] == "hello":
            yield items[-1][1]
            return
        prompt = "\n".join(("打字：" if k == "text" else "语音：") + v for k, v in items)
        past = self.history[-14:]
        self.history = past + [{"role": "user", "content": prompt}]
        if past and past[-1]["role"] == "user":
            prompt = past[-1]["content"] + "\n" + prompt
            past = past[:-1]
            self.history = past + [{"role": "user", "content": prompt[-1800:]}]
        buf = ""
        async with aclosing(self.speech.generate(past, prompt[-1800:])) as stream:
            async for step in stream:
                buf += step
                if "<等>" in buf:
                    return
                parts, buf = chunks(buf)
                for part in parts:
                    yield part
        for part in chunks(buf, True)[0]:
            yield part

    async def respond(self, items, epoch):
        # Three bounded stages. Synthesis of the next clause overlaps playback.
        text = asyncio.Queue(3)
        ready = asyncio.Queue(1)
        async def produce():
            count = 0
            async with aclosing(self.words(items)) as it:
                async for part in it:
                    if items[-1][0] != "read":
                        part = re.sub(r"[*_#~\x60]|<[^>]*>", "", part)
                    for chunk in chunks(part, True)[0]:
                        await text.put(chunk)
                        count += len(chunk)
                    if count >= 160 and items[-1][0] != "read":
                        break
            await text.put(None)

        async def render():
            # Give the LLM a short window to finish a natural sentence. This
            # avoids starting a separate TTS request for every short clause.
            loop = asyncio.get_running_loop()
            synthesize = self.speech.for_reply()
            part = await text.get()
            while part is not None:
                deadline = loop.time() + .12
                extra = ""
                while len(part) < 48 and loop.time() < deadline:
                    try:
                        async with asyncio.timeout_at(deadline):
                            extra = await text.get()
                    except TimeoutError:
                        break
                    if extra is None or len(part) + len(extra) > 64:
                        break
                    part += extra
                    extra = ""
                pcm = await synthesize(part)
                await ready.put((part, pcm))
                part = await text.get() if extra == "" else extra
            await ready.put(None)

        async def packets(first):
            item = first
            while item is not None:
                if epoch != self.generation or self.closed or self.vad.active:
                    raise asyncio.CancelledError()
                yield item
                item = await ready.get()

        async def output():
            spoken = ""
            def completed(part):
                nonlocal spoken
                if epoch != self.generation or self.closed:
                    return
                if not spoken:
                    self.history.append({"role": "assistant", "content": ""})
                spoken += part
                self.history[-1]["content"] = spoken
                self.history = self.history[-15:]

            first = await ready.get()
            if first is not None:
                async with self.play_lock:
                    async with aclosing(packets(first)) as stream:
                        await audio.play_stream(stream, self.stats, completed)
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(produce())
                group.create_task(render())
                group.create_task(output())
        except ExceptionGroup as exc:
            self.report("对话或播放", exc.exceptions[0])

    async def run(self):
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(self.capture())
                group.create_task(self.process())
                await asyncio.sleep(.25)
                if self.generation == 0 and not self.closed:
                    greeting = ("大家好，我加入语音了。这次通话会使用云端语音识别。"
                                if self.speech.scope.group else "喂，我在，听得见吗？")
                    self.job = self.spawn(self.respond([("hello", greeting)], 0))
        finally:
            self.closed = True
            self.interrupt()
            tasks = list(self.tasks)
            await asyncio.gather(*tasks, return_exceptions=True)
            self.cue = None
            self.history.clear()
            self.waiting.clear()
