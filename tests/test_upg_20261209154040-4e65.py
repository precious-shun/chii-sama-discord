"""Offline test: move_role must never send Discord a role position at/above the
bot's top role (that is what produced 'Missing Permissions' / 50013 when the
guild's role positions were tied), and must only touch roles that need to move."""
import os
import sys

os.environ.setdefault("CHII_SMOKE", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot  # noqa: E402

GUILD_ID = 1


class FakeRole:
    def __init__(self, name, position, rid, managed=False, booster=False):
        self.name, self.position, self.id = name, position, rid
        self.managed, self._booster = managed, booster

    def is_default(self):
        return self.id == GUILD_ID

    def is_premium_subscriber(self):
        return self._booster

    def __repr__(self):
        return f"<{self.name} pos={self.position} id={self.id}>"


class FakeMember:
    def __init__(self, rid, top_role):
        self.id, self.top_role = rid, top_role


class FakeGuild:
    def __init__(self, roles, me_top):
        self.id = GUILD_ID
        self.roles = roles
        self.owner_id = 999
        self.me = FakeMember(555, me_top)


def build(spec):
    """spec: list of (name, position, id, flags) top-to-bottom as list_roles shows them."""
    roles = [FakeRole("@everyone", 0, GUILD_ID)]
    by_name = {}
    for name, pos, rid, flags in spec:
        r = FakeRole(name, pos, rid, managed="m" in flags or "b" in flags, booster="b" in flags)
        roles.append(r)
        by_name[name] = r
    guild = FakeGuild(roles, by_name["Chii-sama"])
    return guild, by_name


def top_to_bottom(guild, payload=None):
    payload = payload or {}
    ordered = sorted(guild.roles, key=lambda r: (0 if r.is_default() else 1, payload.get(r, r.position), -r.id))
    return [r.name for r in reversed(ordered) if not r.is_default()]


def check_like_discord(guild, payload):
    """Discord rejects (50013) a reorder that sets or touches any position >= the bot's top role."""
    ceiling = guild.me.top_role.position
    for r, p in payload.items():
        assert p < ceiling, f"would send {r.name}->{p}, at/above my top role position {ceiling}"
        assert r.position < ceiling, f"would touch {r.name} (pos {r.position}) at/above my top role"
        assert p >= 1, f"{r.name}->{p} is not a valid position"


NAMES = ["Chii-sama", "Avrae", "Not Quite Nitro", "devil ppl", "mermaid ppl", "jellyfish ppl",
         "kendama ppl", "baby lion", "Admin", "MatchBox", "Chii-sama color", "Server Booster"]

# The real server from the gap: same role list, but Discord's numbers are tied
# at the bottom (several roles share position 1, ordered by id).
TIED = [
    ("Chii-sama", 9, 20, "m"), ("Avrae", 8, 21, "m"), ("Not Quite Nitro", 7, 22, "m"),
    ("devil ppl", 6, 30, ""), ("mermaid ppl", 5, 31, ""), ("jellyfish ppl", 4, 32, ""),
    ("kendama ppl", 3, 33, ""), ("baby lion", 2, 34, ""),
    ("Admin", 1, 100, ""), ("MatchBox", 1, 101, "m"), ("Chii-sama color", 1, 102, ""),
    ("Server Booster", 1, 103, "b"),
]
CONTIGUOUS = [(n, 12 - i, 200 + i, f) for i, (n, _p, _id, f) in enumerate(TIED)]


def old_algorithm_payload(guild, role, below):
    """The pre-fix formula (list index used as position), to show the bug reproduces."""
    order = [r for r in bot._roles_bottom_up(guild) if r.id != role.id]
    order.insert(next(i for i, r in enumerate(order) if r.id == below.id), role)
    ceiling = next(i for i, r in enumerate(order) if r.id == guild.me.top_role.id)
    return {r: i for i, r in enumerate(order) if 0 < i < ceiling and r.position != i}


def main():
    # 0) sanity: fake guild matches what list_roles showed
    g, R = build(TIED)
    assert top_to_bottom(g) == NAMES, top_to_bottom(g)

    # 1) reproduce: the old formula sends Avrae/NQN positions >= my top role (9) -> 50013
    old = old_algorithm_payload(g, R["Server Booster"], R["Admin"])
    assert any(p >= g.me.top_role.position for p in old.values()), old
    print("old payload (bug):", {r.name: p for r, p in old.items()})

    # 2) fixed: Server Booster below Admin in the tied guild
    payload, err = bot._plan_role_move(g, R["Server Booster"], below=R["Admin"])
    assert not err, err
    check_like_discord(g, payload)
    want = NAMES[:8] + ["Admin", "Server Booster", "MatchBox", "Chii-sama color"]
    assert top_to_bottom(g, payload) == want, top_to_bottom(g, payload)
    assert R["Avrae"] not in payload and R["Not Quite Nitro"] not in payload
    print("new payload (tied):", {r.name: p for r, p in payload.items()})

    # 3) contiguous numbering: minimal rotation, like discord.py's Role.edit(position=)
    g, R = build(CONTIGUOUS)
    payload, err = bot._plan_role_move(g, R["Server Booster"], below=R["Admin"])
    assert not err, err
    check_like_discord(g, payload)
    assert top_to_bottom(g, payload) == want
    assert {r.name: p for r, p in payload.items()} == {"Server Booster": 3, "Chii-sama color": 1, "MatchBox": 2}, payload

    # 4) moving down, above_role, and to_top, in both guilds
    for spec in (TIED, CONTIGUOUS):
        g, R = build(spec)
        p, err = bot._plan_role_move(g, R["devil ppl"], below=R["Admin"])
        assert not err, err
        check_like_discord(g, p)
        exp = [n for n in NAMES if n != "devil ppl"]
        exp.insert(exp.index("Admin") + 1, "devil ppl")
        assert top_to_bottom(g, p) == exp, (spec[0], top_to_bottom(g, p))

        g, R = build(spec)
        p, err = bot._plan_role_move(g, R["Chii-sama color"], above=R["kendama ppl"])
        assert not err, err
        check_like_discord(g, p)
        exp = [n for n in NAMES if n != "Chii-sama color"]
        exp.insert(exp.index("kendama ppl"), "Chii-sama color")
        assert top_to_bottom(g, p) == exp, top_to_bottom(g, p)

        g, R = build(spec)
        p, err = bot._plan_role_move(g, R["Server Booster"], to_top=True)
        assert not err, err
        check_like_discord(g, p)
        exp = ["Chii-sama", "Server Booster"] + [n for n in NAMES[1:] if n != "Server Booster"]
        assert top_to_bottom(g, p) == exp, top_to_bottom(g, p)

    # 5) already in place -> empty payload, no API call needed
    g, R = build(CONTIGUOUS)
    p, err = bot._plan_role_move(g, R["Server Booster"], below=R["Chii-sama color"])
    assert p == {} and not err, (p, err)

    # 6) impossible without renumbering roles at my level -> clean refusal, not a doomed request
    g, R = build([("Chii-sama", 2, 50, "m"), ("Avrae", 2, 60, "m"), ("Server Booster", 1, 70, "b")])
    p, err = bot._plan_role_move(g, R["Server Booster"], to_top=True)
    assert p is None and "renumber" in err, (p, err)

    # 7) existing guards still apply
    g, R = build(TIED)
    p, err = bot._plan_role_move(g, R["Avrae"], below=R["Admin"])
    assert p is None and err
    req = FakeMember(7, R["baby lion"])
    p, err = bot._plan_role_move(g, R["Server Booster"], above=R["kendama ppl"], requester=req)
    assert p is None and "your own highest role" in err, err

    print("OK")


if __name__ == "__main__":
    main()
    sys.exit(0)
