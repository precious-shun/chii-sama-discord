"""Tests from EgaoLyrics-lag-fix.md, against egao_relay's real code, with fake packet times (no Discord)."""
import asyncio, os, sys, time, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import egao_relay as E


def stream(clock, times):
    """Feed packet arrival times through the same filter as EgaoRelay._packet; return the corrections sent."""
    sent, last = [], None
    for t in times:
        if last is not None:
            gap = t - last
            if gap >= min(E.SILENCE_GAP, E.LAG_GAP):
                lag = clock.resume(t, gap)
                if lag is not None:
                    sent.append(round(lag, 3))
        last = t
    return sent


def every(a, b, step=0.02):
    n = int(round((b - a) / step))
    return [a + i * step for i in range(n + 1)]


def test_one_lag():
    c = E.LagTracker(start=0.0, duration_ms=300000)
    sent = stream(c, every(0, 10) + every(11.5, 15))
    assert len(sent) == 1, sent
    assert abs(c.lag_total - 1.48) < 0.005, c.lag_total
    assert abs(c.elapsed_ms(15.0) - 13520) <= 5, c.elapsed_ms(15.0)


def test_small_gaps():
    c = E.LagTracker(0.0, 300000)
    t, times = 0.0, []
    for _ in range(20):                      # gaps of 0.15 s never count
        times += every(t, t + 1); t = times[-1] + 0.15
    assert stream(c, times) == [] and c.lag_total == 0
    c = E.LagTracker(0.0, 300000)
    t, times = 0.0, []
    for _ in range(10):                      # ten gaps of 0.32 s: 0.30 lag each
        times += every(t, t + 1); t = times[-1] + 0.32
    times += every(t, t + 1)
    sent = stream(c, times)
    assert abs(c.lag_total - 3.0) < 0.01, c.lag_total
    assert len(sent) == 10 and all(s >= E.MIN_CORRECTION for s in sent), sent   # each 0.30 >= 0.25


def test_min_correction_accumulates():
    E_MIN = E.MIN_CORRECTION
    c = E.LagTracker(0.0, 300000)
    sent = stream(c, every(0, 5) + every(5.31, 10) + every(10.31, 15))   # two 0.29 lags (0.31 - 0.02)
    # any counted lag is >= LAG_GAP - NORMAL_STEP = 0.28 s >= MIN_CORRECTION, so each one is sent
    assert len(sent) == 2 and abs(c.lag_total - 0.58) < 0.01, (sent, c.lag_total)


def test_end_of_song_not_a_lag():
    c = E.LagTracker(0.0, 10000)             # 10 s song
    sent = stream(c, every(0, 9.5) + every(12.0, 14))   # silence after 9.5 s (>= 10 - 1 s) = next song
    assert sent == [] and c.lag_total == 0, (sent, c.lag_total)


def test_health_and_state_use_corrected_position():
    cog = E.EgaoRelay(types.SimpleNamespace(loop=None))
    now = time.monotonic()
    info = {"songId": "1", "title": "t", "durationMs": 300000}
    cog.current = {"info": info, "start": now - 20, "source": "audio", "clock": E.LagTracker(now - 20, 300000)}
    cog.current["clock"].resume(now - 5, 1.5)        # a 1.5 s lag 5 s ago
    p = cog._song_payload()
    assert abs(p["elapsedMs"] - 18520) <= 50, p["elapsedMs"]


if __name__ == "__main__":
    for name, f in list(globals().items()):
        if name.startswith("test_"):
            f(); print("PASS", name)
