"""Offline test: reaction_role_menu posts a menu, reacts itself, and the raw
reaction events give/remove the linked role."""
import asyncio
import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("CHII_SMOKE", "1")

import discord  # noqa: E402
import database  # noqa: E402
import bot  # noqa: E402

tmp = tempfile.mkdtemp()
database.DB_PATH = os.path.join(tmp, "t.db")
database.init_db()


class Role:
    def __init__(self, rid, name, pos, perms=0, managed=False, default=False):
        self.id, self.name, self.position, self.managed = rid, name, pos, managed
        self.permissions = discord.Permissions(perms)
        self._default = default

    def is_default(self):
        return self._default

    def is_premium_subscriber(self):
        return False


everyone = Role(1, "@everyone", 0, default=True)
students = Role(100000000000000101, "L High Students", 1)
players = Role(100000000000000102, "Wildsge Players", 2)
mods = Role(100000000000000103, "Mods", 3, perms=8)
bot_top = Role(100000000000000104, "Chii-sama", 10, managed=True)
ROLES = [everyone, students, players, mods, bot_top]


class Msg:
    _next = 900000000000000001

    def __init__(self, channel, content):
        self.id = Msg._next
        Msg._next += 1
        self.channel, self.content, self.reactions = channel, content, []
        self.jump_url = f"https://discord.com/channels/42/{channel.id}/{self.id}"

    async def add_reaction(self, emoji):
        if str(emoji) == "🚫":
            raise discord.HTTPException(SimpleNamespace(status=400, reason="Bad"), "Unknown Emoji")
        self.reactions.append(emoji)


class Channel:
    def __init__(self, cid, name):
        self.id, self.name, self.type = cid, name, discord.ChannelType.text
        self.sent = []

    async def send(self, content=None, **kw):
        assert kw.get("allowed_mentions") is not None, "menu must not ping anyone"
        m = Msg(self, content)
        self.sent.append(m)
        return m

    async def fetch_message(self, mid):
        for m in self.sent:
            if m.id == mid:
                return m
        raise discord.NotFound(SimpleNamespace(status=404, reason="nf"), "Unknown Message")


general = Channel(500000000000000001, "💬・general")
roles_ch = Channel(500000000000000002, "🎀・roles")


class Member:
    def __init__(self, uid, roles=(), is_bot=False):
        self.id, self.roles, self.bot = uid, list(roles), is_bot
        self.log = []

    async def add_roles(self, role, reason=None):
        self.roles.append(role)
        self.log.append(("add", role.name))

    async def remove_roles(self, role, reason=None):
        self.roles = [r for r in self.roles if r.id != role.id]
        self.log.append(("remove", role.name))


alice = Member(700000000000000001, [everyone])
me = SimpleNamespace(top_role=bot_top, guild_permissions=discord.Permissions(manage_roles=True))


class Guild:
    id = 42
    roles = ROLES
    channels = [general, roles_ch]
    emojis = []
    me = me

    def get_role(self, rid):
        return next((r for r in ROLES if r.id == rid), None)

    def get_channel(self, cid):
        return next((c for c in self.channels if c.id == cid), None)

    get_channel_or_thread = get_channel

    def get_member(self, uid):
        return alice if uid == alice.id else None

    async def fetch_member(self, uid):
        if uid == alice.id:
            return alice
        raise discord.NotFound(SimpleNamespace(status=404, reason="nf"), "Unknown Member")


guild = Guild()
message = SimpleNamespace(guild=guild, channel=general, author=SimpleNamespace(id=1, display_name="admin"))


def run(coro):
    return asyncio.run(coro)


# --- tool is registered
_tools = getattr(bot.CHIISAMA_TOOLS, "function_declarations", bot.CHIISAMA_TOOLS)
names = [getattr(t, "name", None) for t in _tools]
assert "reaction_role_menu" in names, names

# --- parsing
pairs, err = bot._rr_parse_pairs(guild, "🎓 = L High Students, 🎮 = Wildsge Players")
assert not err and [(e, r.name) for e, r in pairs] == [("🎓", "L High Students"), ("🎮", "Wildsge Players")], (pairs, err)
pairs, err = bot._rr_parse_pairs(guild, "L High Students\nWildsge Players")
assert not err and [e for e, _ in pairs] == ["1️⃣", "2️⃣"], (pairs, err)
pairs, err = bot._rr_parse_pairs(guild, "<:sparkle:123456789012345678> L High Students")
assert not err and isinstance(pairs[0][0], discord.PartialEmoji) and pairs[0][0].id == 123456789012345678
assert bot._rr_parse_pairs(guild, "🎓 = Nobody Role")[1]
assert bot._rr_parse_pairs(guild, "🎓 = L High Students, 🎓 = Wildsge Players")[1]
assert bot._rr_emoji_key("❤️") == bot._rr_emoji_key(discord.PartialEmoji(name="❤"))

# --- permissions
r = run(bot._reaction_role_tool(message, False, {"action": "create", "roles": "🎓 = L High Students"}))
assert r.startswith("Permission denied"), r
r = run(bot._reaction_role_tool(message, True, {"action": "create", "roles": "🛡️ = Mods"}))
assert "real permissions" in r, r
assert not general.sent and not roles_ch.sent

# --- create in a chosen channel (emoji-prefixed name, matched loosely)
r = run(bot._reaction_role_tool(message, True, {
    "action": "create", "channel": "roles", "title": "Get your roles",
    "roles": "🎓 = L High Students, 🎮 = Wildsge Players, 🚫 = Wildsge Players"}))
# duplicate role with a different emoji is allowed; the bad emoji fails gracefully
assert "posted" in r, r
assert len(roles_ch.sent) == 1 and not general.sent
menu = roles_ch.sent[0]
assert "L High Students" in menu.content and "Get your roles" in menu.content
assert menu.reactions == ["🎓", "🎮"], menu.reactions
assert "Couldn't add" in r, r
print("create ->", r)

# --- react / unreact
def payload(emoji, add=True, uid=alice.id, mid=menu.id):
    return SimpleNamespace(guild_id=42, user_id=uid, message_id=mid,
                           emoji=discord.PartialEmoji(name=emoji), member=alice if add else None)

run(bot._rr_handle_reaction(payload("🎓"), True, guild=guild))
assert any(x.id == students.id for x in alice.roles), alice.log
run(bot._rr_handle_reaction(payload("🎮"), True, guild=guild))
assert any(x.id == players.id for x in alice.roles)
run(bot._rr_handle_reaction(payload("🎓", add=False), False, guild=guild))
assert not any(x.id == students.id for x in alice.roles), alice.log
assert any(x.id == players.id for x in alice.roles)
# unrelated emoji / unrelated message: nothing happens
n = len(alice.log)
run(bot._rr_handle_reaction(payload("😀"), True, guild=guild))
run(bot._rr_handle_reaction(payload("🎓", mid=123), True, guild=guild))
assert len(alice.log) == n
# role that later gains permissions is no longer handed out
students.permissions = discord.Permissions(8)
run(bot._rr_handle_reaction(payload("🎓"), True, guild=guild))
assert len(alice.log) == n
students.permissions = discord.Permissions(0)

# --- attach to an existing message via jump link, with auto emoji
other = run(general.send("hello", allowed_mentions=discord.AllowedMentions.none()))
r = run(bot._reaction_role_tool(message, True, {"action": "attach", "message_id": other.jump_url,
                                                "roles": "L High Students"}))
assert "attached" in r and other.reactions == ["1️⃣"], (r, other.reactions)
run(bot._rr_handle_reaction(payload("1️⃣", mid=other.id), True, guild=guild))
assert any(x.id == students.id for x in alice.roles)

# --- list / remove
lst = run(bot._reaction_role_tool(message, False, {"action": "list"}))
assert str(menu.id) in lst and "Wildsge Players" in lst and str(other.id) in lst, lst
r = run(bot._reaction_role_tool(message, True, {"action": "remove", "message_id": str(menu.id)}))
assert "Stopped" in r, r
n = len(alice.log)
run(bot._rr_handle_reaction(payload("🎮", add=False), False, guild=guild))
assert len(alice.log) == n

print("OK")
