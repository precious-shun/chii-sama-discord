"""Offline test: Server Booster role can be edited/moved, but not assigned.

Reproduces the original failure:
  edit_role({"role_name": "Server Booster", "hoist": true}) ->
  "'Server Booster' is a bot/integration role managed by Discord — nobody can assign or edit it."
using real discord.Role objects built from realistic API payloads.
Run: CHII_SMOKE=1 python tests/test_upg_20261209153151-72a6.py
"""
import asyncio
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("CHII_SMOKE", "1")

import discord  # noqa: E402
import bot  # noqa: E402

GID = 900000000000000001


def make_role(guild, rid, name, pos, *, perms=0, managed=False, tags=None, color=0, hoist=False):
    data = {"id": str(rid), "name": name, "position": pos, "permissions": str(perms),
            "managed": managed, "hoist": hoist, "mentionable": False,
            "colors": {"primary_color": color, "secondary_color": None, "tertiary_color": None}}
    if tags is not None:
        data["tags"] = tags
    return discord.Role(guild=guild, state=None, data=data)


def make_guild(booster_name="Server Booster"):
    g = SimpleNamespace(id=GID, owner_id=111, calls=[])
    r = {}
    r["everyone"] = make_role(g, GID, "@everyone", 0, perms=104324673)
    r["booster"] = make_role(g, 10, booster_name, 1, managed=True, tags={"premium_subscriber": None}, color=0xF47FFF)
    r["member"] = make_role(g, 11, "Member", 2)
    r["musicbot"] = make_role(g, 12, "MusicBot", 3, managed=True, tags={"bot_id": "555"}, perms=3145728)
    r["artist"] = make_role(g, 13, "Artist", 4, color=0xAB47BC, hoist=True)
    r["mods"] = make_role(g, 14, "Mods", 5, perms=8192)
    r["chii"] = make_role(g, 15, "Chii-sama", 6, managed=True, tags={"bot_id": "777"}, perms=268435456)
    r["admin"] = make_role(g, 16, "Admin", 7, perms=8)
    g.roles = sorted(r.values(), key=lambda x: x.position)
    g.premium_subscriber_role = r["booster"]
    g.me = SimpleNamespace(id=777, top_role=r["chii"], name="Chii-sama", display_name="Chii-sama",
                           global_name=None, nick=None, guild_permissions=SimpleNamespace(manage_roles=True))

    async def edit_role_positions(positions, reason=None):
        g.calls.append(({k.name: v for k, v in positions.items()}, reason))
        for role, pos in positions.items():
            role.position = pos
        return g.roles
    g.edit_role_positions = edit_role_positions
    return g, r


def msg(g, author):
    return SimpleNamespace(guild=g, author=author, channel=SimpleNamespace(id=1))


def call(name, **args):
    return SimpleNamespace(name=name, args=args)


def run(coro):
    return asyncio.run(coro)


def main():
    g, r = make_guild()
    owner = SimpleNamespace(id=111, top_role=r["admin"], display_name="Owner", roles=[r["admin"]])
    member = SimpleNamespace(id=222, top_role=r["artist"], display_name="Izumi", roles=[r["artist"]])

    # 1. The original failure: the old managed-role check blocked edits on the booster role.
    assert bot._role_assign_problem(g, r["booster"]), "assigning the booster role must stay blocked"
    assert "Server Booster" in bot._role_assign_problem(g, r["booster"])
    assert bot._role_assign_problem(g, r["booster"], edit=True) == "", "editing booster role should be allowed"
    # other bot/integration roles stay blocked even for edits
    assert "managed by Discord" in bot._role_assign_problem(g, r["musicbot"], edit=True)
    # hierarchy ceiling still applies
    assert "highest role" in bot._role_assign_problem(g, r["admin"], edit=True)

    # 2. edit_role through the real dispatcher with the exact args from the gap.
    edits = []
    orig_edit = discord.Role.edit

    async def fake_edit(self, **kw):
        edits.append((self.name, kw))
    discord.Role.edit = fake_edit
    try:
        out = run(bot._dispatch_tool_call(call("edit_role", role_name="Server Booster", hoist=True,
                                               new_color_hex="#FF73FA"), msg(g, owner), True, None))
        assert out == "Updated role 'Server Booster'.", out
        assert edits == [("Server Booster", {"color": discord.Color(0xFF73FA), "hoist": True})], edits
        # non-admins can't restyle the shared booster role
        edits.clear()
        out = run(bot._dispatch_tool_call(call("edit_role", role_name="booster", hoist=True),
                                          msg(g, member), False, None))
        assert out.startswith("Permission denied") and not edits, out
        # other integration roles still refused
        out = run(bot._dispatch_tool_call(call("edit_role", role_name="MusicBot", hoist=True),
                                          msg(g, owner), True, None))
        assert "managed by Discord" in out and not edits, out
    finally:
        discord.Role.edit = orig_edit

    # 3. manage_role (membership) still refuses the booster role, with a helpful reason.
    out = run(bot._dispatch_tool_call(call("manage_role", member_name="me", role_name="Server Booster",
                                           action="add"), msg(g, owner), True, None))
    assert "Discord gives/removes it automatically" in out, out

    # 4. Booster alias finds a renamed booster role.
    g2, r2 = make_guild("Shiny Supporters")
    assert bot._find_role_by_name(g2, "booster") is r2["booster"]
    assert bot._find_role_by_name(g2, "Server Booster") is r2["booster"]
    assert bot._find_role_by_name(g2, "nonexistent") is None

    # 5. list_roles: top-to-bottom, flags, my top role marked.
    out = run(bot._dispatch_tool_call(call("list_roles"), msg(g, member), False, None))
    lines = out.splitlines()
    names = [ln[2:].split(" (")[0] for ln in lines[1:]]
    assert names == ["Admin", "Chii-sama", "Mods", "Artist", "MusicBot", "Member", "Server Booster"], names
    assert "MY TOP ROLE" in lines[2] and "Server Booster role" in lines[-1] and "#F47FFF" in lines[-1], out
    assert "shown separately" in lines[4] and "has real permissions" in lines[3], out
    assert "list_roles" in bot._GIF_QUIET_TOOLS

    # 6. _plan_role_move maths.
    pos, err = bot._plan_role_move(g, r["booster"], below=r["mods"], requester=owner)
    assert not err and {k.name: v for k, v in pos.items()} == {
        "Member": 1, "MusicBot": 2, "Artist": 3, "Server Booster": 4}, (pos, err)
    pos, err = bot._plan_role_move(g, r["booster"], to_top=True, requester=owner)
    assert not err and {k.name: v for k, v in pos.items()} == {
        "Member": 1, "MusicBot": 2, "Artist": 3, "Mods": 4, "Server Booster": 5}, (pos, err)
    pos, err = bot._plan_role_move(g, r["booster"], above=r["chii"], requester=owner)
    assert pos is None and "my own top role" in err, err
    pos, err = bot._plan_role_move(g, r["booster"], above=r["mods"], below=r["member"], requester=owner)
    assert pos is None and "exactly one" in err, err
    pos, err = bot._plan_role_move(g, r["booster"], below=r["everyone"], requester=owner)
    assert pos is None and "below @everyone" in err, err
    pos, err = bot._plan_role_move(g, r["booster"], above=r["everyone"], requester=owner)
    assert not err and pos == {}, (pos, err)  # already directly above @everyone
    pos, err = bot._plan_role_move(g, r["admin"], below=r["mods"], requester=owner)
    assert pos is None and "highest role" in err, err
    # non-owner admin whose top role is Artist can't lift a role above Artist
    pos, err = bot._plan_role_move(g, r["booster"], below=r["mods"], requester=member)
    assert pos is None and "below your own highest role" in err, err
    pos, err = bot._plan_role_move(g, r["booster"], below=r["artist"], requester=member)
    assert not err and pos, (pos, err)

    # 7. move_role through the dispatcher.
    out = run(bot._dispatch_tool_call(call("move_role", role_name="booster", to_top=True),
                                      msg(g, member), False, None))
    assert out.startswith("Permission denied") and not g.calls, out
    out = run(bot._dispatch_tool_call(call("move_role", role_name="Server Booster", below_role="Mods"),
                                      msg(g, owner), True, None))
    assert len(g.calls) == 1, g.calls
    mapping, reason = g.calls[0]
    assert mapping == {"Member": 1, "MusicBot": 2, "Artist": 3, "Server Booster": 4}, mapping
    assert "move_role" in reason and "111" in reason, reason
    assert out == "Moved 'Server Booster'. It now sits below 'Mods' and above 'Artist'.", out
    out = run(bot._dispatch_tool_call(call("move_role", role_name="Server Booster", below_role="Nope"),
                                      msg(g, owner), True, None))
    assert "Couldn't find the role 'Nope'" in out and len(g.calls) == 1, out

    # 8. Tools are declared.
    declared = {fd.name for fd in bot.CHIISAMA_TOOLS.function_declarations}
    assert {"list_roles", "move_role", "edit_role"} <= declared, declared

    print("ok")


if __name__ == "__main__":
    main()
