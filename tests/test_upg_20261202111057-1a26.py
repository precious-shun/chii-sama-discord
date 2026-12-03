"""Offline test: MP3s whose frame header discord.py rejects can still be copied."""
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
BODY = bytes(413)
ODD = {  # realistic first bytes of valid MP3s
    "mpeg1 crc": b"\xff\xfa\x90\x64" + BODY,
    "mpeg2": b"\xff\xf3\x84\xc4" + BODY,
    "mpeg2 crc": b"\xff\xf2\x84\xc4" + BODY,
    "mpeg2.5": b"\xff\xe3\x18\xc4" + BODY,
}
OGG = b"OggS\x00\x02" + BODY
PLAIN = {"id3": b"ID3\x03\x00" + BODY, "bare": b"\xff\xfb\x90\x64" + BODY}
BAD = {
    "wav": b"RIFF\x24\x00\x00\x00WAVEfmt " + BODY,
    "aac": b"\xff\xf1\x50\x80" + BODY,
    "empty": b"",
    "one byte": b"\xff",
}


class Sound:
    def __init__(self, name, data):
        self.name, self.data = name, data
        self.volume, self.emoji, self.available = 1.0, None, True

    async def read(self):
        return self.data


class Guild:
    def __init__(self, gid, name, sounds=()):
        self.id, self.name, self.sounds, self.emojis = gid, name, list(sounds), []
        self.created = []

    def get_member(self, uid):
        return NS(id=uid)

    async def fetch_soundboard_sounds(self):
        return self.sounds

    async def create_soundboard_sound(self, **kw):
        # the real check that raises "Unsupported audio type given"
        discord.utils._bytes_to_base64_data(kw["sound"], audio=True)
        self.created.append(kw)
        return NS(name=kw["name"])


class Http:
    def __init__(self):
        self.calls = []

    async def request(self, route, **kw):
        self.calls.append((route, kw))
        return {"name": kw["json"]["name"]}


def main():
    everything = {**ODD, **PLAIN, **BAD, "ogg": OGG}
    here = Guild(1, "Home")
    src = Guild(2, "Source", [Sound(n, d) for n, d in everything.items()])
    http = Http()
    msg = NS(guild=here, author=NS(id=7))

    def steal(name):
        return asyncio.run(bot._dispatch_tool_call(
            NS(name="steal_soundboard_sound", args={"sound_name": name}), msg, False, None))

    real = bot.bot
    bot.bot = NS(guilds=[here, src], http=http)
    try:
        for name, data in {**ODD, "ogg": OGG}.items():
            # reproduces the reported failure on the old path
            try:
                discord.utils._bytes_to_base64_data(data, audio=True)
                raise SystemExit(f"{name}: discord.py unexpectedly accepts it")
            except ValueError as e:
                assert "Unsupported audio type given" in str(e), e
            out = steal(name)
            assert out.startswith("Stole"), (name, out)
            route, kw = http.calls[-1]
            assert route.method == "POST" and route.url.endswith("/guilds/1/soundboard-sounds")
            prefix, encoded = kw["json"]["sound"].split(",", 1)
            mime = "audio/ogg" if name == "ogg" else "audio/mpeg"
            assert prefix == f"data:{mime};base64", prefix
            assert base64.b64decode(encoded) == data
            assert kw["json"]["name"] == name
        assert not here.created

        n = len(http.calls)
        for name, data in PLAIN.items():
            assert steal(name).startswith("Stole"), name
            assert here.created[-1]["sound"] == data
        for name in BAD:
            assert steal(name).startswith("Couldn't add"), name
        assert len(http.calls) == n and len(here.created) == len(PLAIN)
    finally:
        bot.bot = real
    print("ok")


if __name__ == "__main__":
    main()
