from contextlib import ExitStack
import ctypes
from ctypes import wintypes
from pathlib import Path
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from autoclean import cleaners
from autoclean.cleaning import rammap_elevation, windows
from autoclean.cleaning.catalog import CleanResult, RAMMAP_FLAGS


class RamMapRoutingTests(unittest.TestCase):
    def test_all_five_flags_request_only_rammap_elevation(self):
        for hide_windows in (True, False):
            for key, flag in RAMMAP_FLAGS.items():
                with self.subTest(key=key, hidden=hide_windows), ExitStack() as stack:
                    stack.enter_context(patch.object(windows, "find_rammap", return_value=Path("RAMMap.exe")))
                    stack.enter_context(patch.object(windows, "is_admin", return_value=False))
                    launch = stack.enter_context(patch.object(windows, "run_elevated_rammap"))
                    direct = stack.enter_context(patch.object(windows, "_run_on_hidden_desktop"))
                    launch.return_value.returncode = 0
                    result = cleaners.clean_cleaner(key, hide_windows=hide_windows)
                    launch.assert_called_once_with(Path("RAMMap.exe"), flag, hide_windows)
                    direct.assert_not_called()
                    self.assertFalse(result.errors)
                    self.assertEqual(result.message, f"RAMMap {flag} 已完成")

    def test_admin_keeps_hidden_and_visible_execution_paths(self):
        with patch.object(windows, "find_rammap", return_value=Path("RAMMap64.exe")), \
             patch.object(windows, "is_admin", return_value=True), \
             patch.object(windows, "run_elevated_rammap") as elevate, \
             patch.object(windows, "_run_on_hidden_desktop") as hidden, \
             patch.object(windows.subprocess, "run") as visible:
            hidden.return_value.returncode = visible.return_value.returncode = 0
            cleaners.clean_cleaner("rammap_standby_list")
            cleaners.clean_cleaner("rammap_priority0_standby", hide_windows=False)
            hidden.assert_called_once_with(["RAMMap64.exe", "-Et"], timeout=120)
            visible.assert_called_once_with(["RAMMap64.exe", "-E0"], check=False, timeout=120)
            elevate.assert_not_called()

    def test_cancel_skips_remaining_rammap_only(self):
        cancelled = OSError("cancelled")
        cancelled.winerror = 1223
        with ExitStack() as stack:
            stack.enter_context(patch.object(windows, "find_rammap", return_value=Path("RAMMap.exe")))
            stack.enter_context(patch.object(windows, "is_admin", return_value=False))
            launch = stack.enter_context(patch.object(windows, "run_elevated_rammap", side_effect=cancelled))
            other = stack.enter_context(patch.object(windows, "_disable_hibernation", return_value=CleanResult("other")))
            keys = list(RAMMAP_FLAGS)
            keys.insert(1, "disable_hibernation")
            results = cleaners.run_selected(keys)
            launch.assert_called_once()
            other.assert_called_once_with(True)
            rammap_results = [result for result in results if result.name != "other"]
            self.assertTrue(all(result.errors and not result.message and result.cancelled for result in rammap_results))
            # A new selection can request authorization again.
            cleaners.run_selected(["rammap_priority0_standby"])
            self.assertEqual(launch.call_count, 2)

    def test_ordinary_failure_and_timeout_continue_later_rammap_items(self):
        for error in (OSError("signature failed"), subprocess.TimeoutExpired("RAMMap", 120)):
            with self.subTest(error=error), ExitStack() as stack:
                stack.enter_context(patch.object(windows, "find_rammap", return_value=Path("RAMMap.exe")))
                stack.enter_context(patch.object(windows, "is_admin", return_value=False))
                launch = stack.enter_context(patch.object(windows, "run_elevated_rammap", side_effect=[
                    error, subprocess.CompletedProcess([], 0),
                ]))
                results = cleaners.run_selected(["rammap_working_sets", "rammap_standby_list"])
                self.assertEqual(launch.call_count, 2)
                self.assertTrue(results[0].errors)
                self.assertFalse(results[0].cancelled)
                self.assertFalse(results[1].errors)
                self.assertEqual(results[1].message, "RAMMap -Et 已完成")

    def test_admin_and_elevated_nonzero_exit_continue_later_items(self):
        for admin in (False, True):
            with self.subTest(admin=admin), ExitStack() as stack:
                stack.enter_context(patch.object(windows, "find_rammap", return_value=Path("RAMMap.exe")))
                stack.enter_context(patch.object(windows, "is_admin", return_value=admin))
                route = "_run_on_hidden_desktop" if admin else "run_elevated_rammap"
                launch = stack.enter_context(patch.object(windows, route, side_effect=[
                    subprocess.CompletedProcess([], 7), subprocess.CompletedProcess([], 0),
                ]))
                results = cleaners.run_selected(["rammap_working_sets", "rammap_priority0_standby"])
                self.assertEqual(launch.call_count, 2)
                self.assertEqual(results[0].errors, ["RAMMap 退出代码 7"])
                self.assertFalse(results[0].cancelled)
                self.assertEqual(results[1].message, "RAMMap -E0 已完成")
                self.assertFalse(results[1].errors)

    def test_nonzero_exit_is_reported_as_failure(self):
        with patch.object(windows, "find_rammap", return_value=Path("RAMMap.exe")), \
             patch.object(windows, "is_admin", return_value=False), \
             patch.object(windows, "run_elevated_rammap", return_value=subprocess.CompletedProcess([], 7)):
            result = cleaners.clean_cleaner("rammap_standby_list")
            self.assertEqual(result.errors, ["RAMMap 退出代码 7"])
            self.assertFalse(result.message)
            self.assertFalse(result.cancelled)


class NativeElevationTests(unittest.TestCase):
    def setUp(self):
        self.kernel = MagicMock()
        self.shell = MagicMock()
        self.ole = MagicMock()
        self.kernel.CreateFileW.return_value = 31
        self.kernel.WaitForSingleObject.return_value = 0
        self.kernel.GetExitCodeProcess.side_effect = self.exit_code
        self.kernel.TerminateProcess.return_value = True
        self.ole.CoInitializeEx.return_value = 0
        self.shell.ShellExecuteExW.side_effect = self.launch
        self.handled = None
        self.code = 0
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(rammap_elevation.ctypes, "WinDLL", side_effect=[self.kernel, self.shell, self.ole]))
        self.verify = stack.enter_context(patch.object(rammap_elevation, "_verify_rammap"))

    def launch(self, reference):
        self.handled = ctypes.cast(reference, ctypes.POINTER(rammap_elevation.SHELLEXECUTEINFOW)).contents
        self.handled.hProcess = 91
        return True

    def exit_code(self, _handle, code):
        ctypes.cast(code, ctypes.POINTER(wintypes.DWORD)).contents.value = self.code
        return True

    def test_exact_command_visibility_real_exit_and_balanced_resources(self):
        self.code = 9
        result = rammap_elevation.run_elevated_rammap(Path("C:/App/tools/RAMMap.exe"), "-Ew", True)
        self.assertEqual(result.returncode, 9)
        self.assertEqual(self.handled.lpVerb, "runas")
        self.assertEqual(self.handled.lpParameters, "-Ew")
        self.assertEqual(self.handled.lpFile, str(Path("C:/App/tools/RAMMap.exe")))
        self.assertEqual(self.handled.nShow, 0)
        self.assertEqual(self.handled.fMask & (0x40 | 0x100), 0x40 | 0x100)
        self.kernel.CreateFileW.assert_called_once_with(str(Path("C:/App/tools/RAMMap.exe")), 0x80000000, 1, None, 3, 0, None)
        self.assertEqual([call.args[0] for call in self.kernel.CloseHandle.call_args_list], [91, 31])
        self.ole.CoUninitialize.assert_called_once()

    def test_visible_alternate_and_existing_com_apartment(self):
        self.ole.CoInitializeEx.return_value = -2147417850
        rammap_elevation.run_elevated_rammap(Path("C:/App/tools/RAMMap64.exe"), "-E0", False)
        self.assertEqual(self.handled.nShow, 1)
        self.ole.CoUninitialize.assert_not_called()

    def test_signature_failure_does_not_elevate(self):
        self.verify.side_effect = OSError("identity failed")
        with self.assertRaisesRegex(OSError, "identity failed"):
            rammap_elevation.run_elevated_rammap(Path("RAMMap.exe"), "-Ew", True)
        self.shell.ShellExecuteExW.assert_not_called()
        self.ole.CoInitializeEx.assert_not_called()
        self.kernel.CloseHandle.assert_called_once_with(31)

    def test_denied_shell_never_reports_success(self):
        self.shell.ShellExecuteExW.side_effect = None
        self.shell.ShellExecuteExW.return_value = False
        with patch.object(rammap_elevation.ctypes, "get_last_error", return_value=1223):
            with self.assertRaises(OSError) as caught:
                rammap_elevation.run_elevated_rammap(Path("RAMMap.exe"), "-Ew", True)
        self.assertEqual(caught.exception.winerror, 1223)
        self.kernel.CloseHandle.assert_called_once_with(31)
        self.ole.CoUninitialize.assert_called_once()

    def test_failed_wait_or_exit_query_never_reports_success(self):
        self.kernel.WaitForSingleObject.return_value = 0xFFFFFFFF
        with patch.object(rammap_elevation.ctypes, "get_last_error", return_value=5):
            with self.assertRaises(OSError):
                rammap_elevation.run_elevated_rammap(Path("RAMMap.exe"), "-Ew", True)
        self.kernel.GetExitCodeProcess.assert_not_called()
        self.assertEqual([call.args[0] for call in self.kernel.CloseHandle.call_args_list], [91, 31])

    def test_timeout_terminates_launched_process_and_closes_handles(self):
        self.kernel.WaitForSingleObject.side_effect = [0x102, 0]
        with self.assertRaises(subprocess.TimeoutExpired):
            rammap_elevation.run_elevated_rammap(Path("RAMMap.exe"), "-Ew", True)
        self.kernel.TerminateProcess.assert_called_once_with(91, 1)
        self.assertEqual([call.args[0] for call in self.kernel.CloseHandle.call_args_list], [91, 31])

    def test_timeout_with_termination_denied_is_reported_and_handles_close(self):
        self.kernel.WaitForSingleObject.return_value = 0x102
        self.kernel.TerminateProcess.return_value = False
        with self.assertRaisesRegex(OSError, "未允许终止"):
            rammap_elevation.run_elevated_rammap(Path("RAMMap.exe"), "-Ew", True)
        self.assertEqual([call.args[0] for call in self.kernel.CloseHandle.call_args_list], [91, 31])

    def test_unsupported_file_or_flag_cannot_launch(self):
        for executable, flag in ((Path("other.exe"), "-Ew"), (Path("RAMMap.exe"), "-Ew -Et")):
            with self.subTest(executable=executable, flag=flag), self.assertRaises((OSError, ValueError)):
                rammap_elevation.run_elevated_rammap(executable, flag, True)
        self.shell.ShellExecuteExW.assert_not_called()


class RamMapIdentityTests(unittest.TestCase):
    def test_fixed_powershell_and_literal_path_data(self):
        kernel = MagicMock()
        def system_directory(buffer, _size):
            buffer.value = r"C:\Windows\System32"
            return len(buffer.value)
        kernel.GetSystemDirectoryW.side_effect = system_directory
        path = Path("C:/App/$([untrusted])/RAMMap.exe")
        with patch.object(rammap_elevation.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
            rammap_elevation._verify_rammap(path, kernel)
        command = run.call_args.args[0]
        self.assertEqual(command[0], str(Path(r"C:\Windows\System32") / "WindowsPowerShell/v1.0/powershell.exe"))
        self.assertIn("-NoProfile", command)
        self.assertIn("-NonInteractive", command)
        self.assertEqual(command[-2], "-Command")
        script = command[-1]
        self.assertNotIn(str(path), script)
        self.assertIn("Get-AuthenticodeSignature -LiteralPath", script)
        self.assertIn("CN=Microsoft Corporation", script)
        self.assertIn("OriginalFilename", script)
        self.assertTrue(script.startswith("$ErrorActionPreference"))
        self.assertEqual(run.call_args.kwargs["env"]["AUTOCLEAN_RAMMAP_VERIFY"], str(path))
        self.assertEqual(run.call_args.kwargs["env"]["PSMODULEPATH"], str(Path(command[0]).parent / "Modules"))

    def test_invalid_signature_is_rejected(self):
        kernel = MagicMock()
        kernel.GetSystemDirectoryW.return_value = 1
        with patch.object(rammap_elevation.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)):
            with self.assertRaisesRegex(OSError, "身份校验失败"):
                rammap_elevation._verify_rammap(Path("RAMMap.exe"), kernel)


if __name__ == "__main__":
    unittest.main()
