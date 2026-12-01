"""Standalone heuristic classifier over explicit latest inputs."""
from domain_services import DeliveryMeta, CallStateSnapshot, SpeechActivitySnapshot
_CALL_APPS = frozenset({"zoom", "teams", "meet", "skype", "discord", "slack", "telegram", "whatsapp", "webex", "jitsi", "msteams"})


class CallStateProcessor:
    def __init__(self, *, source_device_id="host", lookback_sec=60, min_density_for_call=0.2):
        self.device_id = source_device_id
        self.ttl = min(300, max(1, float(lookback_sec)))
        self.min_density = min_density_for_call

    def classify(self, *, now, foreground_app="", speech=None, explicit=None):
        if explicit is not None and type(explicit) is CallStateSnapshot and explicit.valid_until > now:
            return explicit
        app_active = any(token in foreground_app.lower() for token in _CALL_APPS)
        multi = type(speech) is SpeechActivitySnapshot and speech.valid_until > now and speech.speaker_count >= 2 and speech.density >= self.min_density
        reasons = (("foreground_call_app",) if app_active else ()) + (("multi_speaker_density",) if multi else ())
        return CallStateSnapshot(DeliveryMeta(f"call:{self.device_id}:{now}", self.device_id, now, now),
            bool(app_active or multi), 0.7 if app_active else 0.5 if multi else 0.0, reasons, now+self.ttl)
