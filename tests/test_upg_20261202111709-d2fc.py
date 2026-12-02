"""Offline test: OGG sounds are uploaded untouched through the API; MP3 is unchanged."""
import asyncio
import base64
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("CHII_SMOKE", "1")

import discord
import bot

NS = types.SimpleNamespace
OGG = b"OggS\x00\x02" + bytes(range(256))
MP3 = b"ID3" + bytes(range(256))


def http_error(cls, status, code):
    return cls(NS(status=status, reason="test"), {"code": code, "message": "nope"})


class Sound:
    def __init__(self, name, data, volume=1.0, emoji=None):
        self.name, self.data, self.volume, self.emoji = name, data, volume, emoji
        self.available = True

    async def read(self):
        return self.data


class Guild:
    def __init__(self, gid, name, sounds=(), emojis=()):
        self.id, self.name, self.sounds, self.emojis = gid, name, list(sounds), list(emojis)
        self.created = []

    def get_member(self, uid):
        return NS(id=uid)

    async def fetch_soundboard_sounds(self):
        return self.sounds

    async def create_soundboard_sound(self, **kw):
        self.created.append(kw)
        return NS(name=kw["name"])


class Http:
    def __init__(self):
        self.calls, self.fail = [], None

    async def request(self, route, **kw):
        if self.fail:
            raise self.fail
        self.calls.append((route, kw))
        return {"name": kw["json"]["name"]}


def main():
    own = discord.PartialEmoji(name="own", id=123456789012345678)
    here = Guild(1, "Home", emojis=[own])
    src = Guild(2, "Source", [
        Sound("boing", OGG, 0.5, discord.PartialEmoji(name="\U0001F528")),
        Sound("ding", OGG, 0.8, own),
        Sound("plain", OGG),
        Sound("classic", MP3)])
    http = Http()
    msg = NS(guild=here, author=NS(id=7))

    def steal(**args):
        return asyncio.run(bot._dispatch_tool_call(
            NS(name="steal_soundboard_sound", args=args), msg, False, None))

    real = bot.bot
    bot.bot = NS(guilds=[here, src], http=http)
    try:
        out = steal(sound_name="boing")
        assert out.startswith("Stole") and "'boing'" in out, out
        route, kw = http.calls[-1]
        assert route.method == "POST", route.method
        assert route.url.endswith("/guilds/1/soundboard-sounds"), route.url
        body = kw["json"]
        prefix, encoded = body["sound"].split(",", 1)
        assert prefix == "data:audio/ogg;base64", prefix
        assert base64.b64decode(encoded) == OGG  # byte for byte, not converted
        assert body["volume"] == 0.5 and body["emoji_name"] == "\U0001F528", body
        assert "emoji_id" not in body and kw["reason"], kw

        steal(sound_name="ding")
        body = http.calls[-1][1]["json"]
        assert body["emoji_id"] == str(own.id) and "emoji_name" not in body, body

        steal(sound_name="plain")
        body = http.calls[-1][1]["json"]
        assert "emoji_id" not in body and "emoji_name" not in body, body

        # overrides, including an emoji given as text and a volume of 0
        steal(sound_name="plain", new_name="other", emoji="\U0001F514", volume=0)
        body = http.calls[-1][1]["json"]
        assert (body["name"], body["volume"], body["emoji_name"]) == ("other", 0.0, "\U0001F514"), body
        assert not here.created

        # MP3 still goes through discord.py
        n = len(http.calls)
        assert steal(sound_name="classic").startswith("Stole")
        assert here.created[-1]["sound"] == MP3 and len(http.calls) == n

        # API errors keep their friendly messages
        http.fail = http_error(discord.HTTPException, 400, 30045)
        assert "full" in steal(sound_name="plain")
        http.fail = http_error(discord.Forbidden, 403, 50013)
        assert "Create Expressions" in steal(sound_name="plain")
    finally:
        bot.bot = real
    print("ok")


if __name__ == "__main__":
    main()
