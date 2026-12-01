"""Standalone speaker classifier over bounded per-speaker totals, never raw history."""


class MultiSpeakerVoiceProcessor:
    def __init__(self, *, source_device_id="host", lookback_sec=60):
        self.device_id = source_device_id
        self.lookback = lookback_sec

    def summarize(self, speaker_totals):
        if len(speaker_totals) > 64:
            raise ValueError("speaker capacity")
        active = {speaker: duration for speaker, duration in speaker_totals.items() if duration > 0}
        return {"speaker_count": len(active), "dominant_speaker": max(active, key=active.get) if active else ""}
