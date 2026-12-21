"""Upload validation: size, allowed type, real file signature and a safe file name.

The extension alone is not trusted. A file is accepted only if its content matches the
type it claims to be (PDF header, a ZIP package with the right Office part inside, or
readable text for CSV). Office packages are also checked against "zip bombs" (a small file
that expands to a huge one).
"""

from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from pathlib import PurePath

from app.config import get_settings


class UploadRejected(ValueError):
    def __init__(self, message: str, status: int = 415):
        super().__init__(message)
        self.status = status


ALLOWED = {".pdf": "pdf", ".docx": "docx", ".xlsx": "xlsx", ".csv": "csv"}
OFFICE_PART = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml"}
MAX_EXPANDED_BYTES = 300 * 1024 * 1024


def safe_filename(name: str) -> str:
    name = PurePath(name.replace("\\", "/")).name  # drop any path, e.g. ../../etc/passwd
    name = unicodedata.normalize("NFKC", name)
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip() or "upload"
    return name[:200]


def validate_upload(filename: str, data: bytes) -> tuple[str, str]:
    """Return (safe file name, file type) or raise UploadRejected."""
    settings = get_settings()
    name = safe_filename(filename)
    if not data:
        raise UploadRejected("The file is empty.", 400)
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise UploadRejected(f"The file is larger than {settings.max_upload_mb} MB.", 413)

    suffix = PurePath(name).suffix.lower()
    file_type = ALLOWED.get(suffix)
    if file_type is None:
        allowed = ", ".join(sorted(ALLOWED))
        raise UploadRejected(f"'{suffix or 'no extension'}' files are not supported. Upload {allowed}.")

    if file_type == "pdf" and not data[:1024].lstrip().startswith(b"%PDF-"):
        raise UploadRejected("The file is named .pdf but is not a PDF.")
    if file_type in OFFICE_PART:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as package:
                if OFFICE_PART[file_type] not in package.namelist():
                    raise UploadRejected(f"The file is named {suffix} but is not a valid {suffix} document.")
                if sum(info.file_size for info in package.infolist()) > MAX_EXPANDED_BYTES:
                    raise UploadRejected("The file expands to an unsafe size when opened.", 413)
                if file_type == "xlsx" and "xl/vbaProject.bin" in package.namelist():
                    raise UploadRejected("Workbooks with macros are not accepted. Save the file as a plain .xlsx.")
        except zipfile.BadZipFile:
            raise UploadRejected(f"The file is named {suffix} but is not a valid {suffix} document.") from None
    if file_type == "csv":
        head = data[:65536]
        if b"\x00" in head or head[:4] in (b"PK\x03\x04", b"%PDF"):
            raise UploadRejected("The file is named .csv but is not a text file.")
    return name, file_type
