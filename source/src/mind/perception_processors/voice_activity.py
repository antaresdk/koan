"""Bounded standalone speech summary without an event timeline."""
from domain_services import DeliveryMeta, SpeechActivitySnapshot


class VoiceActivityProcessor:
    def __init__(self, *, source_device_id="host", lookback_sec=30):
        self.device_id = source_device_id
        self.lookback = min(300, max(1, float(lookback_sec)))

    def summarize(self, *, now, speech_active, voiced_seconds, speaker_count=0, dominant_speaker=""):
        return SpeechActivitySnapshot(DeliveryMeta(f"speech:{self.device_id}:{now}", self.device_id, now, now),
            speech_active, min(1.0, max(0.0, voiced_seconds/self.lookback)), speaker_count,
            dominant_speaker, now+self.lookback)
