"""Configuration validation only. No transport, credentials or remote commands."""
import os
import unittest
from unittest.mock import patch

from dftb_bo.remote import RemoteConfig


class RemoteConfigGuardTests(unittest.TestCase):
    def setUp(self):
        self.root = "/example/home"
        self.fields = {
            "account": "demo@invalid",
            "work_root": self.root + "/demo/dftb_bo_runs",
            "template_dir": self.root + "/demo/templates",
            "partition": "unconfigured",
        }

    def test_missing_fields_have_no_fallback(self):
        for name in self.fields:
            fields = self.fields.copy()
            del fields[name]
            with self.subTest(name=name), self.assertRaises(TypeError):
                RemoteConfig(**fields)

    def test_anchor_is_required_and_cannot_be_inferred_from_the_paths(self):
        for prefix in ("", "/home", "../home", "/../home", "/empty/place/home", "/other/home"):
            with self.subTest(prefix=prefix), patch.dict(os.environ, CK_DFTB_HOME_PREFIX=prefix):
                with self.assertRaises(ValueError):
                    RemoteConfig(**self.fields)

    def test_account_isolation_and_template_separation(self):
        with patch.dict(os.environ, CK_DFTB_HOME_PREFIX=self.root):
            self.assertEqual(RemoteConfig(**self.fields).max_jobs, 0)
            for override in [
                {"work_root": self.root + "/demo/old"},
                {"work_root": self.root + "/another/dftb_bo_runs"},
                {"template_dir": self.root + "/demo/dftb_bo_runs/templates"},
                {"template_dir": self.root + "/another/templates"},
                {"template_dir": self.root + "/demo/../other"},
                {"template_dir": self.root + "/demo"},
                {"account": "-o@invalid"},
            ]:
                with self.subTest(fields=override), self.assertRaises(ValueError):
                    RemoteConfig(**{**self.fields, **override})
