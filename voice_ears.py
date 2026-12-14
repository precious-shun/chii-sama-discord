"""Chii-sama's ears: hear members in her voice channel and answer when they say her name (2026-12-13).

Pipeline (per guild where she sits in voice with a voice_recv client):
  receive thread : RTP -> transport decrypt (voice_recv) -> DAVE E2EE decrypt (discord.py's dave_session)
                   -> opus decode (lib/libopus.so.0) -> per-member PCM buffer
  asyncio        : a member's buffer becomes an "utterance" after a short pause -> Groq Whisper
                   (whisper-large-v3-turbo, keeps the spoken language) -> keep it ONLY if it contains her name
                   -> post "🎙️ name: text" in the voice channel's chat -> run it through bot.py's on_message as that
                   member, so she answers like a typed message (and chii_voice speaks the reply).

Privacy: bots and members with the opt-out role are never decoded; no audio is written to disk; transcripts without
her name are dropped on the spot. She announces that she's listening when she starts in a channel.
Limits: Groq free tier = 20 req/min, 2000 req/day -> at most one request every MIN_GAP s (several people's
utterances are batched into one file) and a daily cap; past it she stops transcribing until tomorrow (UTC).
"""
import asyncio
import io
import json
import logging
import os
import re
import threading
import time
import wave
from datetime import datetime, timezone

import aiohttp
import discord
import numpy as np
from discord.ext import commands, voice_recv

HERE = os.path.dirname(os.path.abspath(__file__))
try:
    if not discord.opus.is_loaded():
        discord.opus.load_opus(os.path.join(HERE, "lib", "libopus.so.0"))
except Exception as e:  # no opus = no ears, everything else keeps working
    print("[ears] opus not loaded:", e)
try:
    import davey
except Exception:
    davey = None

GROQ_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
MODEL = "whisper-large-v3-turbo"
NAME_HINT = ("Hey Chitose! Chitose, can you hear me? Chii-sama, Karasuma, Claude, Hermes, Love Live, Hasunosora, Kaho, Sayaka, Rurino, Kozue, "
             "Tsuzuri, Megumi, Ginko, Kosuzu, Hime, Izumi, Ceras, Liella, Aqours, Nijigasaki, Ikizulive, MatchBox.")
_SEP = r"[\s,.\-!?~]*"
WAKE = re.compile(
    r"(?:ch|c|sh|j|ts)(?:i|ee|y)+t+o+" + _SEP + r"(?:s|z)(?:e|ay|ai|ei|a|i|eh)?\b"     # Chitose, Cito say, Chitoze, Shitose
    r"|(?:ch|c|sh)(?:i|ee)+" + _SEP + r"(?:s|z)a+m+a"                                     # Chii-sama, Chi sama, Cheesama
    r"|karasuma|kara\s?suma"
    r"|ちとせ|チトセ|千歳|ち[ーい]様|チ[ーイ]様|ち[ーい]さま|チ[ーイ]サマ|チ[ーイ]さま|からすま|カラスマ|烏丸",
    re.IGNORECASE)
FILLER = re.compile(r"\b(hey|hi|oi|oy|yo|eh|uh|um|ne|nee|ok|okay|so|and|halo|hai)\b|[\s,.!?、。！？~ー…-]+", re.IGNORECASE)
OPT_OUT_ROLE = "🔇 Don't listen to me"

PAUSE = 0.8          # s of no packets from a member = end of their sentence
MAX_UTT = 25.0       # s, force a cut
MIN_UTT = 0.5        # s, shorter is a cough/click
MIN_DB = -45.0       # quieter than this overall = noise
MIN_GAP = 3.5        # s between Groq requests (≈17/min, free limit is 20)
DAILY_CAP = 1900     # free limit is 2000/day
ARM_SECONDS = 8.0    # "Chitose…" alone: wait this long for the rest of the sentence
ANNOUNCE_EVERY = 12 * 3600
SR = 48000
USAGE_FILE = os.path.join(HERE, "notes", "ears_usage.json")
DEBUG_USERS = {int(x) for x in os.environ.get("EARS_DEBUG_USERS", "").split(",") if x.strip().isdigit()}   # log ALL their transcripts

log = logging.getLogger("chii.ears")
if not log.handlers:
    _h = logging.FileHandler(os.path.join(HERE, "notes", "ears.log"), encoding="utf-8")
    _h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)


def opted_out(member) -> bool:
    return any("listen to me" in r.name.lower() for r in getattr(member, "roles", []) or [])


class _Speaker:
    __slots__ = ("dec", "pcm", "first", "last")

    def __init__(self):
        self.dec = discord.opus.Decoder()
        self.pcm = bytearray()
        self.first = 0.0
        self.last = 0.0


class EarsSink(voice_recv.AudioSink):
    """Receive thread side: decrypt + decode each member's packets into their own buffer."""

    def __init__(self, ears, guild_id):
        super().__init__()
        self.ears = ears
        self.guild_id = guild_id
        self.lock = threading.Lock()
        self.speakers: dict[int, _Speaker] = {}
        self.stats = {"pkts": 0, "dave_err": 0, "opus_err": 0}

    def wants_opus(self):
        return True

    def write(self, user, data):
        if user is None or getattr(user, "bot", False) or opted_out(user):
            return
        payload = getattr(data.packet, "decrypted_data", None)
        if not payload:
            return
        vc = self.voice_client
        conn = getattr(vc, "_connection", None)
        ds = getattr(conn, "dave_session", None)
        if ds is not None and getattr(conn, "dave_protocol_version", 0) and ds.ready and davey is not None:
            try:
                payload = ds.decrypt(user.id, davey.MediaType.audio, payload)
            except Exception:
                self.stats["dave_err"] += 1   # mostly unencrypted silence frames at the end of speech
                return
        now = time.monotonic()
        with self.lock:
            sp = self.speakers.get(user.id)
            if sp is None:
                sp = self.speakers[user.id] = _Speaker()
            try:
                pcm = sp.dec.decode(payload, fec=False)
            except Exception:
                self.stats["opus_err"] += 1
                return
            if not sp.pcm:
                sp.first = now
            sp.pcm.extend(pcm)
            sp.last = now
            self.stats["pkts"] += 1

    def take_finished(self, now):
        """[(user_id, pcm_bytes)] for members whose sentence ended (pause) or ran too long."""
        out = []
        with self.lock:
            for uid, sp in self.speakers.items():
                if sp.pcm and (now - sp.last >= PAUSE or now - sp.first >= MAX_UTT):
                    out.append((uid, bytes(sp.pcm)))
                    sp.pcm = bytearray()
        return out

    def cleanup(self):
        with self.lock:
            self.speakers.clear()


def _to_16k_mono(pcm: bytes) -> np.ndarray:
    a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    a = a[: len(a) // 2 * 2].reshape(-1, 2).mean(axis=1)
    a = a[: len(a) // 3 * 3].reshape(-1, 3).mean(axis=1)     # 48k -> 16k (box filter is fine for speech)
    return a


def _db(a: np.ndarray) -> float:
    if a.size == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(a * a))) / 32768.0
    return 20 * np.log10(rms + 1e-9)


def _wav(a: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(np.clip(a, -32768, 32767).astype(np.int16).tobytes())
    return buf.getvalue()


async def transcribe(session, wav_bytes: bytes):
    """Groq Whisper -> (text, segments) or (None, error string)."""
    form = aiohttp.FormData()
    form.add_field("file", wav_bytes, filename="speech.wav", content_type="audio/wav")
    form.add_field("model", MODEL)
    form.add_field("response_format", "verbose_json")
    form.add_field("prompt", NAME_HINT)
    form.add_field("temperature", "0")
    async with session.post(GROQ_URL, data=form, headers={"Authorization": "Bearer " + GROQ_KEY},
                            timeout=aiohttp.ClientTimeout(total=30)) as r:
        body = await r.text()
        if r.status != 200:
            return None, "HTTP %s %s" % (r.status, body[:200])
        d = json.loads(body)
        return d.get("text", ""), d.get("segments") or []


class VoiceMessage:
    """Looks like the member's own message to on_message; anything else comes from her transcript post."""

    def __init__(self, posted: discord.Message, member: discord.Member, text: str):
        self._posted = posted
        self.author = member
        self.content = text
        self.reference = None
        self.attachments = []
        self.mentions = []
        self.role_mentions = []
        self.channel_mentions = []
        self.mention_everyone = False
        self.stickers = []
        self.embeds = []
        self.from_voice = True

    def __getattr__(self, name):
        return getattr(self._posted, name)


class Ears(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.handler = None            # bot.py sets this to its on_message
        self.sinks: dict[int, EarsSink] = {}
        self.queue: list[tuple[int, int, np.ndarray]] = []   # (guild_id, user_id, 16k mono)
        self.armed: dict[tuple[int, int], tuple[float, str]] = {}   # (guild, user) -> (until, text so far)
        self.last_req = 0.0
        self.announced: dict[int, float] = {}
        self.usage = self._load_usage()
        self.session = None
        self.task = None

    async def cog_load(self):
        self.session = aiohttp.ClientSession()
        self.task = asyncio.create_task(self._loop())

    async def cog_unload(self):
        if self.task:
            self.task.cancel()
        if self.session:
            await self.session.close()

    # ---- usage cap ----
    def _load_usage(self):
        try:
            return json.load(open(USAGE_FILE))
        except Exception:
            return {}

    def _count(self):
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self.usage.get("day") != day:
            self.usage = {"day": day, "n": 0}
        self.usage["n"] += 1
        try:
            json.dump(self.usage, open(USAGE_FILE, "w"))
        except Exception:
            pass
        return self.usage["n"]

    def _left_today(self):
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return DAILY_CAP - (self.usage.get("n", 0) if self.usage.get("day") == day else 0)

    # ---- attach to voice clients ----
    def _attach(self):
        for g in self.bot.guilds:
            vc = g.voice_client
            if not isinstance(vc, voice_recv.VoiceRecvClient) or not vc.is_connected() or vc.channel is None:
                self.sinks.pop(g.id, None)
                continue
            sink = self.sinks.get(g.id)
            try:
                if not vc.is_listening():
                    sink = self.sinks[g.id] = EarsSink(self, g.id)
                    vc.listen(sink)
                elif not isinstance(vc._reader.sink, EarsSink):   # Egao's packet-timing NullSink: swap in ours
                    sink = self.sinks[g.id] = EarsSink(self, g.id)
                    vc._reader.set_sink(sink)
                else:
                    continue
            except Exception as e:
                log.info("attach failed in %s: %r", g.name, e)
                continue
            log.info("listening in %s / %s", g.name, vc.channel.name)
            asyncio.create_task(self._announce(g, vc.channel))

    async def _announce(self, guild, ch):
        if time.time() - self.announced.get(ch.id, 0) < ANNOUNCE_EVERY:
            return
        self.announced[ch.id] = time.time()
        role = discord.utils.find(lambda r: "listen to me" in r.name.lower(), guild.roles)
        if role is None and guild.me.guild_permissions.manage_roles:
            try:
                role = await guild.create_role(name=OPT_OUT_ROLE, reason="Opt out of Chii-sama hearing you in voice")
            except Exception:
                role = None
        opt = (f"take the **{role.name}** role" if role else f"ask an admin for a role named **{OPT_OUT_ROLE}**")
        try:
            await ch.send(
                "🎙️ Listen up, I can hear this voice channel now. Say **Chitose** or **Chii-sama** out loud and I'll answer you. "
                "Anything else you say goes in one ear and out the other: speech is turned into text by Groq (Whisper), "
                "only sentences with my name are kept, and no audio is saved. "
                f"Don't want me hearing you at all? {opt} and I won't even decode you.")
        except Exception as e:
            log.info("announce failed: %r", e)

    # ---- main loop ----
    async def _loop(self):
        await self.bot.wait_until_ready()
        tick = 0
        while True:
            try:
                await asyncio.sleep(0.25)
                tick += 1
                if tick % 8 == 0:
                    self._attach()
                now = time.monotonic()
                for gid, sink in list(self.sinks.items()):
                    for uid, pcm in sink.take_finished(now):
                        a = _to_16k_mono(pcm)
                        if len(a) / 16000 < MIN_UTT or _db(a) < MIN_DB:
                            continue
                        self.queue.append((gid, uid, a))
                if self.queue and now - self.last_req >= MIN_GAP and GROQ_KEY:
                    batch, self.queue = self.queue, []
                    self.last_req = now
                    asyncio.create_task(self._process(batch))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.info("loop error: %r", e)

    async def _process(self, batch):
        if self._left_today() <= 0:
            log.info("daily cap reached, dropped %d utterances", len(batch))
            return
        gap = np.zeros(int(16000 * 1.2), dtype=np.float32)
        parts, spans, t = [], [], 0.0
        for gid, uid, a in batch:
            parts += [a, gap]
            spans.append((t, t + len(a) / 16000, gid, uid))
            t += (len(a) + len(gap)) / 16000
        self._count()
        try:
            text, segs = await transcribe(self.session, _wav(np.concatenate(parts)))
        except Exception as e:
            log.info("groq error: %r", e)
            return
        if text is None:
            log.info("groq: %s", segs)
            return
        heard: dict[tuple[int, int], list[str]] = {}
        if len(spans) == 1:
            heard[(spans[0][2], spans[0][3])] = [text.strip()]
        else:
            for s in segs:
                mid = (s.get("start", 0) + s.get("end", 0)) / 2
                best = min(spans, key=lambda sp: 0 if sp[0] <= mid <= sp[1] else min(abs(mid - sp[0]), abs(mid - sp[1])))
                heard.setdefault((best[2], best[3]), []).append(s.get("text", "").strip())
        for (gid, uid), bits in heard.items():
            said = " ".join(b for b in bits if b).strip()
            if said:
                await self._heard(gid, uid, said)

    async def _heard(self, gid, uid, said):
        if uid in DEBUG_USERS:
            log.info("debug %s: %s", uid, said)
        key = (gid, uid)
        now = time.monotonic()
        armed = self.armed.pop(key, None)
        if armed and armed[0] < now:
            armed = None
        if armed:
            said = (armed[1] + " " + said).strip()
        elif not WAKE.search(said):
            return                                   # not for her: forget it
        rest = FILLER.sub(" ", WAKE.sub(" ", said)).strip()
        if not armed and (not rest or (rest.isascii() and len(rest.split()) < 2 and len(rest) < 6)):
            self.armed[key] = (now + ARM_SECONDS, said)   # just "Chitose…": wait for the actual request,
            asyncio.create_task(self._arm_timeout(key, said))   # and answer the bare call if none comes
            return
        await self._answer(gid, uid, said)

    async def _arm_timeout(self, key, said):
        await asyncio.sleep(ARM_SECONDS + 0.5)
        cur = self.armed.get(key)
        if cur and cur[1] == said:
            self.armed.pop(key, None)
            await self._answer(key[0], key[1], said)

    async def _answer(self, gid, uid, said):
        g = self.bot.get_guild(gid)
        vc = g.voice_client if g else None
        member = g.get_member(uid) if g else None
        if not (g and vc and vc.channel and member) or opted_out(member):
            return
        log.info("heard %s in %s: %s", member.display_name, vc.channel.name, said)
        try:
            posted = await vc.channel.send(f"🎙️ **{member.display_name}**: {said}",
                                           allowed_mentions=discord.AllowedMentions.none())
        except Exception as e:
            log.info("post failed: %r", e)
            return
        if self.handler:
            try:
                await self.handler(VoiceMessage(posted, member, said))
            except Exception as e:
                log.info("handler failed: %r", e)


async def setup(bot):
    await bot.add_cog(Ears(bot))
