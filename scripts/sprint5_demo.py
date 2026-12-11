"""Explicit, loopback-only simulation. Never start this as the production backend.

Uses the real webhook, normalization, profile, memory, send-policy, request
tracking and persistence code with controlled AI/Meta/learning boundaries.
All application data lives in a disposable TemporaryDirectory.
"""

import argparse
import asyncio
import importlib.util
import io
import json
import hashlib
import hmac
import os
import sys
import tempfile
import zipfile
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for directory in (ROOT / "backend", ROOT / "apps/windows-client/backend"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))


def document_fixtures():
    """Harmless PDF and Word packages, created locally without external tools."""
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>',
               b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
               b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R >>',
               b'<< /Length 0 >>\nstream\n\nendstream']
    pdf = b'%PDF-1.4\n'
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += f'{index} 0 obj\n'.encode() + obj + b'\nendobj\n'
    start = len(pdf)
    pdf += b'xref\n0 5\n0000000000 65535 f \n'
    pdf += b''.join(f'{offset:010} 00000 n \n'.encode() for offset in offsets[1:])
    pdf += f'trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n'.encode()
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('[Content_Types].xml',
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        archive.writestr('_rels/.rels',
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        archive.writestr('word/document.xml',
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>SIMULATION ONLY - harmless document fixture.</w:t></w:r></w:p><w:sectPr/></w:body></w:document>')
    return pdf, output.getvalue()


def meta_payload(customer_id, message_id, text, when=None):
    return {'contacts': [{'wa_id': customer_id, 'profile': {'name': 'SIMULATION Customer'}}],
            'messages': [{'from': customer_id, 'id': message_id,
                          'timestamp': str(int((when or datetime.now(timezone.utc)).timestamp())),
                          'type': 'text', 'text': {'body': text}}]}


@contextmanager
def simulated_application(data_dir):
    data_dir = Path(data_dir).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, {
            'VALENTINA_DATA_DIR': str(data_dir),
            'VALENTINA_DB_PATH': str(data_dir / 'simulation.sqlite'),
            'CUSTOMER_MEMORY_DB_PATH': str(data_dir / 'memory.sqlite'),
            'WHATSAPP_PROVIDER': 'meta', 'AI_PROVIDER': 'spark', 'RAG_API_URL': '',
            'ALLOW_LOCAL_OLLAMA_FALLBACK': 'false', 'ALLOW_PATTERN_FALLBACK': 'false',
            'META_APP_SECRET': 'synthetic-demo-app-secret',
        }))
        import db
        import rag_service
        import memory_event_adapter
        import meta_whatsapp_webhook as webhook
        import ollama_service

        # Avoid even the optional startup probe to a developer's local model.
        stack.enter_context(patch.object(ollama_service, 'get_ollama_service', return_value=
            SimpleNamespace(available=False, health_check=lambda: {'available': False})))

        spec = importlib.util.spec_from_file_location('hma_simulation_backend', ROOT / 'apps/windows-client/backend/main.py')
        backend = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(backend)
        for module, name, value in (
            (db, 'TRAIN_FEEDBACK_PATH', data_dir / 'train/feedback.jsonl'),
            (webhook, 'TEAM_B_DB_PATH', backend.DB_PATH),
            (webhook, 'MEMORY_DB_PATH', data_dir / 'memory.sqlite'),
            (rag_service, 'FEEDBACK_DB_PATH', str(data_dir / 'memory.sqlite')),
        ):
            stack.enter_context(patch.object(module, name, value))

        state = {'acceptances': [], 'drafts': [], 'feedback': [], 'backend': backend,
                 'memory': memory_event_adapter, 'webhook': webhook,
                 'real_feedback': backend.send_feedback_to_spark}

        def accept(chat_id, message):
            state['acceptances'].append((chat_id, message))
            return {'id': f'wamid.simulated.accepted.{len(state["acceptances"])}', 'status': 'accepted'}

        def draft(**kwargs):
            state['drafts'].append(kwargs)
            fact = rag_service.get_customer_fact(kwargs['chat_id'])
            return {'draft_reply': '[SIMULATION] Please share your preferred date for leadership training.',
                    'needs_human_review': True, 'reply_source': 'controlled_test_fixture', 'customer_fact_used': bool(fact)}

        def feedback(payload, *, timeout=30):
            state['feedback'].append(payload)
            return {'ok': True, 'simulation': True}

        backend.send_meta_text = accept
        backend.spark_draft_reply = draft
        backend.meta_configured = lambda: True
        backend.send_feedback_to_spark = feedback
        backend.log_event = lambda *args, **kwargs: None

        class DemoHandler(backend.Handler):
            def do_GET(self):
                if self.path == '/health':
                    self._send_json({'ok': True, 'service': 'SIMULATION ONLY', 'simulation': True,
                                     'whatsapp_provider': 'meta', 'meta_configured': True,
                                     'spark_model_available': True, 'rag_api_url_configured': True,
                                     'ai_provider': 'spark'})
                elif self.path.split('?')[0] in ('/messages', '/contacts', '/metrics', '/outreach', '/customer-profile', '/customer-notes') or self.path.startswith('/documents/'):
                    super().do_GET()
                else:
                    self._send_json({'ok': False, 'error': 'simulation_route_unavailable'}, 404)

            def do_POST(self):
                if self.path in ('/generate-response', '/send-whatsapp', '/outreach/approve', '/outreach/reject', '/outreach/restore', '/customer-notes'):
                    super().do_POST()
                else:
                    self._send_json({'ok': False, 'error': 'simulation_route_unavailable'}, 403)

        db.ensure_database(backend.DB_PATH)
        class Request:
            def __init__(self, payload):
                from starlette.datastructures import Headers
                self.raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
                self.headers = Headers({'x-hub-signature-256': 'sha256=' + hmac.new(
                    b'synthetic-demo-app-secret', self.raw, hashlib.sha256).hexdigest()})
            async def stream(self):
                yield self.raw

        state['ingest'] = lambda payload: asyncio.run(webhook.receive_meta_webhook(Request(payload)))
        event = state['ingest'](meta_payload('15550100991', 'wamid.simulation.inbound',
                                           'Estamos interesados en capacitación de liderazgo para nuestros gerentes.'))['event']
        memory_event_adapter.save_memory_for_event(event, 'Customer is interested in leadership training for managers.')
        db.apply_customer_profile_update(backend.DB_PATH, event['chat_id'], {
            'activate_programs': [{'key': 'demo_leadership', 'name': 'SIMULATION Leadership Program'}]})
        state['event'] = event
        state['ingest'](meta_payload('15550100992', 'wamid.simulation.inactive',
                        'Estamos interesados en capacitación de liderazgo.', datetime.now(timezone.utc) - timedelta(days=100)))
        state['ingest'](meta_payload('15550100993', 'wamid.simulation.optout', 'Por favor no me contacten más.'))
        attachment_dir = data_dir / 'attachments'
        attachment_dir.mkdir(exist_ok=True)
        for name, mime, content in zip(('SIMULATION-example.pdf', 'SIMULATION-example.docx'),
            ('application/pdf', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'), document_fixtures()):
            (attachment_dir / name).write_bytes(content)
            db.insert_message(backend.DB_PATH, {'chat_id': event['chat_id'], 'chat_name': 'SIMULATION Customer',
                'message': '[SIMULATION] Available local attachment', 'has_media': True, 'file_name': name,
                'mime_type': mime, 'whatsapp_message_id': 'wamid.simulation.' + name}, direction='inbound')
        state['handler'] = DemoHandler
        yield state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--showcase', action='store_true', help='Simulate new inbound messages and delivery progress for the presentation only')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='hma-s5-SIMULATION-') as temp:
        with simulated_application(temp) as state:
            server = ThreadingHTTPServer(('127.0.0.1', args.port), state['handler'])
            print(f'SIMULATION ONLY: http://127.0.0.1:{server.server_port}; no WhatsApp or model service is contacted.', flush=True)
            print('Disposable data is removed on exit. Press Ctrl+C to stop.', flush=True)
            import threading
            import time
            from operator_state import apply_receipts
            stopped = threading.Event()
            def showcase():
                started = time.monotonic()
                first_seen = {}
                arrivals = 0
                while not stopped.wait(2):
                    for index, (chat, _text) in enumerate(list(state['acceptances'])):
                        first_seen.setdefault(index, time.monotonic())
                        elapsed = time.monotonic() - first_seen[index]
                        phases = ('sent', 'failed') if index % 2 else ('sent', 'delivered', 'read')
                        status = phases[min(int(elapsed // 4), len(phases) - 1)]
                        apply_receipts(state['backend'].DB_PATH, [{'id': f'wamid.simulated.accepted.{index + 1}',
                            'recipient_id': chat.split('@')[0].removeprefix('+'), 'status': status,
                            'timestamp': str(int(time.time())), 'errors': [{'code': 131026}]}])
                    if arrivals < 2 and time.monotonic() - started > (arrivals + 1) * 20:
                        arrivals += 1
                        state['ingest'](meta_payload('15550100881', f'wamid.simulation.showcase.{arrivals}',
                            f'[SIMULATION] New incoming training inquiry {arrivals}.'))
            worker = threading.Thread(target=showcase, daemon=True) if args.showcase else None
            if worker:
                worker.start()
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                stopped.set()
                if worker:
                    worker.join(timeout=5)
                server.server_close()


if __name__ == '__main__':
    main()
