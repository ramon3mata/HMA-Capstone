"""Explicit operator-requested Meta downloads. Never extract or submit content to AI."""
import base64
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path
from urllib import request, error
from urllib.parse import urlsplit, urlencode

from documents import DOCUMENT_TYPES, MAX_DOCUMENT_BYTES, validate_document
from http_security import urlopen_no_redirect

_LOCK = threading.Lock()


def cleanup_meta_documents(data_dir):
    root = data_dir.resolve() / "meta_documents"
    if root.is_symlink() or root.resolve() != root:
        raise ValueError("document_invalid_path")
    if not root.exists():
        return
    for child in root.iterdir():
        if re.fullmatch(r"[0-9a-f]{32}\.(pdf|docx)", child.name) and not child.is_symlink() and child.is_file():
            if time.time() - child.stat().st_mtime > 86400:
                try:
                    child.unlink()
                except OSError:
                    pass


def document_metadata(record):
    doc = record.get("document")
    if not isinstance(doc, dict):
        raise ValueError("document_invalid_metadata")
    media_id, name, mime, digest = (doc.get(k) for k in ("id", "filename", "mime_type", "sha256"))
    if (not isinstance(media_id, str) or not re.fullmatch(r"[0-9]{1,64}", media_id)
            or not isinstance(name, str) or len(name) > 180 or re.search(r'[\\/:\x00-\x1f]', name)
            or DOCUMENT_TYPES.get(Path(name).suffix.lower()) != mime):
        raise ValueError("document_unsupported_type_or_name")
    digest_bytes(digest)
    return media_id, name, mime, digest


def digest_bytes(value):
    try:
        if isinstance(value, str) and re.fullmatch(r"[a-fA-F0-9]{64}", value):
            return bytes.fromhex(value)
        result = base64.b64decode(value, validate=True)
        if len(result) == 32:
            return result
    except (ValueError, TypeError):
        pass
    raise ValueError("document_invalid_hash")


def register_document(db_path, message_id, record):
    media_id, name, mime, digest = document_metadata(record)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("""INSERT INTO meta_document_media
            (message_id,media_id,original_name,mime_type,sha256) VALUES (?,?,?,?,?)
            ON CONFLICT(message_id) DO NOTHING""", (message_id, media_id, name, mime, digest))


def _download(media_id, name, mime, digest):
    token = os.environ.get("META_ACCESS_TOKEN", "").strip()
    version = os.environ.get("META_GRAPH_API_VERSION", "v26.0")
    phone = os.environ.get("META_PHONE_NUMBER_ID", "")
    if not token or not re.fullmatch(r"v[0-9]+\.[0-9]+", version) or not re.fullmatch(r"[0-9]+", phone):
        raise ValueError("document_meta_not_configured")
    headers = {"Authorization": "Bearer " + token}
    url = f"https://graph.facebook.com/{version}/{media_id}?" + urlencode({"phone_number_id": phone})
    try:
        with urlopen_no_redirect(request.Request(url, headers=headers), timeout=15) as response:
            raw = response.read(16385)
        if len(raw) > 16384:
            raise ValueError("document_invalid_metadata")
        metadata = json.loads(raw)
        target = urlsplit(metadata.get("url", ""))
        if (target.scheme != "https" or target.hostname != "lookaside.fbsbx.com"
                or target.port not in (None, 443) or target.username or target.password or target.fragment
                or target.path != "/whatsapp_business/attachments/"):
            raise ValueError("document_untrusted_download_url")
        size = metadata.get("file_size")
        if (type(size) is not int or not 0 < size <= MAX_DOCUMENT_BYTES
                or metadata.get("mime_type") != mime or str(metadata.get("id")) != media_id):
            raise ValueError("document_invalid_size_or_type")
        if digest_bytes(metadata.get("sha256")) != digest_bytes(digest):
            raise ValueError("document_hash_mismatch")
        with urlopen_no_redirect(request.Request(target.geturl(), headers=headers), timeout=20) as response:
            if response.headers.get("Content-Length") and int(response.headers["Content-Length"]) != size:
                raise ValueError("document_invalid_size")
            content = response.read(MAX_DOCUMENT_BYTES + 1)
        if len(content) != size or hashlib.sha256(content).digest() != digest_bytes(digest):
            raise ValueError("document_hash_mismatch")
        validate_document(name, mime, content)
        return content
    except error.HTTPError as exc:
        raise ValueError("document_media_expired_or_unavailable" if exc.code in (400, 404, 410)
                         else "document_meta_download_failed") from None
    except ValueError:
        raise
    except Exception:
        raise ValueError("document_meta_download_failed") from None


def read_meta_document(db_path, data_dir, message_id):
    with _LOCK:
        with closing(sqlite3.connect(db_path)) as conn:
            row = conn.execute("""SELECT d.media_id, d.original_name, d.mime_type, d.sha256, d.storage_name
                FROM meta_document_media d JOIN messages m ON m.id=d.message_id
                WHERE d.message_id=? AND m.direction='inbound' AND m.has_media=1
                  AND m.message_type='document'""", (message_id,)).fetchone()
        if not row:
            return None
        media_id, name, mime, digest, stored = row
        root = data_dir.resolve() / "meta_documents"
        if root.is_symlink() or root.resolve() != root:
            raise ValueError("document_invalid_path")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        cleanup_meta_documents(data_dir)
        if stored:
            if not re.fullmatch(r"[0-9a-f]{32}\.(pdf|docx)", stored):
                raise ValueError("document_invalid_path")
            cached = root / stored
            if cached.is_symlink() or cached.resolve().parent != root:
                raise ValueError("document_invalid_path")
            if cached.is_file():
                with cached.open("rb") as handle:
                    content = handle.read(MAX_DOCUMENT_BYTES + 1)
                if hashlib.sha256(content).digest() != digest_bytes(digest):
                    raise ValueError("document_hash_mismatch")
                return name, validate_document(name, mime, content), content
        content = _download(media_id, name, mime, digest)
        storage_name = uuid.uuid4().hex + Path(name).suffix.lower()
        target = root / storage_name
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(content)
            with closing(sqlite3.connect(db_path)) as conn, conn:
                conn.execute("UPDATE meta_document_media SET storage_name=? WHERE message_id=?", (storage_name, message_id))
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return name, mime, content
