"""Authenticated local control. No operation for dial, invite or room creation."""
import asyncio
import time
import uuid

import httpx

from . import audio
from .dialog import Dialog
from .speech import Speech, Scope


class BridgeError(Exception):
    pass


class Bridge:
    def __init__(self, directory):
        root = directory / "bridge"
        token = (root / "control.token").read_text().strip()
        if len(token) < 32:
            raise RuntimeError("missing control token")
        self.client = httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds="/opt/napcat-astrbot/logs/.alice-call/control.sock"),
            base_url="http://localhost/v1/", timeout=4.5, trust_env=False,
            headers={"Authorization": "Bearer " + token})

    async def request(self, route, **kwargs):
        if kwargs:
            res = await self.client.post(route, json=dict(requestId=uuid.uuid4().hex, **kwargs))
        else:
            res = await self.client.get(route)
        obj = res.json()
        if not obj.get("ok") or obj.get("protocolVersion") != 1:
            raise BridgeError(obj.get("error", {}).get("code", "BRIDGE"))
        return obj.get("data")


def private_ok(call, owner):
    return bool(owner and call.get("id") and call.get("kind") == "private"
                and call.get("direction") == "incoming" and call.get("media") == "audio"
                and call.get("nativeSceneId") == 1 and call.get("callerUid")
                and call.get("peerIdentitySource") == "native-invite"
                and call.get("callerUin") == owner and call.get("peerUin") == owner)


def permitted(call, scope):
    if scope.group:
        return bool(call.get("kind") == "group" and call.get("joinBasis")
                    and call.get("direction") == "outgoing"
                    and call.get("groupId") == scope.group and not call.get("creationRequested"))
    return private_ok(call, scope.owner)


class Phone:
    def __init__(self, context, config, directory, log):
        self.ctx, self.cfg, self.directory, self.log = context, config, directory, log
        self.bridge = Bridge(directory)
        self.owner = str(config["owner"]).strip()
        self.platform = str(config["platform"])
        self.bot = str(config["bot"]).strip()
        self.lock = asyncio.Lock()
        self.current = self.dialog = self.worker = self.speech = None
        self.online = self.stopping = False
        self.last_check = self.since = 0
        self.last_error = ""
        self.last_accept = None

    def report(self, stage, error):
        self.last_error = stage
        self.log.warning("[alice_call] %s (%s)", stage, type(error).__name__)

    async def check(self):
        caps = await self.bridge.request("capabilities")
        support = caps.get("capabilities", {})
        ok = (self.bot.isdigit() and self.owner.isdigit() and self.owner != self.bot and
              self.bot == caps.get("selfId") and caps.get("selfUid") and audio.ready() and
              all(support.get(op, {}).get("status") == "supported" for op in
                  ("private.accept", "private.hangup", "group.leave")))
        if bool(ok) != self.online:
            self.log.info("[alice_call] bridge ready=%s", bool(ok))
        if ok and not self.online:
            self.last_error = ""
        self.online = bool(ok)
        self.last_check = time.monotonic()
        return self.online

    async def begin(self, scope, invite=None):
        if self.current or self.stopping or not await self.check():
            raise BridgeError("BUSY")
        speech = Speech(self.ctx, self.cfg, self.directory, scope)
        speech.report = self.log.info
        async with asyncio.timeout(6):
            await speech.prepare()
        if scope.group:
            receipt = await self.bridge.request("groups/join", groupId=scope.group)
        else:
            call = await self.bridge.request("calls/current") or {}
            if (not private_ok(call, self.owner) or call.get("id") != invite
                    or not call.get("acceptReady") or call.get("phase") != "ringing"):
                return
            self.last_accept = invite
            receipt = await self.bridge.request("calls/accept", callId=invite)
        call_id = receipt.get("callId")
        if not call_id or (invite and call_id != invite):
            raise BridgeError("STALE_INVITE")
        self.current = call_id
        self.speech = speech
        self.since = time.monotonic()
        self.last_error = ""
        self.log.info("[alice_call] %s requested", "join" if scope.group else "accept")

    async def stop(self, leave):
        key, speech, worker = self.current, self.speech, self.worker
        dialog = self.dialog
        self.current = self.dialog = self.speech = self.worker = None
        if worker:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            if dialog:
                m = dialog.stats
                self.log.info(
                    "[alice_call] audio streams=%d segments=%d underruns=%d "
                    "late_segments=%d max_late_ms=%d voice_interrupts=%d "
                    "short_bursts=%d stt_errors=%d tts_fallbacks=%d tts_anomalies=%d tts_errors=%d",
                    m.streams, m.segments, m.underruns, m.late_segments,
                    m.worst_late_ms, m.interruptions, dialog.vad.short_bursts,
                    m.recognition_errors, speech.fallbacks, speech.rejections, speech.failures)
        if key:
            self.log.info("[alice_call] local audio stopped")
            if leave:
                await self.bridge.request("groups/leave" if speech.scope.group else "calls/hangup",
                                          callId=key)

    async def tick(self):
        now = time.monotonic()
        if now - self.last_check > (12 if self.online else 2):
            await self.check()
        call = await self.bridge.request("calls/current") or {}
        phase = call.get("phase")
        if self.current:
            if call.get("id") != self.current or phase in (None, "ended", "ending"):
                return await self.stop(False)
            if not self.online or phase == "error" or not permitted(call, self.speech.scope):
                return await self.stop(True)
            if phase == "connected":
                if not self.dialog:
                    self.dialog = Dialog(self.speech, self.cfg, self.report)
                    self.worker = asyncio.create_task(self.dialog.run())
                    self.log.info("[alice_call] connected, duplex active")
                elif self.worker.done():
                    if not self.worker.cancelled() and self.worker.exception():
                        self.report("本地音频", self.worker.exception())
                    await self.stop(True)
            elif self.dialog or now - self.since > 35:
                await self.stop(True)
        elif (self.online and phase == "ringing" and call.get("acceptReady") is True
              and self.last_accept != call.get("id") and private_ok(call, self.owner)):
            await self.begin(Scope(self.platform, self.bot, self.owner), call["id"])

    async def watch(self):
        try:
            probe = Speech(self.ctx, self.cfg, self.directory, Scope(self.platform, self.bot, self.owner))
            async with asyncio.timeout(8):
                await probe.prepare()
            self.log.info("[alice_call] private speech ready, models=%d fallback_voice=%s primary_s=%d backup_s=%d",
                          len(probe.models), probe.degraded, probe.timeout, probe.secondary_timeout)
            del probe
        except Exception as exc:
            self.report("电话模型预检", exc)
        while not self.stopping:
            try:
                async with self.lock:
                    await self.tick()
            except Exception as exc:
                if self.online or not self.last_error:
                    self.report("通话桥或音色配置", exc)
                self.online = False
                self.last_check = 0
                async with self.lock:
                    if self.current:
                        try:
                            await self.stop(True)
                        except Exception:
                            pass
            await asyncio.sleep(.32 if self.online else 2)

    def active_here(self, event):
        return bool(self.dialog and not self.dialog.closed and self.speech.scope.matches(event))

    async def shutdown(self, task):
        self.stopping = True
        try:
            async with self.lock:
                try:
                    await self.stop(True)
                except Exception as exc:
                    self.report("结束通话", exc)
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        finally:
            await self.bridge.client.aclose()
