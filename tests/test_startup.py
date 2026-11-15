import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from autoclean import startup

if os.name == "nt":
    import winreg


@unittest.skipUnless(os.name == "nt", "Windows registry required")
class StartupTests(unittest.TestCase):
    def setUp(self):
        self.registry_root = rf"Software\AutoClean.StartupTest-{uuid4()}"
        self.run_key = self.registry_root + r"\Run"
        self.approval_key = self.registry_root + r"\Approved"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.registry_root):
            pass
        self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, self.registry_root)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.run_key):
            pass
        self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, self.run_key)
        registry_paths = patch.multiple(
            startup, RUN_KEY=self.run_key, STARTUP_APPROVED_RUN_KEY=self.approval_key, create=True
        )
        registry_paths.start()
        self.addCleanup(registry_paths.stop)

    def set_approval(self, marker):
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.approval_key) as key:
            winreg.SetValueEx(key, "AutoClean", 0, winreg.REG_BINARY, marker)
            winreg.SetValueEx(key, "OtherApp", 0, winreg.REG_BINARY, marker)
        self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, self.approval_key)

    def test_windows_disabled_entry_is_reported_disabled_without_changing_it(self):
        disabled = bytes.fromhex("03 00 00 00 D9 BD 96 BF D9 3A DD 01")
        startup.set_startup(True)
        self.set_approval(disabled)

        self.assertFalse(startup.is_startup_enabled())
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.approval_key) as key:
            self.assertEqual(winreg.QueryValueEx(key, "AutoClean"), (disabled, winreg.REG_BINARY))

    def test_explicit_enable_clears_only_own_disabled_approval(self):
        disabled = bytes.fromhex("03 00 00 00 D9 BD 96 BF D9 3A DD 01")
        self.set_approval(disabled)

        startup.set_startup(True)

        self.assertTrue(startup.is_startup_enabled())
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.approval_key) as key:
            with self.assertRaises(FileNotFoundError):
                winreg.QueryValueEx(key, "AutoClean")
            self.assertEqual(winreg.QueryValueEx(key, "OtherApp"), (disabled, winreg.REG_BINARY))

    def test_explicit_enable_preserves_enabled_approval(self):
        enabled = bytes.fromhex("02 00 00 00 00 00 00 00 00 00 00 00")
        self.set_approval(enabled)

        startup.set_startup(True)

        self.assertTrue(startup.is_startup_enabled())
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.approval_key) as key:
            self.assertEqual(winreg.QueryValueEx(key, "AutoClean"), (enabled, winreg.REG_BINARY))

    def test_register_background_command_and_remove_it_without_approval(self):
        self.assertFalse(startup.is_startup_enabled())

        startup.set_startup(True)

        self.assertTrue(startup.is_startup_enabled())
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.run_key) as key:
            command, value_type = winreg.QueryValueEx(key, "AutoClean")
        self.assertEqual(value_type, winreg.REG_SZ)
        self.assertTrue(command.endswith('app.py" --background'), command)

        startup.set_startup(False)

        self.assertFalse(startup.is_startup_enabled())
