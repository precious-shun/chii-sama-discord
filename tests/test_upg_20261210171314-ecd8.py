"""Offline test: Chii-sama can join / leave voice channels through her tools.

Run: CHII_SMOKE=1 python tests/test_upg_20261210171314-ecd8.py
"""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("CHII_SMOKE", "1")

import discord  # noqa: E402
import bot  # noqa: E402


class Perms:
    def __init__(self, connect=True, view=True, move=False):
        self.connect = connect
        self.view_channel = view
        self.move_members = move


class Member:
    def __init__(self, mid, name, *, is_bot=False, voice_channel=None):
        self.id = mid
        self.name = self.display_name = name
        self.bot = is_bot
        self.voice = types.SimpleNamespace(channel=voice_channel) if voice_channel else None


class Chan:
    def __init__(self, guild, cid, name, ctype, *, user_limit=0, deny=()):
        self.guild, self.id, self.name, self.type = guild, cid, name, ctype
        self.user_limit = user_limit
        self.members = []
        self.deny = set(deny)  # member ids without Connect
        self.connect_calls = []

    def permissions_for(self, who):
        return Perms(connect=who.id not in self.deny)

    async def connect(self, *, timeout, reconnect, self_deaf=False, self_mute=False):
        self.connect_calls.append(self_deaf)
        vc = VC(self.guild, self)
        self.guild.voice_client = vc
        self.members.append(self.guild.me)
        return vc


class VC:
    def __init__(self, guild, channel, playing=False):
        self.guild, self.channel, self.playing = guild, channel, playing
        self.connected = True

    def is_connected(self):
        return self.connected

    def is_playing(self):
        return self.playing

    async def move_to(self, ch):
        self.channel.members.remove(self.guild.me)
        self.channel = ch
        ch.members.append(self.guild.me)

    async def disconnect(self, *, force=False):
        self.connected = False
        self.channel.members.remove(self.guild.me)
        self.guild.voice_client = None


class Guild:
    def __init__(self):
        self.id = 4242
        self.me = Member(1, "Chii-sama", is_bot=True)
        self.voice_client = None
        V, T = discord.ChannelType.voice, discord.ChannelType.text
        self.text_pz = Chan(self, 10, "position-zero-chat", T)
        self.pz = Chan(self, 11, "🎤・position-zero", V)
        self.lounge = Chan(self, 12, "lounge vc", V)
        self.secret = Chan(self, 13, "secret vc", V, deny={77})
        self.stage = Chan(self, 14, "Stage of Dreams", discord.ChannelType.stage_voice)
        self.channels = [self.text_pz, self.pz, self.lounge, self.secret, self.stage]


def run(coro):
    return asyncio.run(coro)


def main():
    # Voice-only resolution: 'position zero' must hit the emoji voice channel,
    # not the text channel that also contains those words.
    g = Guild()
    ch, err = bot._find_channel_by_name(g, "position zero", voice_only=True)
    assert ch is g.pz, (ch, err)
    ch, err = bot._find_channel_by_name(g, "stage of dreams", voice_only=True)
    assert ch is g.stage, (ch, err)
    ch, err = bot._find_channel_by_name(g, "moon room", voice_only=True)
    assert ch is None and "voice channel" in err and "list_channels" in err, err
    # Non-voice behaviour unchanged.
    ch, _ = bot._find_channel_by_name(g, "position-zero-chat")
    assert ch is g.text_pz

    # The original request: join position zero by name from a text channel.
    boneca = Member(77, "requester")
    res = run(bot._join_voice(g, boneca, "position zero", False))
    print("join:", res)
    assert res.startswith("Joined 🎤・position-zero"), res
    assert g.pz.connect_calls == [True], "must connect self-deafened"
    assert g.voice_client.channel is g.pz
    assert "Already in" in run(bot._join_voice(g, boneca, "position zero", False))

    # Unknown channel / no name while not in voice -> honest reasons.
    assert "Couldn't find" in run(bot._join_voice(g, boneca, "moon room", False))
    assert "isn't in a voice channel" in run(bot._join_voice(g, boneca, "", False))
    # Requester can't access the channel themselves.
    assert "can't connect" in run(bot._join_voice(g, boneca, "secret vc", False))

    # Someone else is with her in position zero: a non-admin outsider can't move her.
    friend = Member(88, "friend", voice_channel=g.pz)
    g.pz.members.append(friend)
    res = run(bot._join_voice(g, boneca, "lounge", False))
    assert "only an admin" in res and g.voice_client.channel is g.pz, res
    # An admin can.
    res = run(bot._join_voice(g, boneca, "lounge", True))
    assert res.startswith("Moved from 🎤・position-zero to lounge vc"), res
    assert g.voice_client.channel is g.lounge

    # Empty name joins the requester's own channel (move, since lounge is empty of humans).
    me_in_stage = Member(99, "stage person", voice_channel=g.stage)
    g.stage.members.append(me_in_stage)
    res = run(bot._join_voice(g, me_in_stage, "", False))
    assert "Stage of Dreams" in res and g.voice_client.channel is g.stage, res

    # Leave: an outsider can't kick her while someone is with her; the occupant can.
    assert "Only someone" in run(bot._leave_voice(g, boneca, False))
    fake_music = types.ModuleType("music")
    player = types.SimpleNamespace(queue=[1, 2], current="song")
    fake_music._get_player = lambda gid: player
    sys.modules.setdefault("music", fake_music)
    res = run(bot._leave_voice(g, me_in_stage, False))
    assert res.startswith("Left Stage of Dreams"), res
    assert g.voice_client is None
    if sys.modules["music"] is fake_music:
        assert player.queue == [] and player.current is None
    assert "not in a voice channel" in run(bot._leave_voice(g, boneca, False))
    assert "DMs" in run(bot._join_voice(None, boneca, "x", False))

    # Dispatch wiring.
    msg = types.SimpleNamespace(guild=g, author=boneca, channel=g.text_pz, id=5)
    call = types.SimpleNamespace(name="join_voice_channel", args={"channel_name": "position zero"})

    async def dispatch_then_idle():
        bot._VOICE_IDLE_SECONDS = 0.05
        r = await bot._dispatch_tool_call(call, msg, False, None)
        assert r.startswith("Joined 🎤・position-zero"), r
        # Nobody human there -> idle timer was started and disconnects her.
        assert g.id in bot._voice_idle_tasks
        await asyncio.sleep(0.2)
        assert g.voice_client is None, "should auto-leave an empty channel"
        assert g.id not in bot._voice_idle_tasks
        # A human present cancels the timer.
        await bot._dispatch_tool_call(call, msg, False, None)
        g.pz.members.append(boneca)
        boneca.voice = types.SimpleNamespace(channel=g.pz)
        bot._schedule_voice_idle_check(g)
        assert g.id not in bot._voice_idle_tasks
        await asyncio.sleep(0.1)
        assert g.voice_client is not None
        r = await bot._dispatch_tool_call(
            types.SimpleNamespace(name="leave_voice_channel", args={}), msg, False, None)
        assert r.startswith("Left"), r

    g.pz.members = []
    asyncio.run(dispatch_then_idle())

    # CHIISAMA_TOOLS is a google.generativeai Tool, not a list.
    names = {fd.name for fd in bot.CHIISAMA_TOOLS.function_declarations}
    assert {"join_voice_channel", "leave_voice_channel"} <= names, "tools not declared"
    print("OK")


if __name__ == "__main__":
    main()
    sys.exit(0)
