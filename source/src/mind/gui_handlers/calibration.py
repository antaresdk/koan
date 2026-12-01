"""Loopback-only browser surface for reviewing the local answer key."""
import json
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

from mind.calibration import Calibration, CalibrationError, KINDS, MEASURES
from mind.calibration_sources import observations


class CalibrationHandlersMixin:
    def _calibration_response(self, status, content_type, body, *, page=False):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'DENY')
        if page:
            self.send_header('Content-Security-Policy',
                "default-src 'none'; script-src 'self'; style-src 'self'; "
                "img-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _calibration_json(self, result, status=200):
        self._calibration_response(status, 'application/json; charset=utf-8',
                                   json.dumps(result, ensure_ascii=False).encode('utf-8'))

    def _calibration_access(self):
        address = self.server.server_address
        if not self._is_loopback_peer() or address[0] not in {'127.0.0.1', '::1'}:
            return False
        if any(name in self.headers for name in ('X-Origin-Device', 'X-Origin-Device-Name',
                                                  'Forwarded', 'X-Forwarded-For', 'X-Forwarded-Host')):
            return False
        host = self.headers.get('Host')
        if (len(self.headers.get_all('Host', [])) != 1
                or host not in {f'localhost:{address[1]}', f'127.0.0.1:{address[1]}', f'[::1]:{address[1]}'}):
            return False
        site = self.headers.get('Sec-Fetch-Site', '')
        if site not in {'', 'same-origin', 'none'}:
            return False
        if self.command == 'POST':
            return (self.headers.get_all('Origin') == [f'http://{host}']
                    and self.headers.get_all('Content-Type') == ['application/json']
                    and self.headers.get_all('X-Koan-Calibration') == ['owner-page'])
        return True

    def _calibration_service(self):
        from body_bridge import koan_root
        from mind.resource_graph_candidates import _current_device
        from recording_format.install_root import config_dir

        private_root, source = self._privacy_data_root_details()
        if source is None:
            raise CalibrationError('calibration_key_unavailable')
        root = self._resource_graph_root() or koan_root()
        if root is None:
            raise CalibrationError('calibration_key_unavailable')
        device = _current_device()
        return Calibration(private_root, lambda kind: observations(kind, root, device),
                           config_dir=config_dir(root))

    def _h_calibration(self):
        if not self._calibration_access():
            return self._calibration_json({'error': 'calibration_local_owner_only'}, 403)
        path = urlsplit(self.path)
        try:
            if path.path == '/calibration' and self.command == 'GET':
                gui = (Path(sys.executable).parent if getattr(sys, 'frozen', False)
                       else Path(__file__).resolve().parents[1]) / 'gui'
                return self._calibration_response(
                    200, 'text/html; charset=utf-8', (gui / 'calibration.html').read_bytes(), page=True)
            service = self._calibration_service()
            if path.path.endswith('/label') and self.command == 'POST':
                length = int(self.headers.get('Content-Length', '0'))
                if not 1 <= length <= 2048:
                    raise ValueError('body')
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict) or set(data) != {
                    'kind', 'policy_key', 'subject', 'value', 'revision_seen',
                }:
                    raise ValueError('body')
                return self._calibration_json({'receipt': service.label(**data)})
            if self.command != 'GET':
                return self._calibration_json({'error': 'calibration_route_unknown'}, 404)
            args = parse_qs(path.query, max_num_fields=4)
            kind = args.get('kind', [''])[0]
            key = args.get('policy_key', [''])[0]
            if path.path.endswith('/queue'):
                items = service.queue(kind, limit=12)
                return self._calibration_json(dict(items=items, kinds=KINDS, measures=MEASURES))
            if path.path.endswith('/report'):
                return self._calibration_json(service.report(kind, key))
            if path.path.endswith('/propose'):
                if MEASURES.get(key) != kind:
                    raise CalibrationError('calibration_policy_unknown')
                return self._calibration_json(service.propose(*key.split('.')))
            if path.path.endswith('/frame'):
                subject = args.get('subject', [''])[0]
                view = args.get('view', ['observation'])[0]
                if view == 'uia':
                    return self._calibration_json({'rows': service.context(kind, key, subject)})
                body, content_type = service.picture(kind, key, subject, view=view)
                return self._calibration_response(200, content_type, body)
            return self._calibration_json({'error': 'calibration_route_unknown'}, 404)
        except CalibrationError as exc:
            status = 410 if str(exc) == 'calibration_subject_gone' else 409
            return self._calibration_json({'error': str(exc)}, status)
        except (TypeError, ValueError):
            return self._calibration_json({'error': 'calibration_request_invalid'}, 400)
        except OSError:
            return self._calibration_json({'error': 'calibration_key_unavailable'}, 503)
