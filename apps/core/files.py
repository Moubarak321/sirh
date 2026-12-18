"""Contrôle des fichiers téléversés : extension, taille, signature réelle du contenu, empreinte."""
import hashlib
import io
import zipfile

from django.conf import settings
from django.core.exceptions import ValidationError

# extension -> (type MIME, contrôle de signature)
ALLOWED = {
    "pdf": "application/pdf",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
IMPORT_ALLOWED = {"xlsx": ALLOWED["xlsx"], "csv": "text/csv"}
# Formats anciens (.doc, .xls) et exécutables/scripts volontairement refusés (macros, contenu actif).


def _read_head(f, n=16):
    f.seek(0)
    head = f.read(n)
    f.seek(0)
    return head


def _check_signature(ext, f):
    head = _read_head(f)
    if ext == "pdf":
        ok = head.startswith(b"%PDF-")
    elif ext in ("jpg", "jpeg"):
        ok = head.startswith(b"\xff\xd8\xff")
    elif ext == "png":
        ok = head.startswith(b"\x89PNG\r\n\x1a\n")
    elif ext in ("docx", "xlsx"):
        ok = False
        if head.startswith(b"PK\x03\x04"):
            f.seek(0)
            try:
                with zipfile.ZipFile(io.BytesIO(f.read())) as z:
                    names = z.namelist()
                prefix = "word/" if ext == "docx" else "xl/"
                ok = "[Content_Types].xml" in names and any(n.startswith(prefix) for n in names)
                if any(n.lower().endswith("vbaproject.bin") for n in names):
                    ok = False  # macros
            except zipfile.BadZipFile:
                ok = False
            f.seek(0)
    elif ext == "csv":
        f.seek(0)
        sample = f.read(4096)
        f.seek(0)
        ok = b"\x00" not in sample
    else:
        ok = False
    if not ok:
        raise ValidationError("Le contenu du fichier ne correspond pas à son extension.")


def validate_upload(f, *, max_bytes=None, allowed=None):
    """Valide un fichier téléversé. Retourne ``dict(ext, content_type, size, checksum)`` ou lève ``ValidationError``."""
    allowed = allowed or ALLOWED
    max_bytes = max_bytes or settings.DOCUMENT_MAX_BYTES
    name = getattr(f, "name", "") or ""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in allowed:
        raise ValidationError(f"Type de fichier non autorisé. Formats acceptés : {', '.join(sorted(allowed))}.")
    if f.size > max_bytes:
        raise ValidationError(f"Fichier trop volumineux (maximum {max_bytes // (1024 * 1024)} Mo).")
    if f.size == 0:
        raise ValidationError("Le fichier est vide.")
    _check_signature(ext, f)
    f.seek(0)
    digest = hashlib.sha256()
    for chunk in f.chunks():
        digest.update(chunk)
    f.seek(0)
    return {"ext": ext, "content_type": allowed[ext], "size": f.size, "checksum": digest.hexdigest()}
