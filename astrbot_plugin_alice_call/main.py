"""QQ calls controlled exclusively by one configured QQ owner."""
import asyncio
import json
import re

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Plain, At
from astrbot.api.star import Context, Star, StarTools, register

from .bridge import Phone, BridgeError
from .speech import Scope, Voices, seconds

NAME = "astrbot_plugin_alice_call"
ACTIVE = None
HELP = ("📞 Alice 电话\n直接给我打 QQ 语音电话即可。\n"
        "群里先发起语音，再发 /电话 加入\n"
        "/电话 挂断 · /电话 状态\n"
        "/语音 列表 · /电话 音色 3 · /电话 音色 默认\n"
        "通话时直接打字，我会用声音回答。\n"
        "/电话 读 内容 · /电话 朗读 开 或 关\n"
        "群通话使用混合音频和云端识别，请先告知参与者。")


class DuringCall(filter.CustomFilter):
    def filter(self, event, cfg):
        if not ACTIVE or not ACTIVE.active_here(event):
            return False
        parts = event.get_messages()
        if not all(isinstance(p, Plain) or (isinstance(p, At) and
                   str(p.qq) == ACTIVE.bot) for p in parts):
            return False
        text = "".join(p.text for p in parts if isinstance(p, Plain)).strip()
        prefixes = tuple(x for x in cfg.get("wake_prefix", []) if x) + ("/", "／")
        return bool(text and not text.startswith(prefixes) and
                    not re.match(r"^电话(\s|$)", event.get_message_str().strip()))


@register(NAME, "蓝语", "Alice QQ 私人来电、群通话与通话中打字", "1.0.2")
class AliceCall(Star):
    def __init__(self, context: Context, config: dict):
        super().__init__(context)
        self.cfg = dict(config)
        self.data = StarTools.get_data_dir(NAME)
        self.phone = None
        self.task = None

    async def initialize(self):
        global ACTIVE
        pin = self.data / "bridge" / "accounts.json"
        if not pin.is_file():
            logger.warning("[alice_call] 未配置本机通话桥，保持关闭")
            return
        accounts = json.loads(pin.read_text())
        for k in ("owner", "bot", "platform"):
            self.cfg[k] = str(accounts[k])
        if not all(re.fullmatch("[1-9][0-9]{4,15}", self.cfg[k]) for k in ("owner", "bot")):
            raise ValueError("QQ 账户未配置")
        self.cfg["threshold"] = max(60, min(4000, int(self.cfg["threshold"])))
        self.cfg["pause_ms"] = max(220, min(1200, int(self.cfg["pause_ms"])))
        self.phone = Phone(self.context, self.cfg, self.data, logger)
        ACTIVE = self.phone
        self.task = asyncio.create_task(self.phone.watch())

    async def terminate(self):
        global ACTIVE
        if ACTIVE is self.phone:
            ACTIVE = None
        if self.phone:
            await self.phone.shutdown(self.task)

    @filter.custom_filter(DuringCall, False, priority=900)
    async def typed(self, event: AstrMessageEvent):
        if self.phone and self.phone.active_here(event):
            text = "".join(p.text for p in event.get_messages() if isinstance(p, Plain)).strip()
            if self.phone.dialog.typed(text):
                event.should_call_llm(True)
                event.stop_event()

    @filter.command("电话", priority=950)
    async def command(self, event: AstrMessageEvent):
        """仅主人可用。/电话 加入、挂断、状态、音色、读、朗读。"""
        phone = self.phone
        event.should_call_llm(True)
        if (not phone or event.get_platform_name() != "aiocqhttp" or
                event.get_platform_id() != phone.platform or str(event.get_self_id()) != phone.bot
                or str(event.get_sender_id()) != phone.owner):
            event.stop_event()
            return
        parts = event.get_message_str().strip().split(maxsplit=1)
        arg = parts[1].strip() if len(parts) > 1 else ""
        try:
            result = await self.handle(event, arg)
        except BridgeError as exc:
            code = str(exc)
            if code in ("GROUP_NOT_ACTIVE", "STALE_GROUP_ACTIVITY", "CAPABILITY_UNAVAILABLE"):
                result = "还没收到本群正在通话的新通知。请在群语音开始后一分钟内再发 /电话 加入。"
            elif code in ("BUSY", "CALL_STATE_CONFLICT"):
                result = "当前通话占用中，或语音服务还未就绪。"
            else:
                result = "QQ 未确认这次操作，请用 /电话 状态 查看。"
        except Exception as exc:
            phone.report("指令", exc)
            result = "电话服务暂不可用，请检查通话桥、音色编号或模型设置。"
        if result:
            yield event.plain_result(result)
        event.stop_event()

    async def handle(self, event, arg):
        p = self.phone
        group = str(event.get_group_id() or "")
        if arg in ("状态", ""):
            if not arg:
                return HELP
            state = "待机" if p.online else "通话桥未就绪"
            if p.current:
                state = "通话占用中"
                if p.speech.scope.matches(event):
                    state = "通话中" if p.dialog else "连接中"
                    if p.speech.degraded:
                        state += " · 最近使用备用音色"
                    if p.speech.last_reason:
                        cause = {"timeout": "合成超时", "pitch_drop": "音调异常",
                                 "clipping": "削波", "silent": "无声"}.get(
                                     p.speech.last_reason, "合成异常")
                        state += "（" + cause + "）"
                    if p.dialog and p.dialog.read_mode:
                        state += " · 逐字朗读"
            detail = (" · 最近异常在" + p.last_error if p.last_error else "")
            return (f"📞 {state}{detail}\n"
                    f"⏱ 合成超时　主音色 {seconds(p.cfg, 'tts_timeout_seconds', 12)} 秒"
                    f" · 备用 {seconds(p.cfg, 'backup_timeout_seconds', 8)} 秒")
        if arg.startswith("音色"):
            voices = Voices(self.context, self.data)
            result = await voices.select(event, arg[2:].strip())
            speech = p.speech
            if (speech and speech.scope.matches(event) and
                    re.fullmatch(r"默认|[1-9]\d{0,5}", arg[2:].strip())):
                binding = await voices.bind(speech.scope, p.cfg["default_tts"])
                if p.speech is speech:
                    if p.dialog:
                        p.dialog.change_voice(binding)
                    else:
                        speech.binding = binding
                        speech.degraded = False
            return result
        if arg == "加入":
            if not group.isdigit() or event.is_private_chat():
                return "请在已发起语音的群里发送 /电话 加入。"
            async with p.lock:
                await p.begin(Scope(p.platform, p.bot, p.owner, group, str(event.unified_msg_origin)))
            return "🎧 正在加入本群语音。通话会使用云端识别，请知悉。"
        if arg in ("挂断", "退出"):
            async with p.lock:
                if not p.current or (group and not p.speech.scope.matches(event)):
                    return "当前没有可结束的通话。"
                await p.stop(True)
            return "📞 已停止收音和播放，已请求 QQ 挂断。"
        if not p.active_here(event):
            return "请先在当前聊天接通电话。"
        if arg in ("朗读 开", "朗读 关"):
            p.dialog.read_mode = arg.endswith("开")
            return "🔊 接下来逐字朗读你的消息。" if p.dialog.read_mode else "🎙️ 已恢复语音对话。"
        if arg.startswith("读 ") and arg[2:].strip():
            return None if p.dialog.typed(arg[2:].strip(), True) else "稍后再试。"
        return HELP
