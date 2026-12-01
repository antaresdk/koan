"""Standalone classifiers over bounded explicit inputs."""
from .voice_activity import VoiceActivityProcessor
from .multi_speaker_voice import MultiSpeakerVoiceProcessor
from .call_state import CallStateProcessor
__all__ = ["VoiceActivityProcessor", "MultiSpeakerVoiceProcessor", "CallStateProcessor"]
