import asyncio
import unittest
from unittest.mock import Mock, AsyncMock, patch
from types import SimpleNamespace as N
from astrbot_plugin_qq_call import audio
from astrbot_plugin_qq_call.bridge import Phone, permitted, private_ok
from astrbot_plugin_qq_call.speech import Scope
from astrbot_plugin_qq_call.dialog import Dialog
from astrbot_plugin_qq_call.main import DuringCall, QQCall
from astrbot.api.message_components import Plain

owner="123456"
bot="54321"
group="633345"
call=dict(id="a",kind="private",direction="incoming",phase="ringing",acceptReady=True,
          media="audio",nativeSceneId=1,callerUid="a",peerIdentitySource="native-invite",
          callerUin=owner,peerUin=owner)
cfg=dict(platform="default",owner=owner,bot=bot,threshold=220,pause_ms=400)
def ev(user=owner,room="",text="你好"):
    return N(get_platform_name=lambda:"aiocqhttp",get_platform_id=lambda:"default",
        get_self_id=lambda:bot,get_group_id=lambda:room,get_sender_id=lambda:user,
        get_message_str=lambda:text.lstrip("/"),get_messages=lambda:[Plain(text)],
        is_private_chat=lambda:not room, unified_msg_origin="default:GroupMessage:"+room,
        should_call_llm=Mock(),stop_event=Mock(),plain_result=lambda x:x)

class Tests(unittest.IsolatedAsyncioTestCase):
    def test_ownership(self):
        self.assertTrue(private_ok(call,owner))
        for x in [{"media":"video"},{"media":"screen"},{"callerUin":None},{"peerUin":"99999"},
                  {"nativeSceneId":3},{"direction":"outgoing"},{"peerIdentitySource":"unknown"}]:
            self.assertFalse(private_ok(call|x,owner))
    def test_vad(self):
        d=audio.Detector()
        quiet=bytes(640)
        sound=b"\xff\x0f"*320
        for f in [quiet]*10+[sound]*2+[quiet]*5+[sound]*5:
            self.assertEqual(d.feed(f)[0],None)
        self.assertEqual(d.feed(sound)[0],"start")
        for _ in range(19):self.assertIsNone(d.feed(quiet)[0])
        self.assertEqual(d.feed(quiet)[0],"end")
    def test_scope(self):
        scope=Scope("default",bot,owner,group)
        self.assertTrue(scope.matches(ev(room=group)))
        for e in (ev(),ev("99999",group),ev(room="61234")):
            self.assertFalse(scope.matches(e))
        g=dict(groupId=group,kind="group",joinBasis={"seq":"1"},direction="outgoing")
        self.assertTrue(permitted(g,scope))
        for x in (dict(creationRequested=True),dict(groupId="61111"),dict(joinBasis=None)):
            self.assertFalse(permitted(g|x,scope))
    def test_filter(self):
        scope=Scope("default",bot,owner,group)
        with patch("astrbot_plugin_qq_call.main.ACTIVE",N(active_here=scope.matches,bot=bot)):
            f=DuringCall(False)
            self.assertTrue(f.filter(ev(room=group),{}))
            for x in (ev(),ev(room=group,text="/语音 列表"),ev(room=group,text="/电话 挂断"),ev("54322",group)):
                self.assertFalse(f.filter(x,{}))
    async def test_owner_only_commands(self):
        app=object.__new__(QQCall)
        app.phone=N(**cfg)
        app.handle=AsyncMock(return_value="ok")
        self.assertEqual([v async for v in app.command(ev("90000",group,"/电话 加入"))],[])
        app.handle.assert_not_called()
        self.assertEqual([v async for v in app.command(ev(owner,group,"/电话 加入"))],["ok"])
    async def test_one_accept(self):
        with patch("astrbot_plugin_qq_call.bridge.Bridge"),patch("astrbot_plugin_qq_call.bridge.Speech") as cls:
            p=Phone(None,cfg,None,Mock())
            p.check=AsyncMock(return_value=True)
            p.online=True
            cls.return_value=N(prepare=AsyncMock(),scope=Scope("default",bot,owner))
            p.bridge.request=AsyncMock(side_effect=[call|dict(callerUin=None),call,call,{"callId":"a"},call,call|dict(phase="ended")])
            for _ in range(4):await p.tick()
            self.assertEqual(sum(x.args[0]=="calls/accept" for x in p.bridge.request.await_args_list),1)
            self.assertIsNone(p.current)
    async def test_group_greeting(self):
        dialog = Dialog(N(scope=Scope("default", bot, owner, group)), cfg, Mock())
        greeted = asyncio.Event()
        dialog.capture = greeted.wait
        dialog.process = greeted.wait
        async def receive(items, epoch):
            self.assertEqual(items, [("hello", "大家好，我加入语音了。这次通话会使用云端语音识别。")])
            greeted.set()
        dialog.respond = receive
        await asyncio.wait_for(dialog.run(), 2)
        self.assertTrue(greeted.is_set())

    async def test_interrupt(self):
        entered=asyncio.Event()
        stopped=asyncio.Event()
        played=[]
        async def play(part):
            played.append(part)
            if part=="第一句。":
                entered.set()
                try:await asyncio.sleep(5)
                finally:stopped.set()
        async def play_stream(parts, stats, played):
            async for name, value in parts:
                await play(value)
                played(name)
        async def words(*args):
            yield "第一句。"
            await entered.wait()
            yield "第二句。"
        s=N(speak=AsyncMock(side_effect=lambda x:x),generate=words)
        s.for_reply=lambda:s.speak
        d=Dialog(s,cfg,Mock())
        with patch.object(audio,"play_stream",play_stream):
            proc=asyncio.create_task(d.process())
            try:
                d.typed("请介绍")
                await asyncio.wait_for(entered.wait(),1)
                d.typed("换个话题",True)
                await asyncio.wait_for(stopped.wait(),.2)
                await asyncio.sleep(.15)
                self.assertEqual(played,["第一句。","换个话题"])
            finally:
                proc.cancel()
                await asyncio.gather(proc,return_exceptions=True)
    async def test_mid_speech(self):
        d=Dialog(N(hear=AsyncMock(return_value="今天")),cfg,Mock())
        d.respond=AsyncMock()
        d.vad.active=True
        p=asyncio.create_task(d.process())
        d.typed("接着说")
        await asyncio.sleep(.2)
        d.respond.assert_not_called()
        d.vad.active=False
        d.inputs.put_nowait(("end",b"x"))
        await asyncio.sleep(.2)
        self.assertEqual(d.respond.await_args.args[0],[("text","接着说"),("voice","今天")])
        p.cancel()
        await asyncio.gather(p,return_exceptions=True)
    async def test_pulse(self):
        if "/tmp/qq-call-audio-check." not in str(audio.SOCKET) or not audio.ready():self.skipTest("no isolated bus")
        async with audio.device(True) as rec:
            await asyncio.wait_for(rec.stdout.readexactly(640),4)
            play=asyncio.create_task(audio.play(bytes(48000*4)))
            await asyncio.sleep(.15)
            self.assertFalse(play.done())
            play.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(play,.4)
    async def test_real_late_stats(self):
        if "/tmp/qq-call-audio-check." not in str(audio.SOCKET) or not audio.ready():
            self.skipTest("no isolated test bus")
        stats=audio.Stats()
        async def slow():
            yield "a", bytes(9600)
            await asyncio.sleep(.65)
            yield "b", bytes(9600)
        completed=[]
        await asyncio.wait_for(audio.play_stream(slow(),stats,completed.append),5)
        self.assertEqual(completed,["a","b"])
        self.assertEqual(stats.late_segments,1)
        self.assertGreater(stats.worst_late_ms,300)
        self.assertEqual(stats.streams,1)
    async def test_real_cancel_awaiting_audio(self):
        if "/tmp/qq-call-audio-check." not in str(audio.SOCKET) or not audio.ready():
            self.skipTest("no isolated test bus")
        entered=asyncio.Event()
        async def slow():
            yield "a", bytes(4800)
            entered.set()
            await asyncio.sleep(10)
        stats=audio.Stats()
        task=asyncio.create_task(audio.play_stream(slow(),stats,lambda _:None))
        await asyncio.wait_for(entered.wait(),1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(task,.5)
    async def test_group_barge_in(self):
        d=Dialog(N(scope=N(group="12345")),cfg,Mock())
        emitted=[]
        async def frames():
            # Short sound burst while speaking must not stop playback.
            for _ in range(8):yield b"\\xff\\x0f"*320
            for _ in range(14):yield bytes(640)
            emitted.append(d.generation)
            for _ in range(17):yield b"\\xff\\x0f"*320
            emitted.append(d.generation)
        task=d.job=asyncio.create_task(asyncio.sleep(10))
        async with d.play_lock:
            with patch.object(audio,"capture",frames):
                await d.capture()
        await asyncio.gather(task,return_exceptions=True)
        self.assertEqual(emitted,[0,1])
        self.assertEqual(d.stats.interruptions,1)
        self.assertEqual(d.vad.short_bursts,1)
        self.assertTrue(task.cancelled())
    async def test_chunk_merge(self):
        async def words(*args):
            for p in ("你好，","我在。","你刚刚","说什么？"):yield p
        s=N(speak=AsyncMock(side_effect=lambda x:x),generate=words)
        s.for_reply=lambda:s.speak
        d=Dialog(s,cfg,Mock())
        async def collect(stream, stats, cb):
            async for part,pcm in stream: cb(part)
        with patch.object(audio,"play_stream",collect):
            await d.respond([("text","我说")],0)
        s.speak.assert_awaited_once_with("你好，我在。你刚刚说什么？")
        self.assertEqual(d.history[-1]["content"],"你好，我在。你刚刚说什么？")
        d.report.assert_not_called()
    async def test_no_empty_stream(self):
        async def nothing():
            if False:yield None
        with patch.object(audio,"device") as dev:
            await audio.play_stream(nothing(),audio.Stats(),Mock())
        dev.assert_not_called()
if __name__=="__main__":unittest.main(verbosity=2)
