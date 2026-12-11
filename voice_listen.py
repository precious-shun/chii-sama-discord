"""Voice receive for Chii-sama, with Discord's end-to-end voice encryption (DAVE).

discord-ext-voice-recv (0.5.2a179, June 2025) only removes the transport encryption. Since Discord turned on
DAVE, the opus frames inside are still end-to-end encrypted, so the add-on would hand the decoder garbage.
discord.py 2.7 already keeps a davey.DaveSession for the call (it uses it to *send*); this module makes the
add-on's packet reader also run DaveSession.decrypt() on every received audio frame, keyed by the speaker's
user id (looked up from the packet's SSRC).

Install once (keeps PyNaCl 1.6.2 that discord.py's voice needs):
    /opt/chii-sama/venv/bin/pip install --no-deps discord-ext-voice-recv==0.5.2a179

Use:
    import voice_listen                     # applies the patch
    vc = await channel.connect(cls=voice_listen.VoiceRecvClient, self_deaf=False)
    vc.listen(voice_listen.OnlyUser(target_user_id, voice_listen.voice_recv.BasicSink(on_audio)))

Privacy: only listen to the people the server agreed to (OnlyUser drops everyone else before decoding).
"""
import logging

from discord.ext import voice_recv
from discord.ext.voice_recv import reader as _reader
from discord.ext.voice_recv.voice_client import VoiceRecvClient  # noqa: F401  (re-exported for callers)

try:
    import davey
except ImportError:  # discord.py without E2EE voice: nothing to do
    davey = None

log = logging.getLogger("chii.voice_listen")
_orig_init = _reader.AudioReader.__init__


def _patched_init(self, sink, voice_client, *args, **kwargs):
    _orig_init(self, sink, voice_client, *args, **kwargs)
    transport_decrypt = self.decryptor.decrypt_rtp

    def decrypt_rtp(packet):
        data = transport_decrypt(packet)
        state = getattr(voice_client, "_connection", None)
        session = getattr(state, "dave_session", None)
        if davey is None or session is None or not getattr(state, "dave_protocol_version", 0) or not data:
            return data
        user_id = voice_client._ssrc_to_id.get(packet.ssrc)
        if user_id is None:  # speaker not identified yet: can't pick the key, drop the frame as silence
            return b"\xf8\xff\xfe"
        try:
            return session.decrypt(user_id, davey.MediaType.audio, bytes(data))
        except Exception:
            if session.can_passthrough(user_id):  # transition window: unencrypted frames are allowed
                return data
            log.debug("DAVE decrypt failed for user %s", user_id)
            return b"\xf8\xff\xfe"  # opus silence frame instead of noise

    self.decryptor.decrypt_rtp = decrypt_rtp


_reader.AudioReader.__init__ = _patched_init


class OnlyUser(voice_recv.AudioSink):
    """Pass audio from one user only to the wrapped sink; everyone else is ignored."""

    def __init__(self, user_id, sink):
        super().__init__()
        self.user_id = int(user_id)
        self.sink = sink

    def wants_opus(self):
        return self.sink.wants_opus()

    def write(self, user, data):
        if user is not None and user.id == self.user_id:
            self.sink.write(user, data)

    def cleanup(self):
        self.sink.cleanup()
