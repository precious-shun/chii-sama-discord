"""Packet timing from one voice user (EgaoLyrics listen-along, Step 1+).

Uses discord-ext-voice-recv (0.5.2a179, installed with --no-deps so PyNaCl stays at the 1.6.2 discord.py needs).
Nothing here decodes, decrypts beyond the add-on's normal transport layer, stores or forwards audio: we only note
WHEN a packet from the target user (MatchBox) arrives. The sender is known from the RTP header's SSRC, which Discord
maps to a user id over the (unencrypted) voice gateway, so the end-to-end encrypted (DAVE) payload is never touched.

    import voice_listen
    vc = await channel.connect(cls=voice_listen.VoiceRecvClient, self_deaf=False, self_mute=True)
    voice_listen.watch(vc, MATCHBOX_ID, on_packet)   # on_packet(t_monotonic) runs on the receive thread: keep it tiny
"""
import struct
import time

from discord.ext import voice_recv
from discord.ext.voice_recv import rtp
from discord.ext.voice_recv.voice_client import VoiceRecvClient  # noqa: F401  (re-exported for callers)


DEBUG = None   # set to {} to count every packet by SSRC (diagnostics)


class NullSink(voice_recv.AudioSink):
    """Takes raw (still encrypted) opus and throws it away: no decoder is ever created."""

    def wants_opus(self):
        return True

    def write(self, user, data):
        pass

    def cleanup(self):
        pass


def watch(vc, user_id, on_packet):
    """Start receiving on vc and call on_packet(time.monotonic()) for every RTP packet sent by user_id."""
    user_id = int(user_id)
    if not vc.is_listening():   # voice_ears may already be listening with its own sink: keep it
        vc.listen(NullSink())
    reader = vc._reader
    original = reader.callback

    def callback(packet_data):
        t = time.monotonic()
        if DEBUG is not None:
            DEBUG["all"] = DEBUG.get("all", 0) + 1
        if len(packet_data) >= 12 and not rtp.is_rtcp(packet_data):
            ssrc = struct.unpack_from(">I", packet_data, 8)[0]
            if DEBUG is not None:
                DEBUG.setdefault("ssrc", {}).setdefault(ssrc, 0)
                DEBUG["ssrc"][ssrc] += 1
            if vc._ssrc_to_id.get(ssrc) == user_id:
                on_packet(t)
        original(packet_data)

    reader.callback = callback
    # the socket reader holds the bound method it was given; point it at ours
    try:
        vc._connection.remove_socket_listener(original)
        vc._connection.add_socket_listener(callback)
    except Exception:
        pass
    return reader
