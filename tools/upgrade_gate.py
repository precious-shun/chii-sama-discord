"""Bot-side half of the self-upgrade system (PROTECTED: upgrades never touch tools/).

- queue_upgrade(): put a gap on the upgrader's queue.
- status_text(): recent upgrade jobs for her upgrade_status tool.
- setup(bot): the Approve / Reject / Revert buttons in the owner's DMs. Only the
  owner's click writes a decision; the upgrader service acts on it.
"""
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone, timedelta

import discord

REPO = "/opt/chii-sama"
QUEUE = os.path.join(REPO, "upgrades", "queue")
JOBS = os.path.join(REPO, "upgrades", "jobs")
OWNER_ID = 165003253547794433
_ACTIONS = {"approve": "Approved, applying it now.", "reject": "Rejected, nothing changes.",
            "revert": "Reverting it now."}


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:60]


def queue_upgrade(gap, note="", requested_by="", channel_id=0, source="gap", analysis="", message="",
                  message_id=0, evidence="", chain=0):
    os.makedirs(QUEUE, exist_ok=True)
    slug = _slug(gap)
    for fn in os.listdir(QUEUE):
        try:
            if json.load(open(os.path.join(QUEUE, fn))).get("slug") == slug:
                return "already queued"
        except Exception:
            pass
    jid = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:4]
    item = {"id": jid, "slug": slug, "gap": gap[:500], "note": note[:800], "requested_by": requested_by,
            "channel_id": str(channel_id or ""), "source": source, "analysis": analysis,
            "message": message[:600], "message_id": str(message_id or ""), "evidence": evidence[:3000],
            "chain": int(chain), "created": time.time()}
    tmp = os.path.join(QUEUE, f".{jid}.tmp")
    json.dump(item, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
    os.replace(tmp, os.path.join(QUEUE, f"{jid}.json"))
    return jid


_PLAIN = {"queued": "queued", "drafting": "being written", "checking": "being checked", "reviewed": "being checked",
          "retrying": "being fixed", "tested": "tested", "awaiting_approval": "waiting for Izumi-sama's OK",
          "approved": "approved", "restarting": "going live", "waiting_clean": "waiting to go live",
          "live": "live", "no_change": "skipped (no change needed)", "rejected": "rejected by Izumi-sama",
          "rejected_by_gate": "blocked (touched protected parts)", "failed": "failed",
          "reverted": "rolled back (it broke something)", "reverted_by_owner": "reverted by Izumi-sama",
          "broken": "needs a human"}


def status_text(limit=8):
    rows = []
    if os.path.isdir(JOBS):
        for d in os.listdir(JOBS):
            try:
                rows.append(json.load(open(os.path.join(JOBS, d, "state.json"), encoding="utf-8")))
            except Exception:
                pass
    rows.sort(key=lambda j: j.get("created", 0), reverse=True)
    queued = len([f for f in os.listdir(QUEUE) if f.endswith(".json")]) if os.path.isdir(QUEUE) else 0
    tz = timezone(timedelta(hours=7))
    out = [f"{queued} idea(s) waiting in the queue (max 3 gap upgrades a day; Izumi-sama's requests skip the line)."]
    for j in rows[:limit]:
        title = (j.get("summary") or {}).get("title") or j.get("gap", "")[:80]
        when = datetime.fromtimestamp(j.get("created", 0), tz).strftime("%m-%d %H:%M")
        out.append(f"- {when}: {title} [{_PLAIN.get(j.get('status'), j.get('status'))}]")
    return "\n".join(out)


async def _on_interaction(interaction: discord.Interaction):
    data = interaction.data or {}
    cid = str(data.get("custom_id", ""))
    if not cid.startswith("upg:"):
        return
    try:
        _, action, jid = cid.split(":", 2)
    except ValueError:
        return
    if interaction.user.id != OWNER_ID:
        await interaction.response.send_message("Only Izumi-sama can decide on my upgrades.", ephemeral=True)
        return
    if action not in _ACTIONS or not re.fullmatch(r"[A-Za-z0-9-]{6,40}", jid) or not os.path.isdir(os.path.join(JOBS, jid)):
        await interaction.response.send_message("I don't know that upgrade.", ephemeral=True)
        return
    path = os.path.join(JOBS, jid, "decision.json")
    json.dump({"decision": action, "by": interaction.user.id, "at": time.time()}, open(path, "w"))
    content = (interaction.message.content if interaction.message else "") + f"\n\n**{_ACTIONS[action]}**"
    try:
        await interaction.response.edit_message(content=content[:2000], view=None)
    except Exception:
        await interaction.response.send_message(_ACTIONS[action], ephemeral=True)


def setup(bot):
    bot.add_listener(_on_interaction, "on_interaction")
