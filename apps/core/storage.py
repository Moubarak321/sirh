from django.conf import settings
from django.core.files.storage import FileSystemStorage


def get_private_storage():
    """Stockage hors de MEDIA_ROOT : aucun document RH n'est accessible par URL directe."""
    return FileSystemStorage(location=settings.PRIVATE_MEDIA_ROOT, base_url=None)
