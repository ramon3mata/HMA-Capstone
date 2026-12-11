"""Final operator enhancements: synthetic data and fully mocked official Meta API."""
import base64
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import meta_documents
import rag_client
import rag_transport
from db import ensure_database, fetch_messages, insert_message, update_message_delivery, upsert_contact
from operator_state import apply_receipts, customer_notes
from scripts.sprint5_demo import document_fixtures, meta_payload
import test_s5_final_workflow as workflow_fixture


class OperatorEnhancements(unittest.TestCase):
    setUp = workflow_fixture.WorkflowTests.setUp
    request = workflow_fixture.WorkflowTests.request
    rows = workflow_fixture.WorkflowTests.rows
    reply = workflow_fixture.WorkflowTests.reply

    def receipt(self, status, recipient='15550100991', stamp=None, wid='wamid.simulated.accepted.1'):
        return {'id': wid, 'status': status, 'recipient_id': recipient,
                'timestamp': str(stamp or int(time.time())), 'errors': [{'code': 131026, 'message': 'DO NOT EXPOSE THIS PRIVATE DIAGNOSTIC'}]}

    def signed_receipts(self, *statuses):
        return self.state['ingest']({'entry': [{'changes': [{'field': 'messages', 'value': {'statuses': list(statuses)}}]}]})

    def test_receipts_preserve_workflow_approval_and_learning_and_never_resend(self):
        self.assertEqual(self.request('/send-whatsapp', self.reply())[0], 200)
        before = self.rows('SELECT COUNT(*) FROM feedback')
        for status in ('sent', 'delivered', 'read', 'sent', 'failed', 'read'):
            self.signed_receipts(self.receipt(status))
        message = next(m for m in self.request('/messages')[1]['messages'] if m['direction'] == 'outbound')
        self.assertEqual(message['status'], 'accepted')
        self.assertEqual(message['delivery_status'], 'read')
        self.assertIsNone(message['delivery_error_code'])
        self.assertEqual(self.rows('SELECT COUNT(*) FROM feedback'), before)
        self.assertEqual(len(self.state['acceptances']), 1)
        self.assertNotIn('PRIVATE DIAGNOSTIC', json.dumps(message))

    def test_early_receipt_is_correlated_after_acceptance(self):
        self.signed_receipts(self.receipt('delivered'))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM messages WHERE direction='outbound'"), [(0,)])
        self.request('/send-whatsapp', self.reply())
        message = next(m for m in self.request('/messages')[1]['messages'] if m['direction'] == 'outbound')
        self.assertEqual(message['delivery_status'], 'delivered')

    def test_wrong_customer_receipt_cannot_change_another_conversation(self):
        self.request('/send-whatsapp', self.reply())
        self.signed_receipts(self.receipt('read', recipient='15550100993'))
        message = next(m for m in self.request('/messages')[1]['messages'] if m['direction'] == 'outbound')
        self.assertNotIn('delivery_status', message)

    def test_receipt_cleanup_never_erases_known_delivery_history(self):
        self.request('/send-whatsapp', self.reply())
        self.signed_receipts(self.receipt('read'))
        self.signed_receipts(self.receipt('sent', wid='wamid.synthetic.unmatched'))
        with closing(sqlite3.connect(self.backend.DB_PATH)) as connection, connection:
            connection.execute("UPDATE meta_delivery_receipts SET received_at=datetime('now','-8 days')")
        self.signed_receipts(self.receipt('sent', wid='wamid.synthetic.new'))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM meta_delivery_receipts WHERE whatsapp_message_id='wamid.synthetic.unmatched'"), [(0,)])
        message = next(m for m in self.request('/messages')[1]['messages'] if m['direction']=='outbound')
        self.assertEqual(message['delivery_status'], 'read')

    def test_failed_then_late_sent_does_not_regress_failure(self):
        self.request('/send-whatsapp', self.reply())
        self.signed_receipts(self.receipt('failed'), self.receipt('sent'))
        message = next(m for m in self.request('/messages')[1]['messages'] if m['direction'] == 'outbound')
        self.assertEqual(message['delivery_status'], 'failed')
        self.assertEqual(message['delivery_error_code'], '131026')

    def test_invalid_status_batch_cannot_partially_apply(self):
        self.request('/send-whatsapp', self.reply())
        with self.assertRaises(Exception):
            self.signed_receipts(self.receipt('sent'), self.receipt('read', recipient='invalid'))
        self.assertEqual(self.rows('SELECT COUNT(*) FROM meta_delivery_receipts'), [(0,)])

    def test_notes_roundtrip_isolated_not_learned_and_bounded(self):
        before = self.rows('SELECT * FROM customer_profiles')
        payload = {'chat_id': '15550100991', 'notes': 'Synthetic internal note; not AI memory.'}
        self.assertEqual(self.request('/customer-notes', payload)[0], 200)
        self.assertEqual(self.request('/customer-notes?chat_id=15550100991')[1]['notes'], payload['notes'])
        self.assertEqual(self.request('/customer-notes?chat_id=15550100993')[1]['notes'], '')
        self.assertEqual(self.rows('SELECT * FROM customer_profiles'), before)
        self.assertFalse(self.state['feedback'])
        self.assertFalse(self.state['drafts'])
        for body in ({**payload, 'notes': 'x'*4001}, {'chat_id': 'unknown', 'notes': 'test'}, {'chat_id': '15550100991'}):
            self.assertEqual(self.request('/customer-notes', body)[0], 400)

    def test_new_endpoints_require_operator_authentication(self):
        with patch.dict(os.environ, {'VALENTINA_OPERATOR_TOKEN': 'synthetic-enhancement-operator-token', 'HMA_ENV':'production'}):
            self.assertEqual(self.request('/customer-notes?chat_id=15550100991')[0], 401)
            self.assertEqual(self.request('/customer-notes', {'chat_id':'15550100991','notes':'deny'})[0], 401)
            self.assertEqual(self.request('/documents/1')[0], 401)

    def test_contact_edit_without_notes_does_not_erase_operator_notes(self):
        customer_notes(self.backend.DB_PATH, '15550100991', 'Synthetic retained note')
        upsert_contact(self.backend.DB_PATH, {'chat_id':'15550100991','name':'Updated synthetic contact'})
        self.assertEqual(customer_notes(self.backend.DB_PATH,'15550100991')['notes'], 'Synthetic retained note')

    def test_generation_failure_is_not_reported_as_a_successful_ai_draft(self):
        with patch.object(self.backend, 'spark_draft_reply', side_effect=RuntimeError('isolated unavailable service')):
            status, body = self.request('/generate-response', {'chat_id':'15550100991','question':'Synthetic training inquiry'})
        self.assertEqual(status, 502)
        self.assertFalse(body['ok'])
        self.assertTrue(body['response'].startswith('No se pudo generar la respuesta'))
        self.assertFalse(self.state['feedback'])

    def document(self, name='example.pdf', content=None):
        content = document_fixtures()[0] if content is None else content
        payload = meta_payload('15550100888', 'wamid.synthetic.document', 'unused')
        record = payload['messages'][0]
        record.pop('text')
        record.update(type='document', document={'id':'987654321', 'filename':name,
            'mime_type':meta_documents.DOCUMENT_TYPES[Path(name).suffix],
            'sha256':base64.b64encode(hashlib.sha256(content).digest()).decode(),
            'caption':'Synthetic caption must never become classification input'})
        return payload, content

    def test_signed_document_ingress_is_idempotent_and_never_classifies_or_downloads(self):
        payload, _ = self.document()
        with patch.object(self.state['webhook'], 'classify_profile_text') as classify, \
                patch.object(meta_documents, '_download') as download:
            first = self.state['ingest'](payload)
            self.state['ingest'](payload)
        classify.assert_not_called()
        download.assert_not_called()
        self.assertEqual(first['classification'], {})
        self.assertEqual(self.rows("SELECT COUNT(*) FROM messages WHERE whatsapp_message_id='wamid.synthetic.document'"), [(1,)])
        self.assertEqual(self.rows('SELECT COUNT(*) FROM meta_document_media'), [(1,)])
        self.assertFalse(self.state['drafts'])
        self.assertFalse(self.state['feedback'])

    def test_explicit_document_open_downloads_once_and_revalidates_cache(self):
        payload, content = self.document()
        self.state['ingest'](payload)
        identifier = self.rows('SELECT message_id FROM meta_document_media')[0][0]
        with patch.object(meta_documents, '_download', return_value=content) as download:
            for _ in range(2):
                status, actual = self.request('/documents/' + str(identifier))
                self.assertEqual((status, actual), (200, content))
            download.assert_called_once()
        files = list((self.backend.DATA_DIR/'meta_documents').glob('*.pdf'))
        self.assertEqual(len(files), 1)
        self.assertRegex(files[0].name, r'^[0-9a-f]{32}\.pdf$')
        files[0].write_bytes(b'tampered')
        self.assertEqual(self.request('/documents/' + str(identifier))[0], 404)

    def test_expired_document_download_has_clear_sanitized_error(self):
        payload, _ = self.document()
        self.state['ingest'](payload)
        identifier = self.rows('SELECT message_id FROM meta_document_media')[0][0]
        with patch.object(meta_documents, '_download', side_effect=ValueError('document_media_expired_or_unavailable')):
            status, body = self.request('/documents/' + str(identifier))
        self.assertEqual(status, 404)
        self.assertEqual(body['error'], 'document_media_expired_or_unavailable')

    def test_deleted_message_cannot_leave_downloadable_orphan_document_metadata(self):
        payload, _ = self.document()
        self.state['ingest'](payload)
        identifier = self.rows('SELECT message_id FROM meta_document_media')[0][0]
        # Simulate an older maintenance connection without foreign-key enforcement.
        with closing(sqlite3.connect(self.backend.DB_PATH)) as connection, connection:
            connection.execute('DELETE FROM messages WHERE id=?', (identifier,))
        with patch.object(meta_documents, '_download') as download:
            self.assertEqual(self.request('/documents/' + str(identifier))[0], 404)
        download.assert_not_called()


class MetaDownloadSecurity(unittest.TestCase):
    def setUp(self):
        self.content = document_fixtures()[0]
        self.digest = hashlib.sha256(self.content).hexdigest()
        self.meta = {'id':'1234', 'mime_type':'application/pdf', 'sha256':self.digest,
                     'file_size':len(self.content), 'url':'https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=1234'}
        self.environment = patch.dict(os.environ, {'META_ACCESS_TOKEN':'synthetic-download-test-token',
            'META_PHONE_NUMBER_ID':'1234567', 'META_GRAPH_API_VERSION':'v26.0'})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def response(self, content, headers=None):
        value = io.BytesIO(content)
        value.headers = headers or {}
        return value

    def download(self, metadata=None, content=None):
        replies = [self.response(json.dumps(metadata or self.meta).encode()),
                   self.response(self.content if content is None else content)]
        with patch.object(meta_documents, 'urlopen_no_redirect', side_effect=replies) as opener:
            result = meta_documents._download('1234', 'file.pdf', 'application/pdf', self.digest)
        return result, opener

    def test_official_two_step_download_binds_phone_and_auth_headers_only(self):
        result, opener = self.download()
        self.assertEqual(result, self.content)
        urls = [call.args[0].full_url for call in opener.call_args_list]
        self.assertEqual(urls[0], 'https://graph.facebook.com/v26.0/1234?phone_number_id=1234567')
        for call in opener.call_args_list:
            self.assertEqual(call.args[0].get_header('Authorization'), 'Bearer synthetic-download-test-token')
            self.assertNotIn('synthetic-download-test-token', call.args[0].full_url)

    def test_ssrf_credential_and_redirect_destinations_rejected_before_binary_request(self):
        for url in ('http://lookaside.fbsbx.com/whatsapp_business/attachments/',
                    'https://lookaside.fbsbx.com.attacker.invalid/whatsapp_business/attachments/',
                    'https://127.0.0.1/whatsapp_business/attachments/',
                    'https://lookaside.fbsbx.com:444/whatsapp_business/attachments/',
                    'https://user:password@lookaside.fbsbx.com/whatsapp_business/attachments/',
                    'https://lookaside.fbsbx.com/elsewhere/', 'https://lookaside.fbsbx.com/whatsapp_business/attachments/#x'):
            with self.subTest(url=url), patch.object(meta_documents, 'urlopen_no_redirect',
                    return_value=self.response(json.dumps({**self.meta,'url':url}).encode())) as opener:
                with self.assertRaises(ValueError): meta_documents._download('1234', 'a.pdf', 'application/pdf', self.digest)
                self.assertEqual(opener.call_count, 1)

    def test_size_mime_identity_hash_and_active_content_checks(self):
        for patch_meta in ({'file_size':True}, {'file_size':meta_documents.MAX_DOCUMENT_BYTES+1},
                           {'mime_type':'text/html'}, {'id':'9999'}, {'sha256':'0'*64}):
            with self.subTest(patch_meta=patch_meta), self.assertRaises(ValueError): self.download({**self.meta, **patch_meta})
        with self.assertRaisesRegex(ValueError, 'hash_mismatch'): self.download(content=b'x'*len(self.content))

    def test_http_errors_and_redirects_do_not_expose_tokens(self):
        for status in (302, 400, 401, 404, 500):
            with patch.object(meta_documents, 'urlopen_no_redirect', side_effect=HTTPError('https://invalid/?token=private', status, 'secret provider diagnostic', {}, None)):
                with self.assertRaises(ValueError) as raised: meta_documents._download('1234','a.pdf','application/pdf',self.digest)
                self.assertNotIn('private', str(raised.exception))
                self.assertNotIn('secret provider', str(raised.exception))

    def test_invalid_document_names_and_legacy_word_rejected(self):
        for name, mime in (('../escape.pdf','application/pdf'), ('x.doc','application/msword'), ('x.pdf.exe','application/pdf')):
            with self.assertRaises(ValueError):
                meta_documents.document_metadata({'document':{'id':'1234','filename':name,'mime_type':mime,'sha256':self.digest}})

    def test_official_word_download_uses_the_same_hash_and_content_checks(self):
        content = document_fixtures()[1]
        digest = hashlib.sha256(content).hexdigest()
        mime = meta_documents.DOCUMENT_TYPES['.docx']
        metadata = {**self.meta, 'mime_type':mime,'file_size':len(content),'sha256':digest}
        with patch.object(meta_documents, 'urlopen_no_redirect', side_effect=[
                self.response(json.dumps(metadata).encode()), self.response(content)]):
            self.assertEqual(meta_documents._download('1234','example.docx',mime,digest), content)

    def test_backend_cache_cleanup_preserves_unrelated_and_fresh_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)/'meta_documents'
            root.mkdir()
            old, fresh, other = root/('a'*32+'.pdf'), root/('b'*32+'.docx'), root/'unrelated.pdf'
            for item in (old,fresh,other): item.write_bytes(b'synthetic')
            os.utime(old, (time.time()-90000,time.time()-90000))
            os.utime(other, (time.time()-90000,time.time()-90000))
            meta_documents.cleanup_meta_documents(Path(folder))
            self.assertFalse(old.exists())
            self.assertTrue(fresh.exists())
            self.assertTrue(other.exists())


class LegacyHealthCompatibility(unittest.TestCase):
    def test_404_health_then_reachable_rag_reports_unknown_model(self):
        with patch.object(rag_client, 'request_json', side_effect=[rag_transport.RagTransportError('rag_http_error_404'),
                                                               {'status':'ok','segments':17916,'embeddings':17916}]) as call:
            result = rag_client.model_health_check()
        self.assertEqual(result['model_status'], 'unknown')
        self.assertIs(result['available'], False)
        self.assertIs(result['rag_available'], True)
        self.assertEqual([item.args[1] for item in call.call_args_list], ['/model-health','/health'])

    def test_no_false_health_for_counts_or_connection_failures(self):
        for legacy in ({'segments':17916}, {'ok':False}, rag_transport.RagTransportError('rag_connection_failed')):
            with patch.object(rag_client, 'request_json', side_effect=[rag_transport.RagTransportError('rag_http_error_404'), legacy]):
                self.assertFalse(rag_client.model_health_check()['available'])
        for status in (401, 403, 500):
            with patch.object(rag_client, 'request_json', side_effect=rag_transport.RagTransportError(f'rag_http_error_{status}')) as call:
                self.assertFalse(rag_client.model_health_check()['available'])
                self.assertEqual(call.call_count, 1)


if __name__ == '__main__':
    unittest.main()
