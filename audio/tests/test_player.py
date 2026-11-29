"""The speaker survives the ReSpeaker dropping off USB (2026-11-29 live)."""

import threading

import numpy as np
import pytest
import sounddevice as sd

from app import player
from app.player import portaudio_sink


class written_stream:
    def __init__(self, fail_after: int | None) -> None:
        self.fail_after = fail_after
        self.writes = 0

    def __enter__(self) -> "written_stream":
        return self

    def __exit__(self, *_) -> None:
        return None

    def write(self, _: np.ndarray) -> None:
        if self.fail_after is not None and self.writes == self.fail_after:
            raise sd.PortAudioError("Unanticipated host error")

        self.writes += 1


def play_with(monkeypatch: pytest.MonkeyPatch, open_stream) -> bool:
    monkeypatch.setattr(player.sd, "OutputStream", open_stream)
    samples = np.zeros(player.chunk_samples * 3, dtype=np.int16)
    return portaudio_sink("ReSpeaker", 16000, 2).play(samples, threading.Event())


def test_finishes_on_a_healthy_device(monkeypatch: pytest.MonkeyPatch) -> None:
    assert play_with(monkeypatch, lambda **_: written_stream(fail_after=None))


def test_device_lost_mid_sentence_ends_it_like_an_interruption(monkeypatch: pytest.MonkeyPatch) -> None:
    assert not play_with(monkeypatch, lambda **_: written_stream(fail_after=1))


def test_device_off_usb_at_open_skips_the_sentence(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(**_) -> written_stream:
        raise ValueError("No output device matching 'ReSpeaker'")

    assert not play_with(monkeypatch, missing)
