import unittest
from types import SimpleNamespace as N
from unittest.mock import patch, Mock, AsyncMock
import asyncio
import math
import struct
from astrbot_plugin_qq_call.speech import Speech,seconds
from astrbot_plugin_qq_call.quality import ToneGuard,AbnormalAudio,measure

def tone(hz):
    return b"".join(struct.pack("<h",int(8200*math.sin(2*math.pi*hz*i/24000)))
                    for i in range(24000))

class Quality(unittest.TestCase):
    def test_pitch(self):
        guard=ToneGuard()
        for v in (240,222,205,166):
            guard.check("same",measure(tone(v)))
        with self.assertRaisesRegex(AbnormalAudio,"pitch_drop"):
            guard.check("same",measure(tone(110)))
        guard.check("different",measure(tone(110)))

    def test_invalid(self):
        for pcm in [b"",b"x",bytes(48000),b"\xff\x7f"*24000]:
            with self.assertRaises(AbnormalAudio):
                measure(pcm)

class Voices(unittest.IsolatedAsyncioTestCase):
    def new(self,**kw):
        c=dict(model="a",fallback="",stt="a",default_tts="mimo_tts",
               tone_guard=False,tts_timeout_seconds=18,backup_timeout_seconds=6)
        c.update(kw)
        with patch("astrbot_plugin_qq_call.speech.Voices") as factory:
            s=Speech(Mock(),c,None,Mock())
        s.binding=(N(id="fish",kind="fish"),"selected")
        s.voices.default=AsyncMock(return_value=(N(
            id="mimo_tts",kind="mimo_tts_api",model="mimo-v2.5-tts",
            voices=[("冰糖",None),("茉莉",None)]),"mimo_default"))
        s.report=Mock()
        return s
    async def test_call_persona_follows_conversation(self):
        speech = self.new()
        speech.scope = N(unified_msg_origin="default:GroupMessage:12345", group="12345")
        speech.preferred = AsyncMock(return_value=speech.binding)
        manager = speech.context.conversation_manager
        manager.get_curr_conversation_id = AsyncMock(return_value="current")
        manager.get_conversation = AsyncMock(return_value=N(persona_id="reader"))
        resolve = AsyncMock(return_value=(None, {"prompt": "你是小书。"}, None, None))
        speech.context.persona_manager.resolve_selected_persona = resolve
        await speech.prepare()
        self.assertEqual(resolve.await_args.kwargs["conversation_persona_id"], "reader")
        self.assertTrue(speech.prompt.startswith("你是小书。"))
        self.assertIn("群通话是混音", speech.prompt)
        resolve.return_value = (None, None, None, None)
        speech.scope = N(unified_msg_origin="default:FriendMessage:123456", group="")
        await speech.prepare()
        self.assertNotIn("小书", speech.prompt)
        self.assertNotIn("群通话是混音", speech.prompt)
        self.assertIn("未设定名字时不要自行取名", speech.prompt)

    async def test_single_reply(self):
        s=self.new(backup_voice="茉莉")
        orig=s.binding
        s.voices.synth=AsyncMock(side_effect=[TimeoutError(),b"b",b"b",b"a"])
        turn=s.for_reply()
        self.assertEqual(await turn("1"),b"b")
        self.assertEqual(await turn("2"),b"b")
        self.assertIs(s.binding,orig)
        self.assertEqual(s.last_reason,"timeout")
        self.assertTrue(s.degraded)
        self.assertEqual(await s.for_reply()("3"),b"a")
        self.assertFalse(s.degraded)
        self.assertEqual([(c.args[0][1],c.args[2]) for c in s.voices.synth.await_args_list],
                         [("selected",18),("茉莉",6),("茉莉",6),("selected",18)])
        self.assertEqual(s.fallbacks,1)

    async def test_real_timeout(self):
        s=self.new(tts_timeout_seconds=1)
        async def slow(binding,text,limit):
            if binding==s.binding:await asyncio.sleep(10)
            return b"backup"
        s.voices.synth=slow
        self.assertEqual(await asyncio.wait_for(s.speak("hi"),2),b"backup")
        self.assertEqual(s.last_reason,"timeout")
        self.assertEqual(seconds({"x":65},"x",1),60)
        self.assertEqual(seconds({"x":0},"x",8),1)
        self.assertEqual(seconds({"x":"?"},"x",8),8)

    async def test_interruption_no_fallback(self):
        s=self.new()
        s.voices.synth=AsyncMock(side_effect=asyncio.CancelledError())
        with self.assertRaises(asyncio.CancelledError):await s.speak("stop")
        s.voices.default.assert_not_awaited()
        self.assertEqual(s.fallbacks,0)

    async def test_no_sticky_ack(self):
        s=self.new()
        s.voices.synth=AsyncMock(side_effect=TimeoutError())
        with self.assertRaises(TimeoutError):await s.ack()
        s.voices.default.assert_not_awaited()
        from astrbot_plugin_qq_call.dialog import Dialog
        d=Dialog(s,dict(threshold=230,pause_ms=340),Mock())
        d.cue=b"old"
        d.change_voice((N(id="new"),"new"))
        self.assertIsNone(d.cue)

    async def test_primary_and_backup_failure(self):
        s=self.new()
        s.voices.synth=AsyncMock(side_effect=[RuntimeError(),TimeoutError(),b"ok"])
        with self.assertRaises(TimeoutError):await s.speak("first")
        self.assertEqual(s.failures,1)
        self.assertEqual(await s.speak("second"),b"ok")

    async def test_bad_signal_falls_back_once(self):
        s=self.new(tone_guard=True)
        s.voices.synth=AsyncMock(side_effect=[tone(240),tone(115),tone(260),tone(220)])
        self.assertEqual(await s.speak("sample1"),tone(240))
        self.assertEqual(await s.speak("sample2"),tone(260))
        self.assertEqual(s.last_reason,"pitch_drop")
        self.assertEqual(s.rejections,1)
        self.assertEqual(await s.speak("sample3"),tone(220))
        self.assertNotIn("sample",str(s.report.call_args_list))
if __name__=="__main__":unittest.main(verbosity=2)
