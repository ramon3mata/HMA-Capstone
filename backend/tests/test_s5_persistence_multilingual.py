"""Sprint 5: final profile persistence and multilingual behavior through the webhook.

Story: Validate Final Profile Persistence and Multilingual Behavior (Team B).

Every message goes through the real service entry point,
meta_whatsapp_webhook.receive_meta_webhook (POST /webhook), the same path live
Meta messages will use. No server, network or Meta credentials needed.

All payloads are synthetic. Every test points the webhook at its own temporary
Team B and memory databases and restores the module afterwards, so nothing is
written to a real database.
"""

import asyncio
import os
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest
from unittest.mock import patch
from signed_webhook_request import SignedWebhookRequest, TEST_APP_SECRET
from pathlib import Path

_TESTS_DIR = Path(__file__).resolve().parent
_BACKEND_DIR = _TESTS_DIR.parent
_APP_BACKEND_DIR = _BACKEND_DIR.parent / "apps" / "windows-client" / "backend"
for _p in (_BACKEND_DIR, _APP_BACKEND_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# Make sure an import-time path resolution can never point at a real database.
_IMPORT_TMP = Path(tempfile.mkdtemp(prefix="s5_persist_import_"))
os.environ["VALENTINA_DATA_DIR"] = str(_IMPORT_TMP)
os.environ["VALENTINA_DB_PATH"] = str(_IMPORT_TMP / "team_b_import.sqlite")
os.environ["CUSTOMER_MEMORY_DB_PATH"] = str(_IMPORT_TMP / "memory_import.sqlite")

import meta_whatsapp_webhook as webhook  # noqa: E402
from db import apply_customer_profile_update, ensure_database  # noqa: E402
from fastapi import HTTPException  # noqa: E402


CUSTOMER_A = "15550300001"
CUSTOMER_B = "15550300002"

# Phrases already known to classify correctly (Sprint 3/4 tests).
ES_TRAINING = "Estamos interesados en capacitación de liderazgo para nuestros gerentes."
PT_TRAINING = "Olá, temos interesse em treinamento de liderança para nossa equipe."
EN_TRAINING = "Hello, I would like to join the leadership program."
ES_RESEARCH = "Queremos aplicar una encuesta en nuestro hospital."
ES_OPT_OUT = "Por favor no me contacten más."

# Not covered before Sprint 5.
PT_RESEARCH = "Queremos aplicar uma pesquisa de cultura de segurança do paciente no nosso hospital."
EN_RESEARCH = "We would like to run a patient safety culture survey at our hospital."
PT_OPT_OUT = "Por favor, não entrem mais em contato comigo."
EN_OPT_OUT = "Please stop contacting me."


FakeRequest = SignedWebhookRequest


def meta_payload(wa_id, message_id, body, timestamp):
    return {
        "object": "whatsapp_business_account",
        "entry": [{
            "id": "synthetic-business-account",
            "changes": [{
                "field": "messages",
                "value": {
                    "messaging_product": "whatsapp",
                    "contacts": [{"profile": {"name": "Synthetic Customer"}, "wa_id": wa_id}],
                    "messages": [{
                        "from": wa_id,
                        "id": message_id,
                        "timestamp": str(timestamp),
                        "text": {"body": body},
                        "type": "text",
                    }],
                },
            }],
        }],
    }


class WebhookTestBase(unittest.TestCase):

    def setUp(self):
        signing = patch.dict(os.environ, {"META_APP_SECRET": TEST_APP_SECRET})
        signing.start()
        self.addCleanup(signing.stop)
        self._orig = (webhook.TEAM_B_DB_PATH, webhook.MEMORY_DB_PATH)
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.db_path = tmp / "team_b.sqlite"
        webhook.TEAM_B_DB_PATH = self.db_path
        webhook.MEMORY_DB_PATH = tmp / "memory.sqlite"
        self._n = 0

    def tearDown(self):
        webhook.TEAM_B_DB_PATH, webhook.MEMORY_DB_PATH = self._orig
        self._tmp.cleanup()

    def send(self, wa_id, body, message_id=None):
        """POST one synthetic Meta event to the webhook. Returns its response."""
        self._n += 1
        payload = meta_payload(
            wa_id,
            message_id or f"wamid.s5-{self._n:03d}",
            body,
            1793133000 + self._n * 3600,
        )
        return asyncio.run(webhook.receive_meta_webhook(FakeRequest(payload)))

    # ---- database checks ----
    def rows(self, sql, params=()):
        with closing(sqlite3.connect(self.db_path)) as c, c:
            return c.execute(sql, params).fetchall()

    def profile_count(self, chat_id=None):
        if chat_id is None:
            return self.rows("SELECT COUNT(*) FROM customer_profiles")[0][0]
        return self.rows("SELECT COUNT(*) FROM customer_profiles WHERE chat_id = ?",
                         (chat_id,))[0][0]

    def categories(self, chat_id):
        return [r[0] for r in self.rows(
            "SELECT c.category FROM customer_profile_categories c "
            "JOIN customer_profiles p ON p.id = c.profile_id WHERE p.chat_id = ?",
            (chat_id,))]

    def interest_rows(self, chat_id):
        return self.rows(
            "SELECT i.interest_key, i.status FROM customer_profile_interests i "
            "JOIN customer_profiles p ON p.id = i.profile_id WHERE p.chat_id = ?",
            (chat_id,))

    def active_interest_keys(self, chat_id):
        return sorted(k for k, s in self.interest_rows(chat_id) if s == "active")

    def do_not_contact(self, chat_id):
        r = self.rows("SELECT do_not_contact FROM customer_profiles WHERE chat_id = ?",
                      (chat_id,))
        return bool(r and r[0][0])

    def assertNoDuplicateRows(self, chat_id):
        cats = self.categories(chat_id)
        keys = [k for k, _ in self.interest_rows(chat_id)]
        self.assertEqual(len(cats), len(set(cats)), f"duplicate categories: {cats}")
        self.assertEqual(len(keys), len(set(keys)), f"duplicate interests: {keys}")


class ProfilePersistenceThroughWebhook(WebhookTestBase):

    def test_repeated_messages_update_the_same_profile(self):
        r1 = self.send(CUSTOMER_A, ES_TRAINING)
        r2 = self.send(CUSTOMER_A, "Ok, gracias.")
        r3 = self.send(CUSTOMER_A, ES_RESEARCH)
        ids = {r["profile"]["id"] for r in (r1, r2, r3)}
        self.assertEqual(len(ids), 1, "same customer got more than one profile id")
        self.assertEqual(self.profile_count(), 1)

    def test_earlier_profile_data_is_not_lost(self):
        chat = self.send(CUSTOMER_A, ES_TRAINING)["event"]["chat_id"]
        training_keys = self.active_interest_keys(chat)
        self.send(CUSTOMER_A, "Ok, gracias.")
        self.send(CUSTOMER_A, ES_RESEARCH)
        self.assertCountEqual(self.categories(chat), ["Training", "Research"])
        for key in training_keys:
            self.assertIn(key, self.active_interest_keys(chat))
        self.assertNoDuplicateRows(chat)

    def test_profile_survives_database_reopen(self):
        # A service restart re-runs ensure_database on the existing file.
        first = self.send(CUSTOMER_A, ES_TRAINING)
        chat, profile_id = first["event"]["chat_id"], first["profile"]["id"]
        ensure_database(self.db_path)
        ensure_database(self.db_path)
        self.assertIn("Training", self.categories(chat))
        after = self.send(CUSTOMER_A, ES_RESEARCH)
        self.assertEqual(after["profile"]["id"], profile_id)
        self.assertCountEqual(self.categories(chat), ["Training", "Research"])
        self.assertEqual(self.profile_count(), 1)

    def test_redelivered_meta_event_does_not_duplicate(self):
        r1 = self.send(CUSTOMER_A, ES_TRAINING, message_id="wamid.s5-retry")
        r2 = self.send(CUSTOMER_A, ES_TRAINING, message_id="wamid.s5-retry")
        self.assertEqual(r1["profile"]["id"], r2["profile"]["id"])
        self.assertEqual(self.profile_count(), 1)
        self.assertNoDuplicateRows(r1["event"]["chat_id"])

    def test_two_customers_stay_separate(self):
        a = self.send(CUSTOMER_A, ES_TRAINING)
        b = self.send(CUSTOMER_B, ES_RESEARCH)
        self.assertNotEqual(a["event"]["chat_id"], b["event"]["chat_id"])
        self.assertNotEqual(a["profile"]["id"], b["profile"]["id"])
        self.assertEqual(self.profile_count(), 2)
        self.assertEqual(self.categories(a["event"]["chat_id"]), ["Training"])
        self.assertEqual(self.categories(b["event"]["chat_id"]), ["Research"])


class LanguageSwitchSameCustomer(WebhookTestBase):

    def test_es_pt_en_messages_build_one_profile(self):
        results = [self.send(CUSTOMER_A, t) for t in (ES_TRAINING, PT_TRAINING, EN_TRAINING)]
        chat = results[0]["event"]["chat_id"]
        self.assertEqual({r["event"]["chat_id"] for r in results}, {chat})
        self.assertEqual({r["profile"]["id"] for r in results}, {results[0]["profile"]["id"]})
        self.assertEqual(self.profile_count(), 1)
        self.assertEqual(self.categories(chat), ["Training"])
        self.assertNoDuplicateRows(chat)

    def test_spanish_opt_out_holds_after_english_and_portuguese_interest(self):
        chat = self.send(CUSTOMER_A, ES_OPT_OUT)["event"]["chat_id"]
        self.send(CUSTOMER_A, EN_TRAINING)
        self.send(CUSTOMER_A, PT_TRAINING)
        self.assertTrue(self.do_not_contact(chat))


class MultilingualClassificationThroughWebhook(WebhookTestBase):
    """One message per language and category, checked in the response and the DB."""

    def check(self, text, expected_category):
        r = self.send(CUSTOMER_A, text)
        self.assertIn(expected_category, r["classification"]["categories"])
        self.assertIn(expected_category, self.categories(r["event"]["chat_id"]))

    def check_opt_out(self, text):
        r = self.send(CUSTOMER_A, text)
        self.assertTrue(r["classification"]["do_not_contact"])
        self.assertTrue(self.do_not_contact(r["event"]["chat_id"]))

    def test_training_es(self):
        self.check(ES_TRAINING, "Training")

    def test_training_pt(self):
        self.check(PT_TRAINING, "Training")

    def test_training_en(self):
        self.check(EN_TRAINING, "Training")

    def test_research_es(self):
        self.check(ES_RESEARCH, "Research")

    # Fixed in Sprint 5 (Portuguese research/survey phrases added).
    def test_research_pt(self):
        self.check(PT_RESEARCH, "Research")

    def test_research_en(self):
        self.check(EN_RESEARCH, "Research")

    def test_opt_out_es(self):
        self.check_opt_out(ES_OPT_OUT)

    # Fixed in Sprint 5 (Portuguese opt-out patterns added).
    def test_opt_out_pt(self):
        self.check_opt_out(PT_OPT_OUT)

    def test_opt_out_en(self):
        self.check_opt_out(EN_OPT_OUT)


class LifecycleAndSafetyThroughWebhook(WebhookTestBase):

    def interest_status(self, chat_id, key):
        return [s for k, s in self.interest_rows(chat_id) if k == key]

    def test_interest_lifecycle_matches_sprint4(self):
        # Activate and reactivate through the webhook. No customer message
        # deactivates an interest today, so deactivation uses the same profile
        # update the backend uses (as in the Sprint 3 lifecycle test).
        first = self.send(CUSTOMER_A, ES_TRAINING)
        chat = first["event"]["chat_id"]
        interest = first["classification"]["activate_interests"][0]
        key = interest["key"]
        self.assertEqual(self.interest_status(chat, key), ["active"])

        apply_customer_profile_update(self.db_path, chat, {"deactivate_interests": [interest]})
        self.assertEqual(self.interest_status(chat, key), ["inactive"])
        self.assertIn("Training", self.categories(chat))

        self.send(CUSTOMER_A, ES_TRAINING)
        self.assertEqual(self.interest_status(chat, key), ["active"],
                         "reactivation changed status wrongly or duplicated the row")
        self.assertEqual(self.profile_count(), 1)

    def test_invalid_customer_id_fails_safely(self):
        good = self.send(CUSTOMER_A, ES_TRAINING)
        chat = good["event"]["chat_id"]
        before = (self.profile_count(), self.categories(chat), self.interest_rows(chat))
        for bad_id in ("", "abc"):
            with self.subTest(customer_id=bad_id):
                with self.assertRaises(HTTPException) as ctx:
                    self.send(bad_id, ES_RESEARCH)
                self.assertEqual(ctx.exception.status_code, 400)
        after = (self.profile_count(), self.categories(chat), self.interest_rows(chat))
        self.assertEqual(before, after, "a rejected event changed stored profile data")


if __name__ == "__main__":
    unittest.main()
