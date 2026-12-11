import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "apps/windows-client/backend"))

from meta_provider import MetaSendError
from meta_send_policy import validate_meta_reply


class TestMetaSendPolicy(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "test.sqlite"
        self.now = datetime.now(timezone.utc)
        self.chat_id = "15550100123"

        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.executescript("""
                CREATE TABLE customer_profiles (
                    id INTEGER PRIMARY KEY,
                    chat_id TEXT UNIQUE,
                    do_not_contact INTEGER DEFAULT 0
                );

                CREATE TABLE customer_outreach_state (
                    profile_id INTEGER,
                    outreach_status TEXT
                );

                CREATE TABLE messages (
                    chat_id TEXT,
                    direction TEXT,
                    timestamp TEXT,
                    whatsapp_message_id TEXT
                );
            """)

    def profile(self, chat_id=None, opted_out=0):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute(
                """INSERT INTO customer_profiles
                   (chat_id, do_not_contact) VALUES (?, ?)""",
                (chat_id or self.chat_id, opted_out),
            )

    def message(self, hours=1, direction="inbound",
                message_id="wamid.synthetic"):
        timestamp = self.now - timedelta(hours=hours)

        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute(
                "INSERT INTO messages VALUES (?, ?, ?, ?)",
                (self.chat_id, direction,
                 timestamp.isoformat(), message_id),
            )

    def validate(self):
        return validate_meta_reply(
            self.db, self.chat_id, self.now
        )

    def test_recent_inbound(self):
        self.profile()
        self.message()
        self.assertTrue(self.validate())

    def test_opted_out(self):
        self.profile(opted_out=1)
        self.message()
        with self.assertRaisesRegex(
            MetaSendError, "meta_customer_opted_out"
        ):
            self.validate()

    def test_unknown_customer(self):
        with self.assertRaisesRegex(
            MetaSendError, "meta_customer_unknown"
        ):
            self.validate()

    def test_expired_window(self):
        self.profile()
        self.message(hours=25)
        with self.assertRaisesRegex(
            MetaSendError, "meta_template_required"
        ):
            self.validate()

    def test_exactly_24_hours(self):
        self.profile()
        self.message(hours=24)
        with self.assertRaisesRegex(
            MetaSendError, "meta_template_required"
        ):
            self.validate()

    def test_no_inbound_history(self):
        self.profile()
        with self.assertRaisesRegex(
            MetaSendError, "meta_no_inbound_history"
        ):
            self.validate()

    def test_outbound_does_not_open_window(self):
        self.profile()
        self.message(direction="outbound")
        with self.assertRaisesRegex(
            MetaSendError, "meta_no_inbound_history"
        ):
            self.validate()

    def test_future_timestamp(self):
        self.profile()
        self.message(hours=-1)
        with self.assertRaisesRegex(
            MetaSendError, "meta_no_inbound_history"
        ):
            self.validate()

    def test_legacy_message_does_not_open_window(self):
        self.profile()
        self.message(message_id="legacy.synthetic")
        with self.assertRaisesRegex(
            MetaSendError, "meta_no_inbound_history"
        ):
            self.validate()

    def test_conflicting_identity(self):
        self.profile()
        self.profile(self.chat_id + "@c.us")
        self.message()
        with self.assertRaisesRegex(
            MetaSendError, "meta_customer_identity_conflict"
        ):
            self.validate()

    def test_alias_opt_out(self):
        self.profile()
        self.profile(self.chat_id + "@c.us", opted_out=1)
        self.message()
        with self.assertRaisesRegex(
            MetaSendError, "meta_customer_opted_out"
        ):
            self.validate()

    def test_outreach_status_opted_out(self):
        self.profile()
        self.message()
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute(
                "INSERT INTO customer_outreach_state VALUES (1, 'OPTED_OUT')"
            )
        with self.assertRaisesRegex(
            MetaSendError, "meta_customer_opted_out"
        ):
            self.validate()


if __name__ == "__main__":
    unittest.main()
