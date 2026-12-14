# Chii-sama Discord Bot

A Discord bot roleplaying as **Chitose Karasuma** from *Girlish Number*. She chats, runs the server as a co-admin
through AI tool calls, plays music, talks and listens in voice chat, and can upgrade her own code (with the owner's
approval). Built with Python, discord.py and SQLite.

- **Brain:** Claude (Sonnet) through a local [Hermes Agent](#architecture) bridge, with Google Gemini as the automatic fallback.
- **Voice:** speaks her replies in Japanese with a private Fish Audio voice (per mood), and hears members through
  Discord's end-to-end encrypted voice (DAVE) + Groq Whisper when they say her name.

---

## What she can do

### Chat
- Replies when someone says **Chii-sama / Chitose / Karasuma**, @mentions her, replies to her, or follows up shortly after she spoke.
- Tags every message `[direct]` / `[mention]` / `[insult]` first, so she only answers people actually talking to her.
- Remembers facts she's taught (`save_knowledge`), searches the server's history, reads links, web search, reads images.
- Sends reaction GIFs from her saved collection (with cooldowns, never after admin actions).

### Co-admin (AI function calling)
She calls these tools herself when a message asks for it; admin-only actions check the caller's permissions.

| Area | Tools |
|---|---|
| Messages | `delete_message`, `set_message_pin`, `purge_messages`, `search_server_history`, `read_reactions`, `find_image_in_history` |
| Roles | `manage_role`, `create_role`, `edit_role`, `move_role`, `delete_role`, `list_roles`, `reaction_role_menu` |
| Channels & threads | `create_channel`, `rename_channel`, `list_channels`, `delete_channel`, `set_channel_privacy`, `set_channel_slowmode`, `archive_channel`, `create_thread`, `archive_thread`, `unarchive_thread`, `delete_thread` |
| Server | `edit_server_settings`, `set_server_icon`, `set_nickname`, `create_invite`, `revoke_invite`, `create_webhook`, `delete_webhook`, `check_audit_log`, `create_event`, `edit_event`, `cancel_event` |
| Emoji / stickers / sounds | `steal_emoji`, `add_emoji`, `remove_emoji`, `search_emoji_site`, `backfill_server_emojis`, `add_sticker`, `list_soundboard_sounds`, `steal_soundboard_sound` |
| Voice | `join_voice_channel`, `leave_voice_channel` |
| Web & media | `web_search`, `read_link`, `read_artifact`, `transcribe_video`, `get_lyrics`, `show_avatar`, `send_reaction_gif` |
| Image studio | `list_images`, `inspect_images`, `gather_images`, `search_image`, `compose_image`, `use_template`, `generate_art`, `post_image` |
| Love Live! | `list_lovelive_concerts`, `search_lovelive_site` |
| Backups | `start_backup`, `stop_backup` (channel message/attachment backups) |
| Herself | `save_knowledge`, `resolve_member_mention`, `switch_ai_model`, `log_capability_gap`, `inspect_code`, `request_upgrade`, `upgrade_status` |

### Voice
- **Music:** `/play`, `/pause`, `/resume`, `/skip`, `/queue`, `/nowplaying`, `/stop`, `/leave` (yt-dlp + PO-Token provider → ffmpeg).
- **Speaking** (`chii_voice.py`): when the person talking to her is in her voice channel, her reply is also said out loud:
  Hermes rewrites it as 1–3 short spoken Japanese lines (私 / このちー様, her own tone, quoted words kept verbatim in
  their own language), each with a mood (normal / happy / annoyed / soft → its own private Fish Audio voice), voiced in
  parallel, loudness-matched and joined.
- **Hearing** (`voice_ears.py`): per-member DAVE decrypt + opus decode → sentence cut at pauses → Groq
  `whisper-large-v3-turbo` (batched, rate-capped for the free tier) → only sentences containing her name are kept
  (fuzzy match, Japanese too; a bare "Chitose…" waits for the rest) → posted as `🎙️ name: text` in the voice channel's
  chat and answered like a typed message. Members with the **🔇 Don't listen to me** role are never decoded; she
  announces that she's listening; no audio is stored.
- **EgaoLyrics relay** (`egao_relay.py`): follows the MatchBox music bot in voice, detects song starts from packet
  timing (with lag correction) and streams `song_start` / `elapsedMs` to the EgaoLyrics app over a WebSocket.
- Posts lyrics under MatchBox's "Now Playing" card for each new song.

### Background jobs
- YouTube channel watcher: new uploads and live streams, with live-status tracking.
- Love Live! watch-order board (past events struck through) and event-sheet watcher, daily.
- Channel backups, emoji collecting, automatic capability-gap analysis when she couldn't do something.

### Self-upgrade
When she can't do something she logs a capability gap. The owner (or she, on the owner's request) can queue an
upgrade with `request_upgrade`: the `chii-upgrader` service (`tools/upgrader.py`) has Claude Code draft the change on
its own branch, runs the gate (`tools/upgrade_gate.py`: owner approval, review, tests), applies it with automatic
rollback, and she announces the result in her own voice. `upgrade_status` reports progress.

---

## Commands

### General Use

| Command | Description | Parameters |
|---|---|---|
| `/ask` | Ask Chii-sama a question | `question` |
| `/roast` | Have Chii-sama roast a server member | `target` (mention) |
| `/8ball` | Ask the magic 8-ball | `question` |
| `/pick` | Pick one option at random from a list | `options` (comma-separated) |
| `/daily` | Claim 100 coins once per day | — |
| `/coins` | Check your coin balance | — |
| `/leaderboard` | Show the top 10 coin holders | — |
| `/rps` | Rock paper scissors vs Chii-sama — win 50 coins | `choice` |
| `/draw` | Generate an image from a prompt | `prompt` |
| `/urban` | Look up a term on Urban Dictionary (paginated) | `term` |
| `/cm` | Make Chii-sama send a message as herself *(DM/puppet ppl only)* | `message` |
| `/see` | Have Chii-sama describe an image | `image`, `question`\* |
| `/play` `/pause` `/resume` `/skip` `/queue` `/nowplaying` `/stop` `/leave` | Music in voice | `query` (for `/play`) |

**Passive triggers (no command needed):**
- Mentioning **Chii-sama**, **Chitose**, or **Karasuma** in a message triggers a reply
- @mentioning the bot triggers a reply
- Replying to one of Chii-sama's messages continues the conversation
- Saying her name **out loud** in her voice channel (see Voice → Hearing)
- `?beyond <url or ID>` links a D&D Beyond character sheet to your account (shorthand alternative to `/linkcharacter`)

---

### D&D Use

#### Player Commands

| Command | Description | Parameters |
|---|---|---|
| `/linkcharacter` | Link your D&D Beyond character sheet for roll modifiers | `url` (URL or character ID) |
| `/dndskillissue` | Get Gemini-powered tactical advice based on your linked character sheet | `obstacle` |
| `/footnote` | Add a personal note to a main quest in the journal | `name` (quest), `footnote` |
| `/questjournal` | Show the party's current quest journal | — |

#### DM / Admin Commands *(DM or puppet ppl role required)*

| Command | Description | Parameters |
|---|---|---|
| `/setcampaign` | Set the active campaign name for this server | `name` |
| `/rollrequest` | Request up to 6 players to roll a skill check with interactive buttons | `check`, `player1–6`, `mode1–6`, `everyone`, `required` |
| `/sessionstart` | Start recording a session in the current channel | — |
| `/sessionend` | End the session and generate a structured summary | — |
| `/createquest` | Add a new main or side quest to the journal | `quest_type`, `name`, `objective`, `description` |
| `/updatequest` | Update quest status, description, or objectives | `quest_type`, `name`, `status`\*, `objective`\*, `description`\*, `add_objective`\* |
| `/deletequest` | Delete a quest from the journal | `quest_type`, `name` |

\* optional

**Passive triggers (D&D):**
- Saying **"quest journal"** in a channel with an active session generates a storyteller-style chronicle of the session so far plus up to 4 quest hook suggestions
- Adding a footnote announces `{character} scribbled something on #newbies-quest-journal` in the current channel

---

## Architecture

| File | What it is |
|---|---|
| `bot.py` | The bot: persona, triggers, slash commands, AI tool declarations + handlers, background loops |
| `hermes_bridge.py` | Sends prompts to the local Hermes Agent (Claude) at `HERMES_URL`; Gemini fallback in `bot.py` |
| `database.py` | SQLite: history, knowledge, coins, D&D quests/sessions |
| `music.py` | Music cog (yt-dlp → ffmpeg) |
| `studio.py` | Image studio (shelf, inspect, compose, templates, generate) |
| `chii_voice.py` | Speaking: spoken-Japanese rewrite, moods, Fish Audio TTS, playback |
| `voice_ears.py` | Hearing: DAVE + opus receive, Groq Whisper, wake word, opt-out |
| `voice_listen.py` | Voice receive helpers (discord-ext-voice-recv) used by the Egao relay |
| `egao_relay.py` | MatchBox listen-along WebSocket relay for EgaoLyrics |
| `lib/libopus.so.0` | Bundled opus decoder (no root needed) |
| `tools/upgrader.py`, `tools/upgrade_gate.py` | Self-upgrade service and its gate |
| `tools/stt_probe.py`, `tools/matchbox_probe.py` | Voice feasibility probes |

**Not in the repo** (local only): `.env` (keys), `chiisama.db` (memory/history), `notes/`, `studio/`, `backups/`,
the Hermes Agent install and its login, and the systemd units (`chiisama.service`, `chii-upgrader.service`).

### Environment (`.env`)
`DISCORD_TOKEN` · Gemini keys · `HERMES_URL` / `HERMES_BRIDGE` · `TAVILY_API_KEY` (web search) ·
`CF_ACCOUNT_ID` / `CF_API_TOKEN` and `PUTER_AUTH_TOKEN` (`/draw`) · `FISH_API_KEY`, `FISH_MODEL`, `FISH_VOICE_ID`,
`FISH_VOICE_HAPPY`, `FISH_VOICE_ANNOYED`, `FISH_VOICE_SOFT` (speaking) · `GROQ_API_KEY`, optional `EARS_DEBUG_USERS`
(hearing) · `EGAO_*`, `MATCHBOX_USER_ID`, `RELAY_PORT` (Egao relay) · `MUSIC_TEXT_CHANNEL_ID`.

### Run
```
python -m venv venv && venv/bin/pip install -r requirements.txt
venv/bin/pip install --no-deps discord-ext-voice-recv   # keeps the PyNaCl version discord.py needs
venv/bin/python bot.py
```

---

## Changelog

### v1.4.0 — Voice: speaking and hearing (2026-12-13 – 2026-12-14)
- Speaks replies in voice chat in Japanese with a private Fish Audio voice; knows she has a voice
- Spoken line keeps her own point of view and tone; quoted words said verbatim in their own language
- Per-mood voices (normal / happy built; annoyed / soft ready), mood can change mid-reply (1–3 parts)
- **Ears:** hears members (DAVE E2EE decrypt + opus), Groq Whisper transcription, fuzzy wake word, 🎙️ transcript
  posts, answers out loud; 🔇 opt-out role, join announcement, free-tier rate cap
- Her own voice joins now listen as well as speak; Egao relay shares her session instead of moving it

---

### v1.3.0 — EgaoLyrics listen-along (2026-12-11 – 2026-12-12)
- Voice receive via discord-ext-voice-recv (packet timing only), MatchBox probe
- Relay follows MatchBox, pairs audio starts with Now Playing, streams over WebSocket (public, open mode)
- Lag correction and its own log

---

### v1.2.0 — More co-admin powers (2026-12-03 – 2026-12-11, mostly self-upgrades)
- Copy soundboard sounds (MP3 / OGG) from other servers
- Edit, reorder and move roles (incl. Server Booster), roles can target herself
- Full channel list, rename/regroup channels
- Join and leave voice channels; reaction-role menus
- Watch-order board strikes through past events

---

### v1.1.0 — Self-upgrade system (2026-12-02)
- `chii-upgrader` service: queue → Claude Code draft → gate (owner approval, review, tests) → apply with rollback
- `request_upgrade` / `upgrade_status` tools, announcements in her own voice
- Keeps going after failures: evidence, `inspect_code`, auto-retry when a new ability goes live
- Studio: resize designs, read reactions, read marked-up screenshots

---

### v1.0.0 — Claude brain + co-admin (2026-12-01)
- LLM routed through a local Hermes Agent (Claude) with Gemini fallback
- Function-calling co-admin: messages, roles, channels, threads, invites, webhooks, events, audit log, emoji, stickers
- Channel backups, emoji collecting, Love Live! tools, lyrics
- YouTube channel watcher (uploads + live streams), Love Live! watch board and event-sheet watcher
- Image studio (shelf, inspect, compose, templates, generate) and `gather_images` from any page
- Reaction GIFs, history search by author/images/dates, `read_artifact` via saved copies
- Automatic capability-gap analysis
- Music: yt-dlp piped into ffmpeg, audio-only formats

---

### v0.9.0 — Draw + music backend, quest journal (2026-06-22 – 2026-08-15)
- Puter as primary `/draw` backend (shows which backend made the image)
- `music.py` rewritten on yt-dlp
- Quest journal: professional session summary + potential quests, saved to DB with a permanent session log


### v0.8.0 — Urban Dictionary (2026-06-21)
- Add `/urban` command using the official Urban Dictionary API
- Results sorted by upvotes
- Paginate through definitions with ◀ Prev / Next ▶ buttons (wraps at end)
- Full embed: definition, example, vote counts, author, date written

---

### v0.7.0 — Roll Request Improvements (2026-06-12)
- `/rollrequest` now supports `everyone=True` to tag all campaign players at once
- Added `required` flag — shows "MAY roll" when set to False
- Buttons auto-populate for all linked campaign characters
- Fixed button rendering when using member cache vs. fetched members
- Fixed everyone/required choice ordering in Discord UI

---

### v0.6.1 — Music (experimental, non-functional) (2026-06-09 – 2026-06-12)
- Attempted `/play`, `/stop`, `/leave` music commands via yt-dlp, Invidious, Lavalink/wavelink, and InnerTube
- YouTube bot detection blocked every approach tried
- Music commands exist in code but are not reliably usable

---

### v0.6.0 — D&D Tactical Advisor + Homebrew Checks (2026-06-06 – 2026-06-08)
- Add `/dndskillissue` — Gemini-powered tactical advice based on linked D&D Beyond character sheet
- Pulls full character data: stats, skills, spells, inventory, feats, class features
- Automatically fetches party member sheets when mentioned in the situation description
- Splits long responses across multiple embeds
- Add **Hamingja** homebrew check (1d6, no modifiers)
- Add **Martial** and **Spiritual** composite checks (sum of multiple stat modifiers)
- `/setcampaign` command to name the active D&D campaign

---

### v0.5.0 — D&D Roll System (2026-06-05 – 2026-06-06)
- Add `/rollrequest` — DM requests skill checks from specific players with interactive buttons
- Supports up to 6 players, each with Normal / Advantage / Disadvantage mode
- Buttons are player-locked (only the tagged player can click their own button)
- Roll results posted as embeds with character portrait thumbnail
- Fuzzy autocomplete for check names (skills, abilities, saving throws, abbreviations)
- D&D Beyond character linking via `/linkcharacter` or `?beyond <url>`
- Roll modifiers automatically calculated from linked character sheet (proficiency, expertise, half-prof)
- Character name used as button label when a sheet is linked
- Natural 1 / natural max displayed in bold; nat 20 triggers 勝ったな！ガハハ！
- `/cm` command for DM to speak as the bot (DM/puppet ppl role only)

---

### v0.4.0 — Image Generation (2026-06-04 – 2026-06-05)
- Add `/draw` command — generates images from a text prompt
- Iterated through Imagen 4, Pollinations.ai, Stable Horde, Hugging Face FLUX, then settled on **Cloudflare Workers AI (FLUX.1-Schnell)**
- Prompt automatically boosted with quality tags
- Response includes a randomized Chitose flavor line

---

### v0.3.0 — News Awareness (2026-05-29)
- Chitose can now fetch and relay current headlines
- Staged behavior: deflects non-Japan news, actually checks for Japan news, mangles foreign news on third ask
- Headlines fetched via Google News RSS (Japan, Indonesia, world)
- Region auto-detected from conversation context

---

### v0.2.0 — Personality & Core Features (2026-05-25 – 2026-05-26)
- Major Chitose system prompt rewrite — deeper character layers, dark humor, self-awareness, relationship tiering, calculated cuteness, core motivation
- Added 勝ったな！ガハハ！ as Chitose's victory catchphrase
- Gemini key rotation with fallback to gemini-3.5-flash when all keys exhausted
- Follow-up detection — bot responds to messages in context even without a direct mention
- Add `/ask`, `/roast`, `/8ball` commands
- Add `/pick` — random choice from a comma-separated list
- Add `/daily`, `/coins`, `/leaderboard`, `/rps` — coin economy

---

### v0.1.0 — Initial Bot (2026-05-25)
- Discord bot as Chitose Karasuma, responding to name triggers and @mentions
- Google Gemini AI backend (gemini-2.5-flash)
- SQLite conversation history per channel
- Reply-chain awareness (detects when replying to the bot vs. others)
- `[direct]` / `[mention]` / `[insult]` response tagging system
