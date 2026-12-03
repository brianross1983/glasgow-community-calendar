import os
import tempfile
import unittest
from unittest.mock import patch

import desktop_app


class GoogleOAuthConfigTests(unittest.TestCase):
    def test_finds_publisher_client_config_in_bundled_app_directory(self):
        with tempfile.TemporaryDirectory() as bundle_dir:
            config_path = os.path.join(bundle_dir, "client_secret.json")
            with open(config_path, "w", encoding="utf-8") as config_file:
                config_file.write("{}")

            with (
                patch.object(desktop_app.sys, "frozen", True, create=True),
                patch.object(desktop_app.sys, "_MEIPASS", bundle_dir, create=True),
            ):
                self.assertEqual(desktop_app.publisher_client_config_path(), config_path)


if __name__ == "__main__":
    unittest.main()
