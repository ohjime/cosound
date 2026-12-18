"""Resolve selected provider IDs without trusting client-supplied files or credits."""

from contextlib import ExitStack, contextmanager

from . import providers
from .models import MediaImport


@contextmanager
def source_files(uploads, sources):
    # UploadedFiles may be backed by open temporary files. Don't deep-copy
    # them, and keep both originals open through validation and baking.
    files = dict(uploads.items())
    credits = []
    with ExitStack() as stack:
        for field, (provider, provider_id) in sources.items():
            upload, metadata = stack.enter_context(providers.import_media(provider, provider_id))
            files[field] = upload
            credits.append(metadata)
        yield files, credits


def save_credits(sound, credits):
    """Called within the same transaction as the private sound and mix."""
    for credit in credits:
        MediaImport.objects.create(sound=sound, **credit)
