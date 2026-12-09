"""Offline test: list_channels + rename_channel can rename/move any channel or category.

Run: CHII_SMOKE=1 python tests/test_upg_20261209161236-7da8.py
"""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("CHII_SMOKE", "1")

import discord  # noqa: E402
import bot  # noqa: E402

CT = discord.ChannelType
BUCKET = {CT.text: 0, CT.news: 0, CT.forum: 0, CT.voice: 2, CT.stage_voice: 2, CT.category: 4}


class Overwrite:
    def __init__(self, view=None):
        self.view_channel = view


class FakeHTTP:
    def __init__(self, guild):
        self.guild = guild
        self.payloads = []

    async def bulk_channel_update(self, guild_id, payload, reason=None):
        self.payloads.append(payload)
        for d in payload:
            ch = next(c for c in self.guild.channels if c.id == d["id"])
            ch.position = d["position"]
            if "parent_id" in d:
                ch.category_id = d["parent_id"]


class FakeChannel:
    def __init__(self, guild, cid, name, ctype, position, category_id=None, private=False, topic=""):
        self.guild, self.id, self.name, self.type = guild, cid, name, ctype
        self.position, self.category_id, self.private = position, category_id, private
        self.nsfw = False
        if ctype == CT.text:
            self.topic = topic
        self.edits = []
        self.moves = []

    @property
    def _sorting_bucket(self):
        return BUCKET[self.type]

    @property
    def _state(self):
        return types.SimpleNamespace(http=self.guild.http)

    @property
    def category(self):
        return next((c for c in self.guild.channels if c.id == self.category_id), None)

    def overwrites_for(self, role):
        return Overwrite(False if self.private else None)

    async def edit(self, reason=None, **kw):
        self.edits.append(kw)
        if "name" in kw:
            self.name = kw["name"]
        if "topic" in kw:
            self.topic = kw["topic"]

    async def move(self, **kw):
        self.moves.append(kw)
        # Run the REAL discord.py move algorithm on our fake channel.
        await discord.abc.GuildChannel.move(self, **kw)


class FakeGuild:
    def __init__(self):
        self.id = 1
        self.channels = []
        self.http = FakeHTTP(self)
        self.default_role = object()
        self.me = types.SimpleNamespace(guild_permissions=types.SimpleNamespace(manage_channels=True))
        self._next = 1000

    def add(self, name, ctype=CT.text, position=0, category=None, **kw):
        self._next += 1
        ch = FakeChannel(self, self._next, name, ctype, position, category.id if category else None, **kw)
        self.channels.append(ch)
        return ch

    async def create_category(self, name, reason=None):
        pos = max((c.position for c in self.channels if c.type == CT.category), default=-1) + 1
        return self.add(name, CT.category, pos)


def make_guild():
    g = FakeGuild()
    g.rules = g.add("rules", CT.text, 0)
    g.cat_text = g.add("Text Channels", CT.category, 0)
    g.cat_voice = g.add("Voice Channels", CT.category, 1)
    g.general = g.add("general", CT.text, 0, g.cat_text)
    g.memes = g.add("💬・memes", CT.text, 1, g.cat_text)
    g.staff = g.add("staff-only", CT.text, 2, g.cat_text, private=True)
    g.lounge = g.add("General", CT.voice, 0, g.cat_voice)
    g.music = g.add("Music", CT.voice, 1, g.cat_voice)
    return g


class FnCall:
    def __init__(self, name, **args):
        self.name, self.args = name, args


def make_message(g, channel):
    author = types.SimpleNamespace(id=42, display_name="tester")
    return types.SimpleNamespace(id=777, guild=g, channel=channel, author=author)


def run(name, g, channel=None, admin=True, **args):
    msg = make_message(g, channel or g.general)
    return asyncio.run(bot._dispatch_tool_call(FnCall(name, **args), msg, admin, None))


def main():
    # Tool is declared and quiet.
    decls = getattr(bot.CHIISAMA_TOOLS, "function_declarations", None) or getattr(bot.CHIISAMA_TOOLS, "_function_declarations", [])
    names = {getattr(d, "name", None) for d in decls}
    assert "list_channels" in names or "list_channels" in repr(bot.CHIISAMA_TOOLS), "list_channels not declared"
    assert "list_channels" in bot._GIF_QUIET_TOOLS

    # --- list_channels shows everything, grouped and ordered.
    g = make_guild()
    out = run("list_channels", g)
    print(out)
    for needle in ("(no category)", "CATEGORY: Text Channels", "CATEGORY: Voice Channels",
                   "general (text)", "💬・memes (text)", "staff-only (text) [private]", "Music (voice)"):
        assert needle in out, needle
    assert out.index("rules") < out.index("CATEGORY: Text Channels") < out.index("general (text)") \
        < out.index("CATEGORY: Voice Channels") < out.index("Music (voice)")

    # --- Name resolution.
    f = bot._find_channel_by_name
    assert f(g, "#memes")[0] is g.memes                  # emoji-decorated name, partial
    assert f(g, "music")[0] is g.music                   # voice channel
    assert f(g, "text channels")[0] is g.cat_text        # category
    assert f(g, f"<#{g.staff.id}>")[0] is g.staff
    assert f(g, "general")[0] is g.general               # exact beats case-insensitive 'General' voice
    assert f(g, "nope")[0] is None and "list_channels" in f(g, "nope")[1]

    # --- OLD BUG: renaming a category/voice channel silently renamed the CURRENT channel
    # (lookup only searched text_channels and fell back to message.channel).
    res = run("rename_channel", g, channel=g.general, admin=False,
              channel_name="Text Channels", new_name="✦ Nijigasaki Clubroom")
    print(res)
    assert g.cat_text.name == "✦ Nijigasaki Clubroom", res
    assert g.general.name == "general", "current channel must not be renamed by mistake"
    res = run("rename_channel", g, admin=False, channel_name="Music", new_name="🎤 Live Stage")
    assert g.music.name == "🎤 Live Stage" and g.general.name == "general", res
    # Unknown name -> error, nothing renamed.
    res = run("rename_channel", g, admin=False, channel_name="does-not-exist", new_name="x")
    assert "Couldn't find" in res and g.general.name == "general", res
    # Topic on a voice channel -> explained, not crashed.
    res = run("rename_channel", g, channel_name="🎤 Live Stage", new_topic="hi")
    assert "topic" in res.lower() and not g.music.edits[-1:] == [{"topic": "hi"}], res

    # --- Moving needs admin.
    res = run("rename_channel", g, admin=False, channel_name="memes", move_to_category="Voice Channels")
    assert "Permission denied" in res and g.memes.category_id == g.cat_text.id, res

    # --- Move a channel into an existing category (real discord.py move logic).
    res = run("rename_channel", g, channel_name="memes", move_to_category="voice channels")
    print(res)
    assert g.memes.category_id == g.cat_voice.id, res
    assert g.memes.moves[-1]["sync_permissions"] is False

    # --- Move into a NEW category (created), and rename in the same call.
    res = run("rename_channel", g, channel_name="rules", new_name="📜・rules", move_to_category="μ's Notice Board")
    print(res)
    new_cat = next(c for c in g.channels if c.name == "μ's Notice Board")
    assert new_cat.type == CT.category and g.rules.category_id == new_cat.id and g.rules.name == "📜・rules", res

    # --- Place a channel above another one (goes into the anchor's category).
    res = run("rename_channel", g, channel_name="staff-only", above_channel="📜・rules")
    print(res)
    assert g.staff.category_id == new_cat.id, res
    kids = sorted((c for c in g.channels if c.category_id == new_cat.id), key=lambda c: c.position)
    assert [c.name for c in kids] == ["staff-only", "📜・rules"], [c.name for c in kids]

    # --- Reorder categories: put the new category at the top (above the first one).
    res = run("rename_channel", g, channel_name="μ's Notice Board", above_channel="✦ Nijigasaki Clubroom")
    print(res)
    cats = sorted((c for c in g.channels if c.type == CT.category), key=lambda c: (c.position, c.id))
    assert cats[0] is new_cat, [c.name for c in cats]
    out = bot._list_channels_text(g)
    assert out.index("μ's Notice Board") < out.index("✦ Nijigasaki Clubroom"), out

    # --- Text channel placed "below" a voice channel -> lands at end of text section in that category.
    kw, nc, err = bot._plan_channel_move(g, g.general, below_name="General")
    assert not err and kw.get("end") is True and kw["category"] is g.cat_voice, (kw, err)

    # --- Take a channel out of every category.
    res = run("rename_channel", g, channel_name="general", move_to_category="none")
    assert g.general.category_id is None, res

    # --- Planner refusals.
    assert bot._plan_channel_move(g, g.cat_voice, category_name="x")[2]
    assert bot._plan_channel_move(g, g.memes, above_name="a", below_name="b")[2]
    assert bot._plan_channel_move(g, g.memes, above_name="μ's Notice Board")[2]  # channel next to category
    assert run("rename_channel", g, channel_name="memes") == "Nothing to change."

    print("OK")


if __name__ == "__main__":
    main()
