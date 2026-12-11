"""Isolated lifecycle and safety tests. All outbound/AI boundaries are simulated."""

import http.client
import io
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from scripts.sprint5_demo import simulated_application, document_fixtures, meta_payload
from documents import DOCUMENT_TYPES, MAX_DOCUMENT_BYTES, validate_document, read_message_document


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # ZIP headers contain wall-clock timestamps. Reuse the exact uploaded
        # fixture, so byte equality tests downloads rather than clock timing.
        self.fixture_documents = document_fixtures()
        fixture_patch = patch('scripts.sprint5_demo.document_fixtures', return_value=self.fixture_documents)
        fixture_patch.start()
        self.addCleanup(fixture_patch.stop)
        self.context = simulated_application(self.temp.name)
        self.state = self.context.__enter__()
        self.addCleanup(self.context.__exit__, None, None, None)
        self.backend = self.state['backend']
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.state['handler'])
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, body=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        try:
            conn.request('GET' if body is None else 'POST', path,
                         body=None if body is None else json.dumps(body),
                         headers={'Content-Type': 'application/json'})
            response = conn.getresponse()
            content = response.read()
            return response.status, json.loads(content) if response.getheader('Content-Type', '').startswith('application/json') else content
        finally:
            conn.close()

    def rows(self, query, params=()):
        with closing(sqlite3.connect(self.backend.DB_PATH)) as conn:
            return conn.execute(query, params).fetchall()

    def reply(self, **extra):
        inbound_id = self.rows("SELECT id FROM messages WHERE whatsapp_message_id = 'wamid.simulation.inbound'")[0][0]
        return {'request_id': 'simulation-workflow-request-001', 'chat_id': self.state['event']['chat_id'],
                'message': 'Operator reviewed: Please share your preferred training date.',
                'responded_message_ids': [inbound_id], 'learning': {'ai_draft': 'Controlled draft'}, **extra}

    def test_complete_customer_workflow_and_replay_after_window_expires(self):
        event = self.state['event']
        chat = event['chat_id']
        self.assertEqual(chat, event['customer_id'])
        self.assertIn('leadership training', self.state['memory'].get_memory_for_event(event))
        status, profile = self.request('/customer-profile?chat_id=' + chat)
        self.assertEqual(status, 200)
        self.assertEqual(profile['profile']['categories'], ['Training'])
        self.assertTrue(profile['profile']['interests'])
        self.assertEqual(profile['profile']['programs'][0]['name'], 'SIMULATION Leadership Program')
        self.assertEqual(profile['profile']['consent_status'], 'not_confirmed')
        self.assertIn('TOO_RECENT', [r['code'] for r in profile['profile']['outreach']['exclusion_reasons']])
        status, draft = self.request('/generate-response', {'chat_id': chat, 'question': event['message']})
        self.assertEqual(status, 200)
        self.assertIn('[SIMULATION]', draft['response'])
        self.assertEqual(self.state['acceptances'], [], 'Generating a draft must not send')
        self.assertEqual(self.rows("SELECT COUNT(*) FROM messages WHERE direction = 'outbound'"), [(0,)])
        status, accepted = self.request('/send-whatsapp', self.reply())
        self.assertEqual(status, 200)
        self.assertEqual(accepted['delivery_status'], 'accepted')
        self.assertEqual(accepted['resolved'], 1)
        self.assertEqual(accepted['linked'], 1)
        self.assertTrue(accepted['learning']['spark_feedback']['simulation'])
        self.assertEqual(len(self.state['feedback']), 1)
        self.assertEqual(self.state['feedback'][0]['answer'], self.reply()['message'])
        self.assertEqual(self.state['feedback'][0]['question'], event['message'])
        self.assertEqual(self.rows('SELECT COUNT(*) FROM feedback'), [(1,)])
        self.assertEqual(self.rows('SELECT COUNT(*) FROM response_links'), [(1,)])
        old = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        with closing(sqlite3.connect(self.backend.DB_PATH)) as conn, conn:
            conn.execute("UPDATE messages SET timestamp=? WHERE direction='inbound'", (old,))
        status, replay = self.request('/send-whatsapp', self.reply())
        self.assertEqual(status, 200)
        self.assertTrue(replay['duplicate_request'])
        self.assertEqual(len(self.state['acceptances']), 1)
        self.assertEqual(len(self.state['feedback']), 1)
        self.assertEqual(self.rows('SELECT COUNT(*) FROM feedback'), [(1,)])

    def test_profile_read_does_not_modify_data_and_missing_profile_is_explicit(self):
        before = self.rows('SELECT * FROM customer_profiles')
        self.request('/customer-profile?chat_id=15550100991')
        self.assertEqual(self.rows('SELECT * FROM customer_profiles'), before)
        self.assertIsNone(self.request('/customer-profile?chat_id=99999999999')[1]['profile'])
        self.assertEqual(self.request('/customer-profile')[0], 400)

    def test_opt_out_visible_and_cannot_send_or_learn(self):
        profile = self.request('/customer-profile?chat_id=15550100993')[1]['profile']
        self.assertTrue(profile['do_not_contact'])
        self.assertEqual(profile['consent_status'], 'opted_out')
        self.assertIn('DO_NOT_CONTACT', [r['code'] for r in profile['outreach']['exclusion_reasons']])
        status, result = self.request('/send-whatsapp', self.reply(chat_id='15550100993'))
        self.assertEqual(status, 400)
        self.assertEqual(result['error'], 'meta_customer_opted_out')
        self.assertFalse(self.state['acceptances'])
        self.assertFalse(self.state['feedback'])

    def test_outreach_approval_does_not_send_and_requires_template(self):
        status, result = self.request('/outreach/approve', {'chat_id': '15550100992'})
        self.assertEqual(status, 200)
        self.assertTrue(result['result']['operator_approved'])
        self.assertFalse(self.state['acceptances'])
        status, result = self.request('/send-whatsapp', self.reply(chat_id='15550100992'))
        # Mauro's integrated outreach guard rejects before Meta reservation.
        self.assertEqual(status, 403)
        self.assertEqual(result['error'], 'meta_template_required')
        self.assertFalse(self.state['acceptances'])
        self.assertFalse(self.state['feedback'])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM messages WHERE direction = 'outbound'"), [(0,)])
        self.assertEqual(self.rows("SELECT name FROM sqlite_master WHERE name = 'meta_send_requests'"), [])

    def test_transport_unknown_remains_blocked_without_learning(self):
        with patch.object(self.backend, 'send_meta_text', side_effect=RuntimeError('uncertain test boundary')):
            status, result = self.request('/send-whatsapp', self.reply())
        self.assertEqual(status, 502)
        self.assertFalse(result['ok'])
        self.assertFalse(self.state['feedback'])
        status, result = self.request('/send-whatsapp', self.reply())
        self.assertEqual(status, 409)
        self.assertEqual(result['request_status'], 'unknown')
        self.assertFalse(self.state['acceptances'])

    def test_feedback_failure_does_not_invalidate_acceptance_or_repeat(self):
        with patch.object(self.backend, 'send_feedback_to_spark', side_effect=RuntimeError('offline')):
            status, result = self.request('/send-whatsapp', self.reply())
        self.assertEqual(status, 200)
        self.assertEqual(result['delivery_status'], 'accepted')
        self.assertFalse(result['learning']['ok'])
        self.request('/send-whatsapp', self.reply())
        self.assertEqual(len(self.state['acceptances']), 1)
        self.assertEqual(self.rows('SELECT COUNT(*) FROM feedback'), [(1,)])
        self.assertFalse(self.state['feedback'])

    def test_feedback_identity_question_answer_and_approval_come_from_accepted_reply(self):
        status, result = self.request('/send-whatsapp', self.reply(learning={
            'chat_id': 'different-customer', 'message_id': -1, 'approved': False,
            'question': 'forged question', 'answer': 'forged answer', 'ai_draft': 'controlled draft',
        }))
        self.assertEqual(status, 200)
        feedback = self.state['feedback'][0]
        self.assertEqual(feedback['chat_id'], self.state['event']['chat_id'])
        self.assertEqual(feedback['question'], self.state['event']['message'])
        self.assertEqual(feedback['answer'], self.reply()['message'])
        self.assertEqual(feedback['message_id'], result['queued']['id'])
        self.assertTrue(feedback['approved'])

    def test_meta_feedback_has_bounded_timeout_and_still_runs_once(self):
        # Exercise the actual quality gate/request builder, with HTTP mocked.
        with patch.object(self.backend, 'send_feedback_to_spark', self.state['real_feedback']), \
                patch.dict(os.environ, {'RAG_API_URL': 'https://rag.example.invalid'}), \
                patch('requests.post') as network:
            network.return_value.json.return_value = {"ok": True}
            status, result = self.request('/send-whatsapp', self.reply())
            self.assertEqual(status, 200)
            self.assertEqual(result['delivery_status'], 'accepted')
            self.assertTrue(result['learning']['spark_feedback']['ok'])
            self.assertEqual(network.call_args.kwargs['timeout'], 5)
            self.request('/send-whatsapp', self.reply())
            self.assertEqual(network.call_count, 1)

    def test_concurrent_replay_does_not_duplicate_acceptance_links_or_feedback(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.request('/send-whatsapp', self.reply()), range(4)))
        self.assertTrue(any(status == 200 for status, _ in results))
        self.assertTrue(all(status in (200, 409) for status, _ in results))
        self.assertEqual(len(self.state['acceptances']), 1)
        self.assertEqual(len(self.state['feedback']), 1)
        self.assertEqual(self.rows('SELECT COUNT(*) FROM feedback'), [(1,)])
        self.assertEqual(self.rows('SELECT COUNT(*) FROM response_links'), [(1,)])
        self.assertEqual(self.rows('PRAGMA integrity_check'), [('ok',)])
        self.assertEqual(self.rows('PRAGMA foreign_key_check'), [])

    def test_legacy_available_document_without_mime_is_content_validated(self):
        identifier = self.rows('SELECT id FROM messages WHERE has_media=1 LIMIT 1')[0][0]
        with closing(sqlite3.connect(self.backend.DB_PATH)) as conn, conn:
            conn.execute('UPDATE messages SET mime_type=NULL WHERE id=?', (identifier,))
        self.assertEqual(self.request('/documents/' + str(identifier))[0], 200)

    def test_available_pdf_and_word_download_do_not_change_profile_memory_or_messages(self):
        before = self.rows('SELECT * FROM customer_profiles')
        memory_before = self.state['memory'].get_memory_for_event(self.state['event'])
        count_before = self.rows('SELECT COUNT(*) FROM messages')
        for (identifier, name), expected in zip(self.rows('SELECT id, file_name FROM messages WHERE has_media=1 ORDER BY id'), self.fixture_documents):
            status, content = self.request('/documents/' + str(identifier))
            self.assertEqual(status, 200, name)
            self.assertEqual(content, expected)
        self.assertEqual(self.rows('SELECT * FROM customer_profiles'), before)
        self.assertEqual(self.rows('SELECT COUNT(*) FROM messages'), count_before)
        self.assertEqual(self.state['memory'].get_memory_for_event(self.state['event']), memory_before)
        self.assertFalse(self.state['acceptances'])

    def test_document_route_rejects_missing_traversal_and_unknown_files(self):
        for identifier in ('0', '999999', '../secret', '%2e%2e', '1.exe', '-1'):
            self.assertEqual(self.request('/documents/' + identifier)[0], 404)

    def test_document_metadata_cannot_escape_application_storage(self):
        identifier = self.rows('SELECT id FROM messages WHERE has_media=1 LIMIT 1')[0][0]
        with closing(sqlite3.connect(self.backend.DB_PATH)) as conn, conn:
            conn.execute('UPDATE messages SET file_name=? WHERE id=?', ('../secret.pdf', identifier))
        self.assertEqual(self.request('/documents/' + str(identifier))[0], 404)


class DatabaseContextTests(unittest.TestCase):
    def test_transactions_commit_rollback_and_close_without_integrity_errors(self):
        from db import _connect, ensure_database
        with tempfile.TemporaryDirectory() as temporary:
            db_path = Path(temporary) / 'isolated.sqlite'
            ensure_database(db_path)
            with _connect(db_path) as conn:
                conn.execute('CREATE TABLE review_transaction (value TEXT)')
                conn.execute("INSERT INTO review_transaction VALUES ('committed')")
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute('SELECT 1')
            with self.assertRaisesRegex(RuntimeError, 'rollback'):
                with _connect(db_path) as rolled_back:
                    rolled_back.execute("INSERT INTO review_transaction VALUES ('rolled back')")
                    raise RuntimeError('rollback')
            with _connect(db_path) as reopened:
                self.assertEqual(reopened.execute('SELECT value FROM review_transaction').fetchall()[0][0], 'committed')
                self.assertEqual(reopened.execute('SELECT COUNT(*) FROM review_transaction').fetchone()[0], 1)
                self.assertEqual(reopened.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                self.assertEqual(reopened.execute('PRAGMA foreign_key_check').fetchall(), [])


class DocumentValidationTests(unittest.TestCase):
    def test_pdf_and_word_signatures_and_mime(self):
        for name, content in zip(('sample.pdf', 'sample.docx'), document_fixtures()):
            mime = DOCUMENT_TYPES[Path(name).suffix]
            self.assertEqual(validate_document(name, mime, content), mime)

    def test_reject_legacy_doc_executable_mime_mismatch_and_missing_signature(self):
        pdf, docx = document_fixtures()
        for name, mime, content in (
            ('a.doc', 'application/msword', b'\xd0\xcf\x11\xe0'),
            ('a.exe', 'application/pdf', pdf), ('a.pdf', 'text/html', pdf),
            ('a.pdf', 'application/pdf', b'MZexe'),
            ('a.docx', DOCUMENT_TYPES['.docx'], pdf),
            ('../a.pdf', 'application/pdf', pdf), ('a.pdf:evil.exe', 'application/pdf', pdf),
            ('a.pdf', 'application/pdf', b''),
            ('a.pdf', 'application/pdf', b'x' * (MAX_DOCUMENT_BYTES + 1)),
        ):
            with self.subTest(name=name, mime=mime), self.assertRaises(ValueError):
                validate_document(name, mime, content)

    def test_pdf_active_content_rejected(self):
        for feature in (b'/JavaScript', b'/JS', b'/Launch', b'/EmbeddedFile', b'/OpenAction', b'/AA'):
            with self.subTest(feature=feature), self.assertRaises(ValueError):
                validate_document('a.pdf', 'application/pdf', b'%PDF-1.4\n' + feature + b'\n%%EOF')

    def test_pdf_encoded_actions_and_uninspectable_objects_rejected(self):
        for feature in (
            b'/Open#41ction << /S /Java#53cript /J#53 (inert) >>',
            b'/Type /Obj#53tm', b'/Encr#79pt', b'/XFA', b'/RichMedia',
        ):
            with self.subTest(feature=feature), self.assertRaises(ValueError):
                validate_document('a.pdf', 'application/pdf', b'%PDF-1.5\n' + feature + b'\n%%EOF')

    def test_docx_executable_fields_split_instructions_and_encoded_dtd_rejected(self):
        namespace = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
        for fragment, encoding in (
            ('<w:fldSimple w:instr="DDEAUTO DEMO_APP ignored"/>', 'utf-8'),
            ('<w:instrText>DD</w:instrText><w:instrText>EAUTO DEMO_APP ignored</w:instrText>', 'utf-8'),
            ('<w:fldSimple w:instr="INCLUDETEXT https://example.invalid/data"/>', 'utf-8'),
            ('<w:fldSimple w:instr="LINK DEMO_APP ignored"/>', 'utf-16'),
            ('<w:fldSimple w:instr="DDE DEMO_APP ignored"/>', 'utf-8'),
            ('<!DOCTYPE a [<!ENTITY x "harmless">]><a>&x;</a>', 'utf-16'),
        ):
            xml = (fragment if fragment.startswith('<!DOCTYPE') else
                   f'<w:document xmlns:w="{namespace}"><w:body>{fragment}</w:body></w:document>')
            out = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(document_fixtures()[1])) as source, zipfile.ZipFile(out, 'w') as dest:
                for item in source.infolist():
                    dest.writestr(item, xml.encode(encoding) if item.filename == 'word/document.xml' else source.read(item))
            with self.subTest(fragment=fragment, encoding=encoding), self.assertRaises(ValueError):
                validate_document('a.docx', DOCUMENT_TYPES['.docx'], out.getvalue())

    @unittest.skipUnless(sys.platform == 'win32', 'Windows directory junction regression')
    def test_application_attachment_root_cannot_be_a_windows_junction(self):
        import _winapi
        from db import ensure_database, insert_message
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            storage = root / 'application'
            outside = root / 'unrelated'
            storage.mkdir()
            outside.mkdir()
            name = 'unrelated.pdf'
            (outside / name).write_bytes(document_fixtures()[0])
            db_path = storage / 'isolated.sqlite'
            ensure_database(db_path)
            message = insert_message(db_path, {'chat_id': 'synthetic', 'has_media': True,
                'file_name': name, 'mime_type': 'application/pdf'})
            junction = storage / 'attachments'
            _winapi.CreateJunction(str(outside), str(junction))
            try:
                with self.assertRaises(ValueError):
                    read_message_document(db_path, storage, message['id'])
                self.assertTrue((outside / name).exists())
            finally:
                # Remove only this junction entry, never recursively its target.
                if junction.is_junction():
                    junction.rmdir()

    def test_docx_macros_external_relationships_traversal_and_entities_rejected(self):
        for name, content in (
            ('word/vbaProject.bin', b'fake macro'), ('../escape', b'escape'),
            ('word/_rels/document.xml.rels', b'<Relationships><Relationship TargetMode="External" Target="https://example.invalid"/></Relationships>'),
            ('word/evil.xml', b'<!DOCTYPE a [<!ENTITY b "bad">]><a>&b;</a>'),
        ):
            output = io.BytesIO(document_fixtures()[1])
            with zipfile.ZipFile(output, 'a') as archive:
                archive.writestr(name, content)
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate_document('a.docx', DOCUMENT_TYPES['.docx'], output.getvalue())


class WebhookVerificationTests(unittest.TestCase):
    def test_verification_health_and_rejections(self):
        from fastapi.testclient import TestClient
        from meta_whatsapp_webhook import app
        with patch.dict('os.environ', {'META_WEBHOOK_VERIFY_TOKEN': 'synthetic-verification-token'}), TestClient(app) as client:
            query = {'hub.mode': 'subscribe', 'hub.verify_token': 'synthetic-verification-token', 'hub.challenge': '123456'}
            response = client.get('/webhook', params=query)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.text, '123456')
            self.assertEqual(client.get('/health').status_code, 200)
            for changes in ({'hub.verify_token': ''}, {'hub.verify_token': 'wrong'}, {'hub.mode': 'wrong'}, {'hub.challenge': ''}):
                with self.subTest(changes=changes):
                    self.assertEqual(client.get('/webhook', params={**query, **changes}).status_code, 403)
            with patch.dict('os.environ', {'META_WEBHOOK_VERIFY_TOKEN': ''}):
                self.assertEqual(client.get('/webhook', params=query).status_code, 403)


if __name__ == '__main__':
    unittest.main()
