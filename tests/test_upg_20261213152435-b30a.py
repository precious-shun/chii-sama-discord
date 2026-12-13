"""Offline test: Chii-sama knows she can talk in voice (chii_voice speaks her replies) instead of
believing join_voice_channel leaves her mute. Run with CHII_SMOKE=1."""
import asyncio
import os
import sys
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("CHII_SMOKE", "1")

import bot
import chii_voice


def check(cond, msg):
    if not cond:
        print("FAIL:", msg)
        sys.exit(1)
    print("ok:", msg)


# 1) the tool description no longer tells her she can't talk, and explains how speaking works
decl = next(t for t in bot.CHIISAMA_TOOLS.function_declarations if t.name == "join_voice_channel")
desc = decl.description
check("can't talk" not in desc, "join_voice_channel description no longer says she can't talk")
check("out loud" in desc and "introduce yourself" in desc, "description explains replies are spoken aloud")

# 2) fake voice objects
class Perms:
    view_channel = connect = speak = move_members = True

class Chan:
    def __init__(self, cid, name):
        self.id, self.name, self.members, self.user_limit = cid, name, [], 0
    def permissions_for(self, _who):
        return Perms()

class VC:
    def __init__(self, ch):
        self.channel = ch
    def is_connected(self):
        return True
    def is_playing(self):
        return False

vch = Chan(11, "🎤・vocal-training")
other = Chan(12, "lounge")
member_in = NS(id=1, voice=NS(channel=vch), bot=False)
member_out = NS(id=2, voice=None, bot=False)
guild = NS(id=99, me=NS(voice=NS(self_mute=False, self_deaf=True)), voice_client=VC(vch))

orig_key, orig_voice = chii_voice.FISH_KEY, chii_voice.FISH_VOICE
try:
    # voice not configured -> honest "can't talk"
    chii_voice.FISH_KEY, chii_voice.FISH_VOICE = "", ""
    note = bot._voice_speaking_note(member_in, vch)
    check("isn't set up" in note, "no TTS configured -> says voice is unavailable")

    # configured, requester in the channel -> she can talk, reply will be spoken
    chii_voice.FISH_KEY, chii_voice.FISH_VOICE = "k", "v"
    note = bot._voice_speaking_note(member_in, vch)
    check("I CAN talk" in note, "configured + requester present -> tells her she can talk")
    note = bot._voice_speaking_note(member_in, other)
    check("isn't in it" in note, "requester elsewhere -> explains only people in the channel hear her")

    # the real join path (already connected branch) carries the note
    res = asyncio.run(bot._join_voice(guild, member_in, "", False))
    check(res.startswith("Already in") and "I CAN talk" in res, f"_join_voice result tells her she can talk: {res!r}")
    res = asyncio.run(bot._join_voice(guild, member_out, "", False))
    check("isn't in a voice channel" in res, "requester not in voice still handled")

    # and chii_voice will actually speak her reply to that message afterwards
    msg = NS(guild=guild, author=member_in)
    check(chii_voice.should_speak(msg) is True, "chii_voice.should_speak is True after join for the requester")
    check(chii_voice.should_speak(NS(guild=guild, author=member_out)) is False, "not spoken for someone outside voice")
finally:
    chii_voice.FISH_KEY, chii_voice.FISH_VOICE = orig_key, orig_voice

print("all passed")
