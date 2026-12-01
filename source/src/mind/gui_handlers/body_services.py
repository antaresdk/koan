"""Кнопки шапки: запись глаз и сборка графа ресурсов (`body_services`).

GET  /api/body/services            — состояние обоих выключателей
POST /api/body/services/eyes       — {"action": "start" | "stop"}
POST /api/body/services/assembly   — {"action": "start" | "stop"}
"""

import threading

_SWITCH_LOCK = threading.Lock()


def body_switches(server, tools):
    """The server's two switches, made on first use."""
    with _SWITCH_LOCK:
        switches = getattr(server, 'body_switches', None)
        if switches is None:
            from body_services import ROOT, AssemblySwitch, EyesSwitch
            root = getattr(server, 'resource_graph_root', None) or ROOT
            switches = dict(eyes=EyesSwitch(tools), assembly=AssemblySwitch(root))
            server.body_switches = switches
        return switches


def shutdown_body_switches(server):
    """Koan closes: the assembly stops, a recording the button turned on stops."""
    switches = getattr(server, 'body_switches', None) or {}
    for name in ('assembly', 'eyes'):
        switch = switches.get(name)
        if switch is not None:
            try:
                switch.shutdown()
            except Exception:
                pass


class BodyServicesHandlersMixin:
    """Handlers for the header's eyes and resource-graph assembly buttons."""

    def _body_switches(self):
        return body_switches(self.server, getattr(self.mind, 'tools', None))

    def _body_services_state(self):
        switches = self._body_switches()
        return dict(eyes=switches['eyes'].status(), assembly=switches['assembly'].status())

    def _h_body_services(self):
        try:
            self._json(self._body_services_state())
        except Exception as error:
            self._json({'error': type(error).__name__}, status=500)

    def _body_action(self):
        body = self._body()
        action = body.get('action') if isinstance(body, dict) else None
        return action if action in ('start', 'stop') else None

    def _h_body_eyes(self):
        action = self._body_action()
        if action is None:
            self._json({'error': 'action'}, status=400)
            return
        try:
            accepted = self._body_switches()['eyes'].request(action)
            self._json(dict(self._body_services_state(), accepted=accepted),
                       status=202 if accepted else 409)
        except Exception as error:
            self._json({'error': type(error).__name__}, status=500)

    def _h_body_assembly(self):
        action = self._body_action()
        if action is None:
            self._json({'error': 'action'}, status=400)
            return
        try:
            switch = self._body_switches()['assembly']
            changed = switch.start() if action == 'start' else switch.stop()
            self._json(dict(self._body_services_state(), accepted=changed))
        except Exception as error:
            self._json({'error': type(error).__name__}, status=500)
