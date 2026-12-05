"""Offline test: Chii-sama can target herself ('self' / her own name) in role tools.

Reproduces the original failure: create_role(member_name="Chii-sama") said
"couldn't find who to give it to" and resolve_member_mention("Chii-sama") said
"Couldn't find a matching member", because the member lookup only scans message
backups, which never contain bot messages.
"""
import asyncio
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("CHII_SMOKE", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot  # noqa: E402


class FakeRole:
    def __init__(self, name, position, managed=False, perms=0, default=False):
        self.name = name
        self.position = position
        self.managed = managed
        self.permissions = SimpleNamespace(value=perms)
        self._default = default

    def is_default(self):
        return self._default

    def __repr__(self):
        return f"<Role {self.name} pos={self.position} managed={self.managed}>"


class FakeMember:
    def __init__(self, mid, name, display_name, top_role, global_name=None, nick=None):
        self.id = mid
        self.name = name
        self.display_name = display_name
        self.global_name = global_name
        self.nick = nick
        self.mention = f"<@{mid}>"
        self.top_role = top_role
        self.roles = [top_role]
        self.added = []
        self.removed = []

    async def add_roles(self, *roles, **kw):
        self.added.extend(roles)

    async def remove_roles(self, *roles, **kw):
        self.removed.extend(roles)


class FakeGuild:
    def __init__(self):
        self.id = 999000111222333444
        self.everyone = FakeRole("@everyone", 0, default=True)
        self.integration = FakeRole("Chii-sama", 10, managed=True)  # bot's managed role
        self.cosmetic = FakeRole("Chii-sama", 1)                      # the orphaned color role
        self.high = FakeRole("Moderators", 20)                       # above the bot
        # managed role listed BEFORE the cosmetic one to prove we prefer non-managed
        self.roles = [self.everyone, self.integration, self.cosmetic, self.high]
        self.me = FakeMember(1, "Chii-sama", "Chii-sama", self.integration)
        self.requester = FakeMember(2, "izumi", "Izumi-sama", self.everyone)
        self.members = {1: self.me, 2: self.requester}
        self.created = []

    async def fetch_member(self, mid):
        if mid in self.members:
            return self.members[mid]
        raise Exception("Unknown Member")

    async def create_role(self, name, permissions=None, color=None, hoist=False, mentionable=False):
        r = FakeRole(name, 1)
        self.created.append(r)
        self.roles.insert(1, r)
        return r


def make_message(guild):
    return SimpleNamespace(guild=guild, author=guild.requester,
                           channel=SimpleNamespace(id=555))


def call(guild, name, args, is_admin=False):
    fn = SimpleNamespace(name=name, args=args)
    return asyncio.run(bot._dispatch_tool_call(fn, make_message(guild), is_admin, None))


def main():
    # 1. The exact failing call: resolve_member_mention("Chii-sama")
    g = FakeGuild()
    out = call(g, "resolve_member_mention", {"name": "Chii-sama"})
    print("resolve:", out)
    assert "Found them" in out and "<@1>" in out, out
    for alias in ("self", "yourself", "you", "@Chii-sama", "chii-sama"):
        assert bot._self_member_if_named(g, alias) is g.me, alias
    assert bot._self_member_if_named(g, "Izumi-sama") is None
    assert bot._self_member_if_named(g, "") is None

    # 2. manage_role(self) picks the cosmetic role, not the managed integration role
    g = FakeGuild()
    out = call(g, "manage_role", {"role_name": "Chii-sama", "member_name": "self", "action": "add"})
    print("manage_role:", out)
    assert g.me.added == [g.cosmetic], g.me.added
    assert "Added" in out, out

    # 3. The exact failing create_role call now assigns it to her
    g = FakeGuild()
    out = call(g, "create_role", {"role_name": "Chii-sama", "color_hex": "#B5528F", "member_name": "Chii-sama"})
    print("create_role:", out)
    assert len(g.created) == 1 and g.me.added == g.created, (g.created, g.me.added)
    assert "gave it to Chii-sama" in out, out

    # 4. Role above her top role: clear explanation, no API call
    g = FakeGuild()
    out = call(g, "manage_role", {"role_name": "Moderators", "member_name": "self", "action": "add"}, is_admin=True)
    print("above top role:", out)
    assert g.me.added == [] and "highest role" in out, out

    # 5. Only a managed role matches: refuse clearly (assign and edit)
    g = FakeGuild()
    g.roles.remove(g.cosmetic)
    out = call(g, "manage_role", {"role_name": "Chii-sama", "member_name": "self", "action": "add"})
    print("managed only:", out)
    assert g.me.added == [] and "managed" in out, out
    out = call(g, "edit_role", {"role_name": "Chii-sama", "new_color_hex": "#B5528F"})
    print("edit managed:", out)
    assert "managed" in out, out

    # 6. Role finder never returns @everyone
    assert bot._find_role_by_name(g, "everyone") is None

    # 7. 'me' still means the requester
    g = FakeGuild()
    out = call(g, "manage_role", {"role_name": "Chii-sama", "member_name": "me", "action": "add"})
    print("me:", out)
    assert g.requester.added == [g.cosmetic] and g.me.added == [], out

    print("ALL OK")


if __name__ == "__main__":
    main()
