"""Where the device's voice comes out.

`playback_sink` is the one seam for a different speaker: today PortAudio into
the ReSpeaker (16kHz stereo, fixed by its USB firmware), later possibly a
network stream to an external device. Everything above it hands over 16-bit
mono PCM at the sink's rate and a stop flag.
"""

import threading
from typing import Protocol

import numpy as np
import sounddevice as sd

from app.capture import log

# Granularity of the stop check: a barge-in lands within this much audio.
chunk_samples = 1600


class playback_sink(Protocol):
    sample_rate: int

    def play(self, samples: np.ndarray, stop: threading.Event) -> bool:
        """Blocks until the samples are out or `stop` is set; True if it finished."""
        ...


class portaudio_sink:
    def __init__(self, device: int | str | None, sample_rate: int, channels: int) -> None:
        self.device = device
        self.sample_rate = sample_rate
        self.channels = channels

    def play(self, samples: np.ndarray, stop: threading.Event) -> bool:
        """A device error ends the sentence like an interruption; the next
        sentence opens a fresh stream.

        2026-11-29 live: the ReSpeaker dropped off USB mid-sentence, the
        microphone's watchdog re-initialised PortAudio under the open stream,
        and the PortAudioError killed the speaker thread - every later reply
        was silent and the face stayed "speaking" until the loop restarted."""
        try:
            stream = sd.OutputStream(
                samplerate=self.sample_rate,
                channels=self.channels,
                dtype="int16",
                device=self.device,
            )
        # ValueError: no device matches the name - it is off USB right now.
        except (sd.PortAudioError, ValueError) as error:
            log(f"speaker unavailable: {error}")
            return False

        try:
            with stream:
                for offset in range(0, len(samples), chunk_samples):
                    if stop.is_set():
                        return False

                    chunk = samples[offset : offset + chunk_samples]
                    stream.write(np.repeat(chunk[:, np.newaxis], self.channels, axis=1))
        except sd.PortAudioError as error:
            log(f"playback failed: {error}")
            return False

        return True
