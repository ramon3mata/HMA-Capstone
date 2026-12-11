"""Open only identified PDF/DOCX attachments already in application storage.

No Meta downloads, arbitrary URLs, text extraction or AI/profile integration.
"""

import io
import re
import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path
from xml.etree import ElementTree

MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
DOCUMENT_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def validate_document(name: str, mime: str, content: bytes) -> str:
    if not name or re.search(r'[\\/:\x00-\x1f]', name) or name in (".", ".."):
        raise ValueError("document_invalid_name")
    extension = Path(name).suffix.lower()
    expected = DOCUMENT_TYPES.get(extension)
    if not expected or mime.lower() != expected:
        raise ValueError("document_unsupported_type")
    if not content or len(content) > MAX_DOCUMENT_BYTES:
        raise ValueError("document_invalid_size")
    if extension == ".pdf":
        if not content.startswith(b"%PDF-") or b"%%EOF" not in content[-1024:]:
            raise ValueError("document_invalid_pdf")
        # PDF names permit #xx escapes. Canonicalize them before inspecting
        # actions, and refuse containers that hide object dictionaries from
        # this deliberately limited validator. This is not an AV scan.
        names = re.sub(rb"#[0-9a-fA-F]{2}", lambda match: bytes([int(match[0][1:], 16)]), content)
        if re.search(rb"/(ObjStm|Encrypt)\b", names, re.I):
            raise ValueError("document_pdf_not_inspectable")
        if re.search(rb"/(JavaScript|JS|Launch|EmbeddedFile|OpenAction|AA|XFA|RichMedia)\b", names, re.I):
            raise ValueError("document_active_content")
    else:
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                entries = archive.infolist()
                names = [item.filename for item in entries]
                if (len(entries) > 256 or len(names) != len(set(names))
                        or sum(item.file_size for item in entries) > 30 * 1024 * 1024
                        or "[Content_Types].xml" not in names or "word/document.xml" not in names):
                    raise ValueError("document_invalid_docx")
                for item in entries:
                    parts = item.filename.replace("\\", "/").split("/")
                    lowered = item.filename.lower()
                    if (item.flag_bits & 1 or item.filename.startswith(("/", "\\"))
                            or ".." in parts or ":" in item.filename
                            or any(token in lowered for token in ("vbaproject", "activex/", "embeddings/"))
                            or lowered.endswith((".exe", ".dll", ".bin"))):
                        raise ValueError("document_active_content")
                    if lowered.endswith((".xml", ".rels")):
                        xml = archive.read(item)
                        # UTF-16/32 insert NUL bytes between the ASCII markup.
                        # Reject declarations before parsing/expanding entities.
                        if re.search(rb"<!DOCTYPE|<!ENTITY", xml.replace(b"\x00", b""), re.I):
                            raise ValueError("document_active_content")
                        root = ElementTree.fromstring(xml)
                        if any(node.attrib.get("TargetMode", "").lower() == "external" for node in root.iter()):
                            raise ValueError("document_active_content")
                        instructions = []
                        runs = []
                        for node in root.iter():
                            if node.tag.rsplit("}", 1)[-1] == "instrText":
                                runs.append("".join(node.itertext()))
                            instructions.extend(value for key, value in node.attrib.items()
                                                if key.rsplit("}", 1)[-1] == "instr")
                        instructions.append("".join(runs))
                        if any(re.search(r"\b(DDEAUTO|DDE|LINK|INCLUDETEXT|INCLUDEPICTURE|DATABASE|MACROBUTTON)\b",
                                         instruction, re.I) for instruction in instructions):
                            raise ValueError("document_active_content")
                types = archive.read("[Content_Types].xml")
                if (b"wordprocessingml.document.main+xml" not in types
                        or b"macroenabled" in types.lower()):
                    raise ValueError("document_invalid_docx")
        except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, RuntimeError) as exc:
            raise ValueError("document_invalid_docx") from exc
    return expected


def read_message_document(db_path: Path, data_dir: Path, message_id: int):
    with closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        row = conn.execute(
            "SELECT file_name, mime_type FROM messages WHERE id = ? AND has_media = 1", (message_id,)
        ).fetchone()
    if not row:
        raise ValueError("document_unavailable")
    name, mime = str(row[0] or ""), str(row[1] or "")
    # Older locally stored uploads lack MIME metadata. The extension selects
    # the validator; the file still has to pass the full content checks.
    mime = mime or DOCUMENT_TYPES.get(Path(name).suffix.lower(), "")
    if not name or re.search(r'[\\/:\x00-\x1f]', name):
        raise ValueError("document_invalid_name")
    for directory in ("attachments", "outgoing_files"):
        root = data_dir.resolve() / directory
        # Windows junctions can redirect a directory without is_symlink().
        if root.is_symlink() or root.resolve() != root:
            raise ValueError("document_invalid_path")
        candidate = root / name
        if candidate.is_symlink() or candidate.resolve().parent != root:
            raise ValueError("document_invalid_path")
        if candidate.is_file():
            with candidate.open("rb") as handle:
                content = handle.read(MAX_DOCUMENT_BYTES + 1)
            return name, validate_document(name, mime, content), content
    raise ValueError("document_unavailable")
