"""Upload validation: size, allowed type, real file signature and a safe file name.

The extension alone is not trusted. A file is accepted only if its content matches the
type it claims to be (PDF header, or a ZIP package with the right Office part inside).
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


ALLOWED = {".pdf": "pdf", ".docx": "docx"}
OFFICE_PART = {"docx": "word/document.xml"}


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
        except zipfile.BadZipFile:
            raise UploadRejected(f"The file is named {suffix} but is not a valid {suffix} document.") from None
    return name, file_type
