"""Inspect synthesized PCM only. No recording, speaker identity or pitch shifting."""
import statistics
from collections import deque


class AbnormalAudio(ValueError):
    pass


def measure(pcm):
    if not pcm or len(pcm) % 2:
        raise AbnormalAudio("invalid_pcm")
    try:
        import numpy as np
    except ImportError:
        # A stripped-down installation can still validate levels and play.
        import audioop
        if audioop.max(pcm, 2) < 32:
            raise AbnormalAudio("silent")
        return None
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    peak = np.abs(samples)
    if np.max(peak) < 32:
        raise AbnormalAudio("silent")
    if np.count_nonzero(peak >= 32765) > len(peak) * .025:
        raise AbnormalAudio("clipping")
    # Ignore short acknowledgements and weak/unvoiced frames. Low pass and
    # downsample to 8 kHz only for the estimate. Never modify playback PCM.
    x = samples[:len(samples)//3*3].reshape(-1, 3).mean(axis=1)
    if len(x) < 7200:
        return None
    f0 = []
    step = max(200, len(x)//300)
    for i in range(0, len(x)-399, step):
        frame = x[i:i+400]
        frame = frame - frame.mean()
        corr = np.correlate(frame, frame, mode="full")[399:512]
        if corr[0] < 400 * 230**2:
            continue
        peaks = np.flatnonzero((corr[18:107] >= corr[17:106]) &
                               (corr[18:107] > corr[19:108])) + 18
        if not len(peaks):
            continue
        best = corr[peaks].max()
        if best < .56 * corr[0]:
            continue
        k = peaks[corr[peaks] >= best * .94][0]
        f0.append(8000 / k)
    if len(f0) < 22:
        return None
    med, upper = np.percentile(f0, [50, 85])
    return float(med), float(upper)


class ToneGuard:
    def __init__(self):
        self.recent = {}

    def check(self, key, summary):
        if summary is None:
            return
        median, upper = summary
        history = self.recent.setdefault(key, deque(maxlen=5))
        # Require a sustained drop close to an octave, relative to this
        # exact voice, never an absolute male/female pitch cutoff.
        if history:
            base = statistics.median(history)
            if median < .62 * base and upper < .70 * base:
                raise AbnormalAudio("pitch_drop")
        history.append(median)
