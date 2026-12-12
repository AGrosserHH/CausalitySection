"""Where the secret key comes from. No database is needed."""
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from causal_project.settings import INSECURE_DEV_SECRET_KEY, resolve_secret_key


class SecretKeyTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data_dir = Path(folder.name)

    def resolve(self, environment_value=None):
        values = {} if environment_value is None else {"DJANGO_SECRET_KEY": environment_value}
        with patch.dict(os.environ, values):
            if environment_value is None:
                os.environ.pop("DJANGO_SECRET_KEY", None)
            return resolve_secret_key(self.data_dir)

    def test_environment_variable_wins(self):
        (self.data_dir / "secret_key").write_text("from-the-file")
        self.assertEqual(self.resolve("from-the-environment"), "from-the-environment")

    def test_key_file_in_the_data_folder_is_used_without_the_variable(self):
        # What `docker compose exec backend python manage.py ...` relies on: the start-up
        # script generated the file, and this process never received the variable.
        (self.data_dir / "secret_key").write_text("from-the-file\n")
        self.assertEqual(self.resolve(), "from-the-file")
        self.assertEqual(self.resolve(""), "from-the-file")

    def test_without_either_the_development_key_is_returned_for_the_guard_to_reject(self):
        self.assertEqual(self.resolve(), INSECURE_DEV_SECRET_KEY)
        (self.data_dir / "secret_key").write_text("  \n")
        self.assertEqual(self.resolve(), INSECURE_DEV_SECRET_KEY)
