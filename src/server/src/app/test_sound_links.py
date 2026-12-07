from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from storages.backends.s3 import S3Storage

from app.sound_links import manifest_sound_url


class ManifestSoundLinkTests(TestCase):
    def test_reuses_by_file_until_refresh_and_distinguishes_storage(self):
        storage = S3Storage(access_key="fixture", secret_key="fixture", querystring_expire=60)
        other = S3Storage(access_key="fixture", secret_key="fixture", bucket_name="other")
        file = SimpleNamespace(name="sounds/a.wav", storage=storage)
        with patch.object(storage, "url", side_effect=["a", "b", "new-a"]) as sign:
            with patch("app.sound_links.time", return_value=60):
                self.assertEqual(manifest_sound_url(file), "a")
                self.assertEqual(manifest_sound_url(file), "a")
                self.assertEqual(manifest_sound_url(SimpleNamespace(name="sounds/b.wav", storage=storage)), "b")
            with patch("app.sound_links.time", return_value=91):
                self.assertEqual(manifest_sound_url(file), "new-a")
            self.assertEqual(sign.call_count, 3)
        with patch.object(other, "url", return_value="other-bucket"):
            self.assertEqual(manifest_sound_url(SimpleNamespace(name=file.name, storage=other)), "other-bucket")

    def test_preserves_storage_behavior_for_temporary_credentials(self):
        storage = S3Storage(access_key="fixture", secret_key="fixture", security_token="temporary")
        file = SimpleNamespace(name="sounds/a.wav", storage=storage, url="fresh")
        self.assertEqual(manifest_sound_url(file), "fresh")
