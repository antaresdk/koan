"""perception_processors — AU-1: high-level perception aggregators.

Each module exposes a small ``Processor`` with ``tick(window, *, now)`` that
reads recent ``signal_window`` events and writes higher-level aggregate
signals back into the same window:

* ``voice_activity.py``       → kind=``voice_activity``
* ``multi_speaker_voice.py``  → kind=``multi_speaker_voice``
* ``call_state.py``           → kind=``call_state``

Processors are pure DI: no audio backend, no transcription. They consume
events emitted upstream (e.g. by ``perception.edge_audio.MicProcessor``).
"""
from __future__ import annotations

from .voice_activity import VoiceActivityProcessor
from .multi_speaker_voice import MultiSpeakerVoiceProcessor
from .call_state import CallStateProcessor

__all__ = [
    "VoiceActivityProcessor",
    "MultiSpeakerVoiceProcessor",
    "CallStateProcessor",
]
