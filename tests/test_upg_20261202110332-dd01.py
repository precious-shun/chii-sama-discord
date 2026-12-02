"""Offline test: listing soundboard sounds and copying one from another server."""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("CHII_SMOKE", "1")

import discord
import bot

NS = types.SimpleNamespace


def http_error(cls, status, code):
    return cls(NS(status=status, reason="test"), {"code": code, "message": "nope"})


class Sound:
    def __init__(self, name, volume=1.0, emoji=None, available=True):
        self.name, self.volume, self.emoji, self.available = name, volume, emoji, available

    async def read(self):
        return b"audio:" + self.name.encode()


class Guild:
    def __init__(self, gid, name, sounds=(), members=(), emojis=()):
        self.id, self.name, self.sounds = gid, name, list(sounds)
        self.members_, self.emojis = set(members), list(emojis)
        self.premium_tier, self.created, self.fail = 0, [], None

    def get_member(self, uid):
        return None  # member cache is empty without the members intent

    async def fetch_member(self, uid):
        if uid in self.members_:
            return NS(id=uid)
        raise http_error(discord.NotFound, 404, 10007)

    async def fetch_soundboard_sounds(self):
        return self.sounds

    async def create_soundboard_sound(self, **kw):
        if self.fail:
            raise self.fail
        self.created.append(kw)
        s = Sound(kw["name"], kw["volume"], kw["emoji"])
        self.sounds.append(s)
        return s


def setup():
    foreign = discord.PartialEmoji(name="kek", id=123456789012345678)
    here = Guild(1, "Home", [Sound("airhorn")])
    src = Guild(2, "Ace & Deuce", [
        Sound("Bonk", 0.5, discord.PartialEmoji(name="\U0001F528")),
        Sound("laugh one", 0.8, foreign), Sound("laugh two"),
        Sound("airhorn"), Sound("gone", available=False)], members=[7])
    private = Guild(3, "Hidden Club", [Sound("secret")], members=[99])
    fake = NS(guilds=[here, src, private])
    return here, fake, NS(guild=here, author=NS(id=7))


def dispatch(msg, name, **args):
    return asyncio.run(bot._dispatch_tool_call(NS(name=name, args=args), msg, False, None))


def main():
    here, fake, msg = setup()
    real = bot.bot
    bot.bot = fake
    try:
        out = dispatch(msg, "list_soundboard_sounds")
        assert "1/8" in out and "airhorn" in out, out
        out = dispatch(msg, "list_soundboard_sounds", source_server="ace and deuce")
        assert "Bonk" in out and "50%" in out and "unavailable" in out, out

        # servers the asker isn't in are neither readable nor named
        out = dispatch(msg, "list_soundboard_sounds", source_server="Hidden Club")
        assert "secret" not in out and "Shared servers: Ace & Deuce." in out, out
        out = dispatch(msg, "steal_soundboard_sound", sound_name="secret")
        assert out.startswith("No usable sound"), out

        out = dispatch(msg, "steal_soundboard_sound", sound_name="bonk", source_server="Ace & Deuce")
        assert out.startswith("Stole"), out
        kw = here.created[-1]
        assert kw["sound"] == b"audio:Bonk" and kw["volume"] == 0.5 and kw["emoji"].name == "\U0001F528", kw

        # same name, ambiguity, unavailable, typo
        assert "already has" in dispatch(msg, "steal_soundboard_sound", sound_name="airhorn")
        assert "Several" in dispatch(msg, "steal_soundboard_sound", sound_name="laugh")
        assert "No usable" in dispatch(msg, "steal_soundboard_sound", sound_name="gone")
        assert "laugh one" in dispatch(msg, "steal_soundboard_sound", sound_name="laughh onee")
        assert len(here.created) == 1

        # foreign custom emoji dropped; overrides applied and clamped
        out = dispatch(msg, "steal_soundboard_sound", sound_name="laugh one", new_name="x", volume="3")
        assert "without its emoji" in out, out
        kw = here.created[-1]
        assert kw["emoji"] is None and kw["volume"] == 1.0 and kw["name"] == "x_", kw
        assert "number" in dispatch(msg, "steal_soundboard_sound", sound_name="laugh two", volume="loud")

        # full soundboard / missing permission
        here.fail = http_error(discord.HTTPException, 400, 30045)
        assert "full" in dispatch(msg, "steal_soundboard_sound", sound_name="laugh two")
        here.fail = http_error(discord.Forbidden, 403, 50013)
        assert "Create Expressions" in dispatch(msg, "steal_soundboard_sound", sound_name="laugh two")
    finally:
        bot.bot = real
    # the discord.py calls this relies on exist
    for attr in ("fetch_soundboard_sounds", "create_soundboard_sound"):
        assert hasattr(discord.Guild, attr), attr
    assert hasattr(discord.SoundboardSound, "read")
    print("ok")


if __name__ == "__main__":
    main()
