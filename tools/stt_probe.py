"""Speech-to-text Step 1 probe: can we hear a member's voice (DAVE E2EE + opus decode)?

Joins the voice channel the target user is in (self-muted), records ONLY that user's audio for up to N seconds
of speech, writes notes/stt_probe/<user>.wav, then leaves. Nothing is sent anywhere.

    venv/bin/python tools/stt_probe.py <user_id> [seconds]
"""
import asyncio, os, sys, time, wave
import discord, davey
from discord.ext import voice_recv

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
discord.opus.load_opus(os.path.join(BASE, "lib", "libopus.so.0"))
TARGET = int(sys.argv[1]); SECS = float(sys.argv[2]) if len(sys.argv) > 2 else 120
OUT = os.path.join(BASE, "notes", "stt_probe"); os.makedirs(OUT, exist_ok=True)
for line in open(os.path.join(BASE, ".env")):
    if line.startswith("DISCORD_TOKEN="):
        TOKEN = line.split("=", 1)[1].strip().strip('"')

stats = {"pkts": 0, "dave_ok": 0, "dave_pass": 0, "dave_err": 0, "opus_err": 0, "errs": set()}
pcm = bytearray()
done = asyncio.Event()
STOP = os.path.join(OUT, "STOP")   # touch this file to finish early and keep what was recorded

def save():
    path = os.path.join(OUT, f"{TARGET}.wav")
    with wave.open(path, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(48000); w.writeframes(bytes(pcm))
    return path

class Rec(voice_recv.AudioSink):
    def __init__(self, vc):
        super().__init__(); self.vc = vc; self.dec = discord.opus.Decoder()
    def wants_opus(self): return True
    def write(self, user, data):
        if user is None or user.id != TARGET: return
        payload = data.packet.decrypted_data
        if not payload: return
        stats["pkts"] += 1
        conn = self.vc._connection
        ds = getattr(conn, "dave_session", None)
        if ds is not None and conn.dave_protocol_version and ds.ready:
            try:
                payload = ds.decrypt(TARGET, davey.MediaType.audio, payload); stats["dave_ok"] += 1
            except Exception as e:
                stats["dave_err"] += 1; stats["errs"].add(repr(e)[:120]); return
        else:
            stats["dave_pass"] += 1
        try:
            pcm.extend(self.dec.decode(payload, fec=False))
        except Exception as e:
            stats["opus_err"] += 1; stats["errs"].add(repr(e)[:120]); return
        if len(pcm) >= SECS * 48000 * 4: done.set()
    def cleanup(self): pass

client = discord.Client(intents=discord.Intents.default())

@client.event
async def on_ready():
    ch = None
    for g in client.guilds:
        m = g.get_member(TARGET) or None
        vs = m.voice if m else None
        if vs is None:
            for c in g.voice_channels:
                if any(k == TARGET for k in c.voice_states): ch = c
        else: ch = vs.channel
        if ch: break
    if ch is None:
        print("target not in any voice channel"); await client.close(); return
    print("joining", ch.guild.name, "/", ch.name, flush=True)
    vc = await ch.connect(cls=voice_recv.VoiceRecvClient, self_mute=True, self_deaf=False)
    await asyncio.sleep(2)
    c = vc._connection
    print("dave version", c.dave_protocol_version, "ready", bool(c.dave_session and c.dave_session.ready), flush=True)
    vc.listen(Rec(vc))
    t0 = time.monotonic()
    while not done.is_set() and time.monotonic() - t0 < 600 and not os.path.exists(STOP):
        await asyncio.sleep(1)
        save()
        print("progress", round(len(pcm) / 192000, 1), "s", {k: v for k, v in stats.items() if k != "errs"}, flush=True)
    if os.path.exists(STOP): os.remove(STOP)
    await vc.disconnect(force=True)
    path = save()
    print("stats", stats, "seconds", round(len(pcm) / 192000, 1), "->", path)
    await client.close()

client.run(TOKEN, log_handler=None)
