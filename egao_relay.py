"""EgaoLyrics listen-along (brief: EgaoLyrics-bot-integration.md, Steps 2-6).

When MatchBox plays a song in the Egao no Tensai Team server, tell every connected EgaoLyrics which song it is and
how far into it we are, so their karaoke lyrics run in sync. Sync happens once per song (no pause/seek tracking).

- Song info: MatchBox's "Now Playing" message (a components-v2 message, not an embed):
      ## <a:musiccdspin:...> Now Playing
      [Dream Believers](https://discord.gg/...)        <- title (the link is MatchBox's support server, not YouTube)
      -# 05:17 • [<@165003253547794433>]                <- duration + requester
      -# Song By: 蓮ノ空女学院スクールアイドルクラブ          <- artist
- Start moment: the first MatchBox voice packet after >= SILENCE_GAP s of none (voice_listen.watch: packet arrival
  times only; nothing is decoded or stored, other people's audio is ignored).
- Relay: aiohttp WebSocket on RELAY_HOST:RELAY_PORT/egao, public as ws://43.134.127.115:8080/egao (Caddy, plain ws:
  no domain for a certificate). On connect the server sends {"type":"challenge","nonce":"<hex>"}. Clients answer within
  5 s with {"type":"auth","hmac":"<hex HMAC-SHA256(key, nonce)>"} (preferred: the key never travels) or the brief's
  {"type":"auth","key":...} (works, but sends the key in clear over ws://), then get
  "state"; the server pushes song_start / song_stop / ping. All times are elapsedMs (no clock times).
- OPEN (default, user's choice 2026-12-11): no key needed, clients get "state" as soon as they connect.
  Set EGAO_OPEN=0 to require keys again:
- Keys: KEYS_FILE {"<key>": "member name"} (mode 600), re-read when it changes. Make one with:
      venv/bin/python egao_relay.py add-key "<member name>"     (prints the key)
      venv/bin/python egao_relay.py list-keys / remove-key "<member name>"
"""
import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import time

import discord
from discord.ext import commands

HERE = os.path.dirname(os.path.abspath(__file__))
GUILD_ID = int(os.environ.get("EGAO_GUILD_ID", 815841442584592406))            # Egao no Tensai Team
MATCHBOX_USER_ID = int(os.environ.get("MATCHBOX_USER_ID", 1145363441524166758))
MUSIC_TEXT_CHANNEL_ID = int(os.environ.get("MUSIC_TEXT_CHANNEL_ID", 0)) or None  # optional filter
RELAY_HOST = os.environ.get("EGAO_RELAY_HOST", "127.0.0.1")
RELAY_PORT = int(os.environ.get("RELAY_PORT", 8765))
KEYS_FILE = os.environ.get("KEYS_FILE", os.path.join(HERE, "egao_keys.json"))
OPEN = os.environ.get("EGAO_OPEN", "1") == "1"   # user, 2026-12-11: open to anyone, no key needed (song info only)
SILENCE_GAP = float(os.environ.get("SILENCE_GAP", 0.3))      # measured: 0.6-3.0 s between songs, never >0.1 s inside
LAG_GAP = float(os.environ.get("LAG_GAP", 0.3))                # brief EgaoLyrics-lag-fix.md: mid-song gap = a lag
MIN_CORRECTION = float(os.environ.get("MIN_CORRECTION", 0.25))  # only re-send when the lag grew this much (s)
NORMAL_STEP = 0.02                                              # one packet = 20 ms: that much of any gap is normal
PAIR_WINDOW = float(os.environ.get("PAIR_WINDOW", 5.0))
FALLBACK_AFTER = float(os.environ.get("FALLBACK_AFTER", 8.0))

log = logging.getLogger("chii.egao")
if not log.handlers:   # own log file: song starts, lags, connections (no keys, no audio)
    _h = logging.FileHandler(os.path.join(HERE, "notes", "egao.log"), encoding="utf-8")
    _h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)


# ---------- member keys ----------
def _load_keys():
    try:
        with open(KEYS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def _save_keys(keys):
    tmp = KEYS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(keys, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, KEYS_FILE)


def _check_hmac(nonce, digest):
    """Challenge-response: the client sends HMAC-SHA256(key, nonce) as hex, so the key never crosses the network."""
    if not isinstance(digest, str):
        return None
    for k, name in _load_keys().items():
        want = hmac.new(k.encode(), nonce.encode(), "sha256").hexdigest()
        if hmac.compare_digest(want, digest.lower()):
            return name
    return None


def _check_key(key):
    if not isinstance(key, str):
        return None
    for k, name in _load_keys().items():   # re-read every time: adding/removing a key needs no restart
        if hmac.compare_digest(k.encode(), key.encode()):
            return name
    return None


# ---------- Now Playing parser ----------
def _texts(components):
    """All TextDisplay contents inside a components-v2 tree (works on discord.py objects and raw dicts)."""
    out = []
    for c in components or []:
        content = c.get("content") if isinstance(c, dict) else getattr(c, "content", None)
        if isinstance(content, str):
            out.append(content)
        for attr in ("components", "children"):
            sub = c.get(attr) if isinstance(c, dict) else getattr(c, attr, None)
            if sub:
                out += _texts(sub)
    return out


def _cover(components):
    for c in components or []:
        acc = c.get("accessory") if isinstance(c, dict) else getattr(c, "accessory", None)
        if acc is not None:
            media = acc.get("media") if isinstance(acc, dict) else getattr(acc, "media", None)
            url = (media or {}).get("url") if isinstance(media, dict) else getattr(media, "url", None)
            if url:
                return url
        for attr in ("components", "children"):
            sub = c.get(attr) if isinstance(c, dict) else getattr(c, attr, None)
            if sub:
                u = _cover(sub)
                if u:
                    return u
    return None


YT_ID = re.compile(r"(?:youtu\.be/|youtube\.com/(?:watch\?v=|shorts/|embed/))([A-Za-z0-9_-]{11})")


def parse_now_playing(message):
    """Return the song dict if this is MatchBox's Now Playing message, else None. Missing fields become None."""
    text = "\n".join(_texts(getattr(message, "components", None)))
    if not text and message.embeds:   # fall back to an embed, in case MatchBox changes format
        e = message.embeds[0]
        text = "\n".join(x for x in [e.title or "", e.description or ""] + [f.value for f in e.fields] if x)
    if not re.search(r"Now Playing", text, re.I):
        return None
    m = re.search(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", text)
    title = m.group(1).strip() if m else None
    url = m.group(2) if m else None
    if title is None:
        lines = [l for l in text.splitlines() if l.strip() and "Now Playing" not in l]
        title = lines[0].strip("# *") if lines else None
    yt = YT_ID.search(url or "")
    dur = re.search(r"(?:(\d+):)?(\d{1,2}):(\d{2})\s*•", text)
    duration_ms = None
    if dur:
        h, mnt, s = int(dur.group(1) or 0), int(dur.group(2)), int(dur.group(3))
        duration_ms = ((h * 60 + mnt) * 60 + s) * 1000
    req = re.search(r"•\s*\[?<@!?(\d+)>", text)
    artist = re.search(r"Song By:\s*(.+)", text)
    return {
        "songId": str(message.id),
        "title": title,
        "artist": artist.group(1).strip() if artist else None,
        "youtubeId": yt.group(1) if yt else None,
        "url": url,
        "durationMs": duration_ms,
        "requestedBy": req.group(1) if req else None,   # user id, turned into a name below
        "coverUrl": _cover(getattr(message, "components", None)),
    }


# ---------- lag correction (EgaoLyrics-lag-fix.md) ----------
class LagTracker:
    """The current song's clock: 0:00 at `start`, minus every mid-song stall of MatchBox's audio."""

    def __init__(self, start, duration_ms=None):
        self.start = start
        self.duration_ms = duration_ms
        self.lag_total = 0.0
        self.lag_sent = 0.0

    def elapsed_ms(self, now):
        return max(0, round((now - self.start - self.lag_total) * 1000))

    def song_is_over(self, now):
        return bool(self.duration_ms) and self.elapsed_ms(now) >= self.duration_ms - 1000

    def resume(self, now, gap):
        """Audio came back after `gap` s of silence. Returns the lag (s) to announce, or None."""
        if gap < LAG_GAP or self.song_is_over(now - gap):   # normal jitter, or the silence after the song's end
            return None
        self.lag_total += gap - NORMAL_STEP
        if self.lag_total - self.lag_sent >= MIN_CORRECTION:
            added = self.lag_total - self.lag_sent
            self.lag_sent = self.lag_total
            return added
        return None


# ---------- the cog ----------
class EgaoRelay(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.clients = {}            # ws -> member name (authenticated only)
        self.current = None          # {"info": {...}, "start": monotonic, "source": "audio"/"estimated"}
        self.pending_np = None       # (info, monotonic)
        self.audio_start = None      # monotonic time of the latest audio start (not yet paired)
        self.last_packet = 0.0       # written by the receive thread
        self.runner = None
        self.ping_task = None
        self.fallback_handle = None

    # --- lifecycle ---
    async def cog_load(self):
        from aiohttp import web
        app = web.Application()
        app.router.add_get("/egao", self.ws_handler)
        app.router.add_get("/egao/", self.ws_handler)
        app.router.add_get("/egao/health", lambda r: web.json_response({"ok": True, "clients": len(self.clients), "song": self._song_payload()}))
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        await web.TCPSite(self.runner, RELAY_HOST, RELAY_PORT).start()
        self.ping_task = asyncio.create_task(self._pinger())
        log.info("EgaoLyrics relay on %s:%s", RELAY_HOST, RELAY_PORT)
        if self.bot.is_ready():
            asyncio.create_task(self.follow_matchbox())

    async def cog_unload(self):
        if self.ping_task:
            self.ping_task.cancel()
        for ws in list(self.clients):
            await ws.close()
        if self.runner:
            await self.runner.cleanup()

    @commands.Cog.listener()
    async def on_ready(self):
        await self.follow_matchbox()

    # --- Step 3: follow MatchBox in voice ---
    def _matchbox_channel(self):
        g = self.bot.get_guild(GUILD_ID)
        if not g:
            return None
        for ch in list(g.voice_channels) + list(g.stage_channels):
            if MATCHBOX_USER_ID in ch.voice_states:
                return ch
        return None

    async def follow_matchbox(self):
        import voice_listen
        g = self.bot.get_guild(GUILD_ID)
        if not g:
            return
        ch = self._matchbox_channel()
        vc = g.voice_client
        own = bool(vc and getattr(vc, "_chii_own", False))   # her own session (music/talk/ears)
        if ch is None:
            if vc and isinstance(vc, voice_listen.VoiceRecvClient) and not own:
                await vc.disconnect(force=True)
            return
        if own and vc.channel == ch and not getattr(vc, "_egao_watch", False):
            voice_listen.watch(vc, MATCHBOX_USER_ID, self._packet)   # same room: watch MatchBox on her session
            vc._egao_watch = True
            return
        if vc and vc.channel == ch and isinstance(vc, voice_listen.VoiceRecvClient) and vc.is_listening():
            return
        if vc and (own or not isinstance(vc, voice_listen.VoiceRecvClient)):
            log.info("Egao: Chii-sama's own music is using voice here; song starts will be estimated")
            return
        if vc:
            await vc.disconnect(force=True)
        try:
            vc = await ch.connect(cls=voice_listen.VoiceRecvClient, self_deaf=False, self_mute=True)
            voice_listen.watch(vc, MATCHBOX_USER_ID, self._packet)
            log.info("Egao: listening for MatchBox in #%s", ch.name)
        except Exception:
            log.exception("Egao: could not join MatchBox's voice channel")

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        if member.guild.id != GUILD_ID or member.id != MATCHBOX_USER_ID:
            return
        if after.channel is None and before.channel is not None:   # MatchBox left
            await self._stop()
            vc = member.guild.voice_client
            import voice_listen
            if vc and isinstance(vc, voice_listen.VoiceRecvClient) and not getattr(vc, "_chii_own", False):
                await vc.disconnect(force=True)
        elif after.channel is not None and after.channel != before.channel:
            await self.follow_matchbox()

    # --- Step 4: start detection ---
    def _packet(self, t):   # receive thread: only hand off at the start of a packet run
        gap = t - self.last_packet
        self.last_packet = t
        if gap >= min(SILENCE_GAP, LAG_GAP):   # only the first packet after a stall leaves this thread
            self.bot.loop.call_soon_threadsafe(self._audio_started, t, gap)

    def _audio_started(self, t, gap=1e9):
        cur = self.current
        new_song_waiting = self.pending_np is not None and abs(t - self.pending_np[1]) <= PAIR_WINDOW
        if cur and not new_song_waiting and gap < 1e6:   # mid-song stall (a skip comes with a new Now Playing)
            lag = cur["clock"].resume(t, gap)
            if cur["clock"].lag_total and gap >= LAG_GAP and not cur["clock"].song_is_over(t - gap):
                log.info("egao: MatchBox lag %.2fs in %r, total %.2fs", gap, cur["info"].get("title"), cur["clock"].lag_total)
            if lag is not None:
                asyncio.ensure_future(self._broadcast({"type": "state", "song": self._song_payload(), "reason": "lag",
                                                       "lagMs": round(lag * 1000)}))
        if gap >= SILENCE_GAP:
            log.info("Egao: MatchBox audio started")
            self.audio_start = t
            self._try_pair()

    def _now_playing(self, info):
        now = time.monotonic()
        self.pending_np = (info, now)
        if self.audio_start is not None and now - self.audio_start > PAIR_WINDOW:
            self.audio_start = None   # stale audio start from an earlier song
        self._try_pair()
        if self.pending_np:
            if self.fallback_handle:
                self.fallback_handle.cancel()
            self.fallback_handle = self.bot.loop.call_later(FALLBACK_AFTER, self._fallback, info)

    def _try_pair(self):
        if self.pending_np and self.audio_start is not None:
            info, np_time = self.pending_np
            if abs(self.audio_start - np_time) <= PAIR_WINDOW:
                start = self.audio_start
                self.pending_np = self.audio_start = None
                asyncio.ensure_future(self._start(info, start, "audio"))

    def _fallback(self, info):
        if self.pending_np and self.pending_np[0] is info:
            np_time = self.pending_np[1]
            self.pending_np = self.audio_start = None
            asyncio.ensure_future(self._start(info, np_time, "estimated"))

    async def _start(self, info, start, source):
        if self.fallback_handle:
            self.fallback_handle.cancel()
            self.fallback_handle = None
        rid = info.get("requestedBy")
        if rid and rid.isdigit():
            g = self.bot.get_guild(GUILD_ID)
            m = g.get_member(int(rid)) if g else None
            if m is None and g:
                try:
                    m = await g.fetch_member(int(rid))
                except Exception:
                    m = None
            info["requestedBy"] = m.display_name if m else rid
        self.current = {"info": info, "start": start, "source": source, "clock": LagTracker(start, info.get("durationMs"))}
        log.info("Egao: song_start %r (%s)", info.get("title"), source)
        await self._broadcast({"type": "song_start", **self._song_payload()})

    async def _stop(self):
        if self.current:
            sid = self.current["info"]["songId"]
            self.current = None
            await self._broadcast({"type": "song_stop", "songId": sid})
        self.pending_np = self.audio_start = None

    # --- Step 2: read MatchBox's messages ---
    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.id != MATCHBOX_USER_ID or not message.guild or message.guild.id != GUILD_ID:
            return
        if MUSIC_TEXT_CHANNEL_ID and message.channel.id != MUSIC_TEXT_CHANNEL_ID:
            return
        try:
            info = parse_now_playing(message)
        except Exception:
            log.exception("Egao: Now Playing parse failed")
            return
        if info and (not self.current or self.current["info"]["songId"] != info["songId"]):
            self._now_playing(info)

    @commands.Cog.listener()
    async def on_message_edit(self, before, after):
        await self.on_message(after)

    # --- Step 5: relay ---
    def _song_payload(self):
        if not self.current:
            return None
        return {**self.current["info"], "elapsedMs": self.current["clock"].elapsed_ms(time.monotonic()),
                "startSource": self.current["source"]}

    async def _broadcast(self, obj):
        for ws in list(self.clients):
            try:
                await ws.send_json(obj)
            except Exception:
                self.clients.pop(ws, None)

    async def _pinger(self):
        while True:
            await asyncio.sleep(30)
            await self._broadcast({"type": "ping"})

    async def ws_handler(self, request):
        from aiohttp import web, WSMsgType
        ws = web.WebSocketResponse(heartbeat=None)
        await ws.prepare(request)
        if OPEN:   # no login: state right away; an "auth" from older clients just gets the state again
            return await self._serve(ws, request.remote or "guest")
        name = None
        nonce = secrets.token_hex(16)
        await ws.send_json({"type": "challenge", "nonce": nonce})   # clients that don't use it can ignore it
        try:
            msg = await asyncio.wait_for(ws.receive(), timeout=5)
            if msg.type == WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    data = {}
                if isinstance(data, dict) and data.get("type") == "auth":
                    name = _check_hmac(nonce, data["hmac"]) if "hmac" in data else _check_key(data.get("key"))
        except asyncio.TimeoutError:
            pass
        if not name:
            await ws.close(code=4001, message=b"auth failed")
            return ws
        return await self._serve(ws, name)

    async def _serve(self, ws, name):
        from aiohttp import WSMsgType
        log.info("Egao: %s connected", name)
        self.clients[ws] = name
        await ws.send_json({"type": "state", "song": self._song_payload()})
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    continue
                if isinstance(data, dict) and data.get("type") in ("resync", "auth"):
                    await ws.send_json({"type": "state", "song": self._song_payload()})
        finally:
            self.clients.pop(ws, None)
            log.info("Egao: %s disconnected", name)
        return ws


async def setup(bot):
    await bot.add_cog(EgaoRelay(bot))


if __name__ == "__main__":   # key management
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    keys = _load_keys()
    if cmd == "add-key" and len(sys.argv) > 2:
        k = secrets.token_urlsafe(24)
        keys[k] = sys.argv[2]
        _save_keys(keys)
        print(k)
    elif cmd == "remove-key" and len(sys.argv) > 2:
        keys = {k: v for k, v in keys.items() if v != sys.argv[2]}
        _save_keys(keys)
        print("removed", sys.argv[2])
    elif cmd == "list-keys":
        for v in keys.values():
            print(v)
    else:
        print(__doc__)
