"""Centralized File Handling Service — Validates, stores, and serves files securely.

Security measures:
- File size limits (10 MB default)
- MIME type allowlist (medical-safe types only)
- Extension allowlist
- Magic bytes verification
- Tenant-scoped storage paths
- UUID filenames (prevent path traversal)
"""

import io
import os
import uuid
import logging
import mimetypes
import warnings
from pathlib import Path
from typing import Optional

from fastapi import UploadFile, HTTPException
from PIL import Image, UnidentifiedImageError

logger = logging.getLogger("smart_clinic.file_service")

# === CONFIGURATION ===
MAX_FILE_SIZE_MB = int(os.getenv("MAX_UPLOAD_SIZE_MB", "10"))
MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024

# Allowed MIME types for a dental clinic application
ALLOWED_MIME_TYPES = {
    # Images (X-rays, photos, scans)
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/bmp",
    "image/tiff",
    # Documents
    "application/pdf",
    # DICOM (dental imaging standard)
    "application/dicom",
    # Office documents
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

# Allowed file extensions
ALLOWED_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif",
    ".pdf", ".dcm",
    ".doc", ".docx", ".xls", ".xlsx",
}

# Dangerous extensions that MUST be blocked regardless
BLOCKED_EXTENSIONS = {
    ".exe", ".bat", ".cmd", ".sh", ".ps1", ".vbs", ".js",
    ".msi", ".dll", ".scr", ".com", ".pif", ".hta",
    ".php", ".py", ".rb", ".pl", ".cgi",
    ".svg",  # SVG can contain scripts
}

# Canonical MIME type for each allowed non-image document extension
_DOCUMENT_EXTENSION_MIMES = {
    ".pdf": "application/pdf",
    ".dcm": "application/dicom",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

# Magic bytes signatures for common file types
MAGIC_BYTES = {
    b"\xff\xd8\xff": "image/jpeg",
    b"\x89PNG\r\n\x1a\n": "image/png",
    b"RIFF": "image/webp",  # Partial — WebP starts with RIFF
    b"%PDF": "application/pdf",
    b"PK": "application/zip",  # docx/xlsx are ZIP archives
    b"\xd0\xcf\x11\xe0": "application/msword",  # OLE2 (doc/xls)
}


def _get_upload_root() -> Path:
    """Get the root upload directory."""
    from pathlib import Path
    project_root = Path(__file__).resolve().parent.parent.parent
    return project_root / "uploads"


def _localized(language: str | None, arabic: str, english: str) -> str:
    """Pick the validation message for the request language."""
    return english if (language or "").lower().startswith("en") else arabic


def validate_file(file: UploadFile, language: str | None = None) -> tuple[str, str]:
    """
    Validate an uploaded file for security.

    Args:
        file: The uploaded file.
        language: Optional Accept-Language value used to localize errors.

    Returns:
        Tuple of (safe_filename, validated_content_type)

    Raises:
        HTTPException 400 if validation fails
    """
    if not file.filename:
        raise HTTPException(
            status_code=400,
            detail=_localized(language, "اسم الملف مطلوب", "File name is required"),
        )

    # 1. Check extension
    original_ext = os.path.splitext(file.filename)[1].lower()

    if original_ext in BLOCKED_EXTENSIONS:
        logger.warning(
            "[FILE_SECURITY] Blocked dangerous file extension: %s (filename: %s)",
            original_ext, file.filename
        )
        raise HTTPException(
            status_code=400,
            detail=_localized(
                language,
                f"نوع الملف '{original_ext}' غير مسموح به لأسباب أمنية",
                f"File type '{original_ext}' is not allowed for security reasons",
            ),
        )

    if original_ext not in ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise HTTPException(
            status_code=400,
            detail=_localized(
                language,
                f"نوع الملف '{original_ext}' غير مدعوم. الأنواع المسموحة: {allowed}",
                f"File type '{original_ext}' is not supported. Allowed types: {allowed}",
            ),
        )

    # 2. Check MIME type
    content_type = file.content_type or mimetypes.guess_type(file.filename)[0] or _DOCUMENT_EXTENSION_MIMES.get(original_ext) or "application/octet-stream"

    if content_type not in ALLOWED_MIME_TYPES:
        # Be lenient with MIME types — browsers sometimes send wrong ones
        # But log it for monitoring
        guessed = mimetypes.guess_type(file.filename)[0] or _DOCUMENT_EXTENSION_MIMES.get(original_ext)
        if guessed and guessed in ALLOWED_MIME_TYPES:
            content_type = guessed
            logger.info("[FILE] Corrected MIME type from '%s' to '%s'", file.content_type, content_type)
        else:
            logger.warning(
                "[FILE_SECURITY] Rejected MIME type: %s for file: %s",
                content_type, file.filename
            )
            raise HTTPException(
                status_code=400,
                detail=_localized(
                    language,
                    f"نوع المحتوى '{content_type}' غير مسموح به",
                    f"Content type '{content_type}' is not allowed",
                ),
            )

    expected_doc_mime = _DOCUMENT_EXTENSION_MIMES.get(original_ext)
    if expected_doc_mime is not None and content_type != expected_doc_mime:
        logger.warning(
            "[FILE_SECURITY] Extension/MIME mismatch: '%s' declared as '%s'",
            original_ext, content_type,
        )
        raise HTTPException(
            status_code=400,
            detail=_localized(
                language,
                "محتوى الملف لا يتطابق مع نوع الملف المُعلن",
                "File content type does not match the declared file extension",
            ),
        )

    # 3. Check file size (read first chunk to verify)
    file.file.seek(0, 2)  # Seek to end
    file_size = file.file.tell()
    file.file.seek(0)  # Reset to beginning

    if file_size > MAX_FILE_SIZE_BYTES:
        size_mb = file_size // (1024 * 1024)
        raise HTTPException(
            status_code=400,
            detail=_localized(
                language,
                f"حجم الملف ({size_mb} MB) يتجاوز الحد الأقصى ({MAX_FILE_SIZE_MB} MB)",
                f"File size ({size_mb} MB) exceeds the maximum limit ({MAX_FILE_SIZE_MB} MB)",
            ),
        )

    if file_size == 0:
        raise HTTPException(
            status_code=400,
            detail=_localized(language, "الملف فارغ", "The file is empty"),
        )

    # 4. Verify magic bytes & image payload decodability (132 bytes covers DICOM Part 10 preamble + "DICM")
    header = file.file.read(132)
    file.file.seek(0)

    _verify_magic_bytes(header, original_ext, content_type)
    if original_ext in _IMAGE_EXTENSIONS or content_type.startswith("image/"):
        _verify_image_payload(file)

    # 5. Generate safe filename (UUID + original extension)
    safe_filename = f"{uuid.uuid4()}{original_ext}"

    return safe_filename, content_type


_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif"}
_SUPPORTED_PIL_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP", "BMP", "TIFF"}
_MAX_IMAGE_PIXELS = 40_000_000


def _has_known_image_magic(header: bytes) -> bool:
    if header.startswith(b"\xff\xd8\xff") or header.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return True
    if header.startswith(b"BM"):
        return True
    if header.startswith(b"II*\x00") or header.startswith(b"MM\x00*"):
        return True
    return False


def _verify_image_payload(file: UploadFile) -> None:
    """Decode and verify image bytes with Pillow regardless of storage backend."""
    try:
        file.file.seek(0)
        raw = file.file.read()
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as probe:
                if probe.format not in _SUPPORTED_PIL_IMAGE_FORMATS or probe.width * probe.height > _MAX_IMAGE_PIXELS:
                    raise HTTPException(
                        status_code=400,
                        detail="ملف الصورة غير صالح أو أبعاده غير مدعومة",
                    )
                probe.verify()
            with Image.open(io.BytesIO(raw)) as image:
                image.seek(0)
                image.load()
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        logger.warning("[FILE_SECURITY] Rejected invalid/corrupt image payload for file: %s", file.filename)
        raise HTTPException(
            status_code=400,
            detail="ملف الصورة غير صالح أو تالف",
        )
    finally:
        file.file.seek(0)


def _verify_magic_bytes(header: bytes, extension: str, content_type: str):
    """Verify that file header matches expected type (defense against renamed executables)."""
    if not header:
        return

    is_image = extension in _IMAGE_EXTENSIONS or content_type.startswith("image/")

    # Enforce strict magic bytes for non-image document formats
    if extension == ".dcm":
        if len(header) < 132 or header[128:132] != b"DICM":
            logger.warning("[FILE_SECURITY] Magic bytes mismatch for DICOM extension '%s'", extension)
            raise HTTPException(
                status_code=400,
                detail="محتوى الملف لا يتطابق مع نوع الملف المُعلن",
            )
        return

    strict_doc_prefixes = {
        ".pdf": b"%PDF",
        ".docx": b"PK\x03\x04",
        ".xlsx": b"PK\x03\x04",
        ".doc": b"\xd0\xcf\x11\xe0",
        ".xls": b"\xd0\xcf\x11\xe0",
    }
    expected_prefix = strict_doc_prefixes.get(extension)
    if expected_prefix is not None and not header.startswith(expected_prefix):
        logger.warning(
            "[FILE_SECURITY] Magic bytes mismatch for document extension '%s'",
            extension,
        )
        raise HTTPException(
            status_code=400,
            detail="محتوى الملف لا يتطابق مع نوع الملف المُعلن",
        )

    # Check known signatures
    for magic, expected_mime in MAGIC_BYTES.items():
        if header.startswith(magic):
            # If we found a match, verify it's consistent
            if is_image and not expected_mime.startswith("image/"):
                logger.warning(
                    "[FILE_SECURITY] Magic bytes mismatch: header says '%s' but MIME is '%s'",
                    expected_mime, content_type
                )
                raise HTTPException(
                    status_code=400,
                    detail="محتوى الملف لا يتطابق مع نوع الملف المُعلن"
                )
            if not is_image:
                return
            break

    # For images, reject files lacking valid image magic bytes
    if is_image and not _has_known_image_magic(header):
        logger.warning(
            "[FILE_SECURITY] Invalid magic bytes for supposed image file: %s",
            extension
        )
        raise HTTPException(
            status_code=400,
            detail="محتوى الملف لا يتطابق مع نوع الصورة المُعلن"
        )


def save_file_locally(
    file: UploadFile,
    safe_filename: str,
    tenant_id: Optional[int] = None,
) -> str:
    """
    Save a validated file to the local filesystem.

    Args:
        file: The validated upload file
        safe_filename: UUID-based safe filename from validate_file()
        tenant_id: Tenant ID for scoped storage

    Returns:
        Relative path for DB storage (e.g., "tenant_5/abc123.jpg")
    """
    upload_root = _get_upload_root()

    # Tenant-scoped subdirectory
    if tenant_id:
        tenant_dir = upload_root / f"tenant_{tenant_id}"
    else:
        tenant_dir = upload_root / "system"

    tenant_dir.mkdir(parents=True, exist_ok=True)

    # Write file
    target_path = tenant_dir / safe_filename

    try:
        file.file.seek(0)
        with open(target_path, "wb") as f:
            # Read in chunks to handle large files
            while chunk := file.file.read(8192):
                f.write(chunk)
    except Exception as e:
        logger.error("[FILE] Failed to save file: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="فشل في حفظ الملف")

    # Return relative path for DB storage
    if tenant_id:
        return f"tenant_{tenant_id}/{safe_filename}"
    return f"system/{safe_filename}"


def get_file_path(relative_path: str) -> Path:
    """
    Resolve a relative file path to an absolute path, with path traversal protection.

    Args:
        relative_path: The path stored in the database

    Returns:
        Absolute path to the file

    Raises:
        HTTPException 404 if file doesn't exist
        HTTPException 400 if path traversal detected
    """
    upload_root = _get_upload_root().resolve()
    resolved = (upload_root / relative_path).resolve()

    # Path.relative_to performs a component-aware boundary check. A string
    # prefix check is insufficient because a sibling such as `uploads_evil`
    # also starts with the characters in `uploads`.
    try:
        resolved.relative_to(upload_root)
    except ValueError:
        logger.warning("[FILE_SECURITY] Path traversal attempt: %s", relative_path)
        raise HTTPException(status_code=400, detail="مسار ملف غير صالح")

    if not resolved.exists():
        raise HTTPException(status_code=404, detail="الملف غير موجود")

    return resolved
