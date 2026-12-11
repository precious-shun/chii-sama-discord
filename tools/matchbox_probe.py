"""EgaoLyrics Step 1 feasibility probe (stand-alone, run for a while, then exit).

Joins MatchBox's voice channel in the Egao no Tensai Team server (self-muted, NOT deafened), notes when runs of
MatchBox packets start, and logs MatchBox's Now Playing embeds. Prints a report at the end:
  - "MatchBox audio started" lines (new packet run after >= GAP s of no packets)
  - gaps between runs (= silence between songs), and short gaps inside songs
  - Now Playing message time vs. the nearest audio start
No audio is decoded or stored; only packet arrival times.

    venv/bin/python tools/matchbox_probe.py [minutes]
"""
import asyncio
import json
import os
import sys
import time

import discord

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import voice_listen  # noqa: E402
voice_listen.DEBUG = {}

GUILD_ID = 815841442584592406
MATCHBOX_ID = 1145363441524166758
GAP = 0.5
MINUTES = float(sys.argv[1]) if len(sys.argv) > 1 else 20
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "notes", "matchbox_probe")
os.makedirs(OUT, exist_ok=True)

for line in open(os.path.join(os.path.dirname(OUT), "..", ".env")):
    if line.startswith("DISCORD_TOKEN="):
        TOKEN = line.split("=", 1)[1].strip().strip('"')

intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)
T0 = time.monotonic()
state = {"last": 0.0, "count": 0}
runs, gaps, np_msgs = [], [], []


def rel(t):
    return round(t - T0, 3)


def on_packet(t):  # receive thread: keep tiny
    gap = t - state["last"]
    state["last"] = t
    state["count"] += 1
    if state["count"] > 1 and gap < 30:
        gaps.append(round(gap, 3))
    if gap >= GAP:
        runs.append((t, round(gap, 3)))
        client.loop.call_soon_threadsafe(lambda t=t, gap=gap: print(f"[{rel(t):9.3f}] MatchBox audio started (silence before: {round(gap, 3) if gap < 1e6 else 'first'} s)", flush=True))


async def join_matchbox():
    g = client.get_guild(GUILD_ID)
    for ch in g.voice_channels + g.stage_channels:
        if MATCHBOX_ID in ch.voice_states:
            if g.voice_client and g.voice_client.channel == ch:
                return
            if g.voice_client:
                await g.voice_client.disconnect(force=True)
            vc = await ch.connect(cls=voice_listen.VoiceRecvClient, self_deaf=False, self_mute=True)
            voice_listen.watch(vc, MATCHBOX_ID, on_packet)
            async def dbg():
                while vc.is_connected():
                    await asyncio.sleep(5)
                    print(f"[{rel(time.monotonic()):9.3f}] debug: packets={voice_listen.DEBUG.get('all',0)} by_ssrc={voice_listen.DEBUG.get('ssrc',{})} ssrc_to_id={dict(vc._ssrc_to_id)} matchbox_hits={state['count']}", flush=True)
            client.loop.create_task(dbg())
            print(f"[{rel(time.monotonic()):9.3f}] joined #{ch.name} (MatchBox is here). DAVE protocol: {vc._connection.dave_protocol_version}", flush=True)
            return
    print("MatchBox is not in a voice channel yet: waiting for it to join...", flush=True)


@client.event
async def on_ready():
    print(f"logged in as {client.user}; watching for {MINUTES} min", flush=True)
    await join_matchbox()
    client.loop.call_later(MINUTES * 60, lambda: asyncio.ensure_future(finish()))


@client.event
async def on_voice_state_update(member, before, after):
    if member.id == MATCHBOX_ID and member.guild.id == GUILD_ID:
        if after.channel:
            await join_matchbox()
        elif member.guild.voice_client:
            print(f"[{rel(time.monotonic()):9.3f}] MatchBox left voice", flush=True)
            await member.guild.voice_client.disconnect(force=True)


async def log_np(msg, kind):
    if msg.author.id != MATCHBOX_ID or not msg.embeds:
        return
    t = time.monotonic()
    e = msg.embeds[0].to_dict()
    np_msgs.append({"t": rel(t), "kind": kind, "id": msg.id, "channel": getattr(msg.channel, "name", ""), "embed": e})
    title = (e.get("title") or e.get("author", {}).get("name") or "")[:60]
    print(f"[{rel(t):9.3f}] MatchBox {kind}: {title!r} desc={(e.get('description') or '')[:80]!r}", flush=True)


@client.event
async def on_message(msg):
    await log_np(msg, "message")


@client.event
async def on_message_edit(before, after):
    await log_np(after, "edit")


async def finish():
    starts = [round(t - T0, 3) for t, _ in runs]
    inside = sorted(g for g in gaps if 0.1 <= g < GAP)
    between = [g for _, g in runs if g < 1e6]
    pairs = []
    for m in np_msgs:
        if m["kind"] == "message" and starts:
            near = min(starts, key=lambda s: abs(s - m["t"]))
            pairs.append({"np_at": m["t"], "nearest_audio_start": near, "np_minus_audio_s": round(m["t"] - near, 3)})
    report = {"runs": starts, "silence_before_runs_s": between, "short_gaps_inside_runs_s": inside[-20:],
              "packets": state["count"], "now_playing_vs_audio": pairs}
    json.dump({"report": report, "embeds": np_msgs}, open(os.path.join(OUT, "probe_%d.json" % int(time.time())), "w"), ensure_ascii=False, indent=1)
    print("REPORT", json.dumps(report, ensure_ascii=False), flush=True)
    for g in client.guilds:
        if g.voice_client:
            await g.voice_client.disconnect(force=True)
    await client.close()


client.run(TOKEN, log_handler=None)
