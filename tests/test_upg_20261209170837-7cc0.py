"""Offline test: the watch-order board strikes through events that have passed.

Run: CHII_SMOKE=1 python tests/test_upg_20261209170837-7cc0.py
"""
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("CHII_SMOKE", "1")

import bot  # noqa: E402


def d(offset):
    return (datetime.now(bot.LL_TZ).date() + timedelta(days=offset)).strftime("%d %b %Y")


def entries_from(msg_id, text):
    entries, problems = bot._ll_parse_message(text)
    assert entries and not problems, (text, problems)
    for e in entries:
        e["msg_id"] = msg_id
    return entries


def main():
    entries = []
    entries += entries_from(1, f"Name: Past Fes Live\nDate: {d(-10)} 18:00\nType/Location: Tokyo Dome\nGroup: Aqours")
    entries += entries_from(2, f"Name: Future Fan Meeting\nDate: {d(12)}\nType/Location: Online\nGroup: Liella")
    entries += entries_from(3, f"Name: Two Day Tour\nDate: {d(-1)} (Day 1) - {d(1)} (Day 2)\n"
                               f"Type/Location: Osaka Hall\nGroup: Hasunosora")
    entries += entries_from(4, f"Name: Today Stream\nDate: {d(0)}\nType/Location: YouTube\nGroup: Nijigasaki")
    text = "\n".join(bot._ll_render(entries))
    lines = text.splitlines()
    print(text)

    def block(name):
        i = next(i for i, l in enumerate(lines) if name in l)
        return lines[i:i + 5]

    # fully passed event: every line of it is struck through
    past = block("Past Fes Live")
    assert past[0] == "- ~~**Past Fes Live**~~", past[0]
    for l in past[1:4]:
        body = l.replace("​", "").strip()
        assert body.startswith("~~") and body.endswith("~~"), l
    assert "~~Tokyo Dome~~" in past[2]

    # future event: nothing struck
    fut = block("Future Fan Meeting")
    assert not any("~~" in l for l in fut[:4]), fut

    # event happening today has not passed
    tod = block("Today Stream")
    assert not any("~~" in l for l in tod[:4]), tod

    # multi-day event still running: only the passed day is struck
    tour = block("Two Day Tour")
    assert tour[0] == "- **Two Day Tour**", tour[0]
    assert "~~" in tour[1] and "Day 1" in tour[1], tour[1]
    assert "~~" not in tour[2] and "Day 2" in tour[2], tour[2]
    assert "~~" not in tour[3] and "~~" not in tour[4], tour[3:5]

    # every message still fits Discord's limit
    assert all(len(b) <= 2000 for b in bot._ll_render(entries * 20))
    print("OK")


if __name__ == "__main__":
    main()
