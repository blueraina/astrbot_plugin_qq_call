"""Adapt enabled AstrBot providers and the user's existing per-chat voice catalog."""
import asyncio
import time
import re
import tempfile
from importlib import import_module
from pathlib import Path

from .audio import decode_voice, encode_clip
from .quality import AbnormalAudio, ToneGuard, measure

RULES = """
你正在参加实时 QQ 语音通话。沿用当前会话的人格设定，未设定名字时不要自行取名。像朋友打电话那样说话，直接接着刚才的话聊。
文字和声音来自同一场通话。对方能随时打断你，优先回应最新的更正。不要复述转写或消息标签。
第一句尽量短并用句号收尾。一次只说一个重点，通常一两句，问问题时给对方留出说话的机会。可以自然接话、偶尔追问或停顿，
不要每次都提问。对方还没说完、在自言自语、说等一下、只听到背景声、群友在互相聊天时，
可以只输出 <等>。不要编造听到的内容。只写能直接念的口语，不用表情、动作、括号和 Markdown。
无法发图片或执行工具，别声称执行过操作。语音不代表任何身份，群聊里不要透露私聊和内部信息。
"""


class Scope:
    def __init__(self, platform, bot, owner, group="", umo=""):
        self.platform, self.bot, self.owner, self.group = platform, bot, owner, group
        peer = "GroupMessage:" + group if group else "FriendMessage:" + owner
        self.unified_msg_origin = umo or platform + ":" + peer

    def get_self_id(self): return self.bot
    def get_group_id(self): return self.group
    def get_platform_id(self): return self.platform
    def get_sender_id(self): return self.owner
    def is_private_chat(self): return not self.group

    def matches(self, event):
        return (event.get_platform_name() == "aiocqhttp" and
                event.get_platform_id() == self.platform and
                str(event.get_self_id()) == self.bot and
                str(event.get_sender_id()) == self.owner and
                str(event.get_group_id() or "") == self.group and
                bool(event.is_private_chat()) == (not self.group))


class Voices:
    def __init__(self, context, data):
        star = context.get_registered_star("astrbot_plugin_voice_reply")
        if not star or not star.activated or not star.star_cls:
            raise RuntimeError("voice_reply not running")
        package = star.module.__package__
        prefs = import_module(".preferences", package)
        self.engine = import_module(".voices", package).Voices(context)
        self.chat_scope = prefs.chat_scope
        self.store = prefs.Preferences(data)
        self.shared = star.star_cls.store

    async def select(self, event, value):
        key, label = self.chat_scope(event)
        if value == "默认":
            self.store.select(key, None)
            return label + "电话已恢复跟随 /语音。"
        if not re.fullmatch(r"[1-9]\d{0,5}", value):
            return "用 /语音 列表 查看编号，/电话 音色 3 选择，/电话 音色 默认 恢复。"
        catalog = self.shared.read(key)[1]
        if catalog:
            self.store.catalog(key, catalog)
        name = await self.engine.select(event, key, self.store, int(value))
        return label + "电话音色已切换到 " + name

    async def bind(self, scope, default):
        key, _ = self.chat_scope(scope)
        choice = self.store.read(key)[0] or self.shared.read(key)[0]
        if choice is None and default:
            return await self.default(scope, default)
        return await self.engine.bind(scope, choice)

    async def default(self, scope, name):
        if name not in self.engine.routes:
            raise RuntimeError("missing TTS route")
        chan = await self.engine.channels.resolve(self.engine.app, scope, name)
        return chan, chan.choose({})

    async def synth(self, binding, text, timeout=12):
        channel, voice = binding
        with tempfile.TemporaryDirectory(prefix="qq-call-speech-", dir="/dev/shm") as folder:
            path = Path(folder) / "voice.wav"
            opts = dict(language="auto", timeout_seconds=timeout)
            if channel.provider is None:
                video = import_module(".video_voice", self.engine.package)
                async with video.legacy_speech_writer(
                    self.engine.app.context.get_config(), channel.id, voice, 120, **opts
                ) as writer:
                    await writer(text, path)
            else:
                await channel.audio(text, voice, path, 120,
                                    self.engine.app._video_renderer_path(), **opts)
            return await asyncio.to_thread(decode_voice, path)


def seconds(cfg, key, default):
    try:
        return max(1, min(60, int(cfg.get(key, default))))
    except (TypeError, ValueError, OverflowError):
        return default


def reason(exc):
    if isinstance(exc, AbnormalAudio):
        return str(exc)
    for _ in range(6):
        if not exc:
            break
        if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower():
            return "timeout"
        exc = exc.__cause__ or exc.__context__
    return "provider_error"


class Speech:
    def __init__(self, context, config, data, scope):
        self.context, self.cfg, self.scope = context, config, scope
        self.voices = Voices(context, data)
        self.stt = context.get_provider_by_id(config["stt"])
        self.models = [p for name in dict.fromkeys([config["model"], config["fallback"]])
                       if name and (p := context.get_provider_by_id(name))]
        if not self.stt or not self.models:
            raise RuntimeError("provider unavailable")
        self.prompt = RULES
        self.timeout = seconds(config, "tts_timeout_seconds", 12)
        self.secondary_timeout = seconds(config, "backup_timeout_seconds", 8)
        self.guard = ToneGuard()
        self.binding = None
        self.degraded = False
        self.fallbacks = self.rejections = self.failures = 0
        self.last_reason = ""
        self.last_route = ""
        self.report = None

    async def preferred(self):
        return await self.voices.bind(self.scope, self.cfg["default_tts"])

    async def alternate(self, primary):
        channel, voice = await self.voices.default(self.scope, self.cfg["default_tts"])
        if channel.kind == "mimo_tts_api" and channel.model == "mimo-v2.5-tts":
            voice = self.cfg.get("backup_voice", "冰糖")
            if voice not in ("冰糖", "茉莉"):
                voice = "冰糖"
            if primary and (primary[0].id, primary[1]) == (channel.id, voice):
                voice = "茉莉" if voice == "冰糖" else "冰糖"
            if voice not in dict(channel.voices):
                raise RuntimeError("backup voice unavailable")
        if primary and (primary[0].id, primary[1]) == (channel.id, voice):
            raise RuntimeError("duplicate fallback")
        return channel, voice

    async def prepare(self):
        try:
            self.binding = await self.preferred()
        except Exception:
            # Keep the saved preference. Retry binding at the next reply.
            self.binding = None
            await self.alternate(None)
            self.degraded = True
        umo = self.scope.unified_msg_origin
        pm = self.context.persona_manager
        cm = self.context.conversation_manager
        conv_id = await cm.get_curr_conversation_id(umo)
        conv = await cm.get_conversation(umo, conv_id) if conv_id else None
        _, persona, _, _ = await pm.resolve_selected_persona(
            umo=umo, conversation_persona_id=getattr(conv, "persona_id", None),
            platform_name="aiocqhttp", provider_settings=self.context.get_config(umo).get("provider_settings", {}))
        self.prompt = ((persona or {}).get("prompt") or "") + RULES
        if self.scope.group:
            self.prompt += "\n群通话是混音，不能识别发言人。仅在被问到或适合插话时回应。"

    async def hear(self, clip):
        wav = encode_clip(clip)
        for attempt in range(2):
            try:
                async with asyncio.timeout(4.2):
                    result = await self.stt.client.with_options(max_retries=0, timeout=4).audio.transcriptions.create(
                        model=self.stt.get_model(), file=("speech.wav", wav, "audio/wav"))
                return re.sub(r"<\|[^|]*\|>", "", result.text or "").strip()[:800]
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                if attempt or (status is not None and status < 500):
                    raise
                await asyncio.sleep(.15)

    async def checked(self, binding, text, limit):
        pcm = await self.voices.synth(binding, text, limit)
        if self.cfg.get("tone_guard", True):
            summary = await asyncio.to_thread(measure, pcm)
            self.guard.check((binding[0].id, binding[1]), summary)
        return pcm

    async def ack(self):
        # Background acknowledgements are optional. Never cache a backup voice
        # or let a failed acknowledgement switch the main speech channel.
        if self.binding is None:
            return None
        async with asyncio.timeout(min(3, self.timeout)):
            return await self.checked(self.binding, "嗯哼。", min(3, self.timeout))

    def for_reply(self):
        # Each response (including multiple clauses) has its own fallback state.
        backup = None

        async def render(text):
            nonlocal backup
            started = time.monotonic()
            if backup is None:
                try:
                    async with asyncio.timeout(self.timeout):
                        if self.binding is None:
                            self.binding = await self.preferred()
                        pcm = await self.checked(self.binding, text, self.timeout)
                    self.degraded = False
                    self.last_reason = ""
                    self.last_route = self.binding[0].kind
                    self.note("primary", self.last_route, "ok", started)
                    return pcm
                except Exception as exc:
                    self.last_reason = reason(exc)
                    self.rejections += int(isinstance(exc, AbnormalAudio))
                    self.fallbacks += 1
                    self.note("primary", self.binding[0].kind if self.binding else "unbound",
                              self.last_reason, started)
            started = time.monotonic()
            try:
                async with asyncio.timeout(self.secondary_timeout):
                    if backup is None:
                        backup = await self.alternate(self.binding)
                    pcm = await self.checked(backup, text, self.secondary_timeout)
                self.degraded = True
                self.last_route = backup[0].kind
                self.note("backup", self.last_route, "ok", started)
                return pcm
            except Exception as exc:
                self.failures += 1
                self.rejections += int(isinstance(exc, AbnormalAudio))
                self.note("backup", backup[0].kind if backup else "unbound", reason(exc), started)
                raise
        return render

    def note(self, route, kind, result, started):
        if self.report:
            self.report("[qq_call] tts route=%s kind=%s result=%s ms=%d",
                        route, kind, result, int(1000*(time.monotonic()-started)))

    async def speak(self, text):
        return await self.for_reply()(text)

    async def generate(self, history, prompt):
        for index, model in enumerate(self.models):
            sent = False
            try:
                async with asyncio.timeout(12 if index else 8):
                    async for chunk in model.text_chat_stream(
                        prompt=prompt, contexts=[dict(m) for m in history], system_prompt=self.prompt,
                        request_max_retries=0):
                        part = chunk.completion_text
                        if part and (chunk.is_chunk or not sent):
                            sent = True
                            yield part
                if sent:
                    return
            except Exception:
                if sent or index == len(self.models) - 1:
                    raise
        raise RuntimeError("no speech response")
