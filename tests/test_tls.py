from __future__ import annotations

import os
import unittest

from recordhub.composition.tls import ensure_ca_bundle


class EnsureCaBundleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.previous = os.environ.pop("SSL_CERT_FILE", None)

    def tearDown(self) -> None:
        if self.previous is None:
            os.environ.pop("SSL_CERT_FILE", None)
        else:
            os.environ["SSL_CERT_FILE"] = self.previous

    def test_missing_variable_falls_back_to_certifi(self):
        os.environ.pop("SSL_CERT_FILE", None)
        path = ensure_ca_bundle()
        self.assertIsNotNone(path)
        self.assertTrue(os.path.exists(path))
        self.assertEqual(path, os.environ["SSL_CERT_FILE"])

    def test_existing_variable_is_kept(self):
        os.environ["SSL_CERT_FILE"] = "/etc/ssl/custom.pem"
        self.assertEqual("/etc/ssl/custom.pem", ensure_ca_bundle())
        self.assertEqual("/etc/ssl/custom.pem", os.environ["SSL_CERT_FILE"])


if __name__ == "__main__":
    unittest.main()
