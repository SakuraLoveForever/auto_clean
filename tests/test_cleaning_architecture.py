from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from autoclean import cleaners
from autoclean.cleaning import app_cache, files, windows
from autoclean.cleaning.catalog import CLEANERS, CLEANERS_BY_KEY, DEFAULT_CLEANER_SELECTION, CleanResult
from autoclean.config import DEFAULT_CONFIG


@contextmanager
def isolated_environment(root):
    """Keep all automatic cache discovery inside a disposable directory."""
    with patch.dict(os.environ, {
        "APPDATA": str(root / "Roaming"),
        "LOCALAPPDATA": str(root / "Local"),
        "USERPROFILE": str(root / "User"),
    }):
        yield


class CatalogTests(unittest.TestCase):
    def test_catalog_preserves_keys_order_and_default_selection(self):
        self.assertEqual([item.key for item in CLEANERS], [
            "user_temp", "windows_temp", "recycle_bin", "thumbnail_cache",
            "recent_items", "cleanmgr_99", "disable_hibernation", "wechat_cache",
            "qq_cache", "rammap_working_sets", "rammap_system_working_sets",
            "rammap_modified_page_list", "rammap_standby_list", "rammap_priority0_standby",
        ])
        self.assertEqual(len(CLEANERS_BY_KEY), len(CLEANERS))
        self.assertEqual(DEFAULT_CONFIG["cleaners"], DEFAULT_CLEANER_SELECTION)
        self.assertIsNot(DEFAULT_CONFIG["cleaners"], DEFAULT_CLEANER_SELECTION)
        self.assertEqual({key for key, value in DEFAULT_CONFIG["cleaners"].items() if value},
                         {"user_temp", "cleanmgr_99", "disable_hibernation"})

    def test_selection_is_validated_before_any_action(self):
        for operation in (cleaners.scan_cleaner, cleaners.clean_cleaner):
            with self.assertRaises(KeyError):
                operation("unknown")
        with patch.object(cleaners, "clean_cleaner") as clean:
            with self.assertRaises(KeyError):
                cleaners.run_selected(["user_temp", "unknown"])
            clean.assert_not_called()

    def test_selected_actions_keep_order_progress_roots_and_window_setting(self):
        keys = ["qq_cache", "user_temp", "rammap_standby_list"]
        roots = {"qq_cache": "custom"}
        progress = Mock()
        results = [CleanResult(key) for key in keys]
        with patch.object(cleaners, "clean_cleaner", side_effect=results) as clean:
            self.assertEqual(cleaners.run_selected(keys, progress, roots, hide_windows=False), results)
        self.assertEqual(clean.call_args_list, [call(key, roots, hide_windows=False) for key in keys])
        self.assertEqual(progress.call_args_list, [
            call(f"正在清理：{CLEANERS_BY_KEY[key].name}") for key in keys
        ])

    def test_every_cleaner_routes_to_exactly_one_adapter(self):
        routes = {
            "recycle_bin": (windows, "_empty_recycle_bin", ()),
            "cleanmgr_99": (windows, "_run_cleanmgr", (False,)),
            "disable_hibernation": (windows, "_disable_hibernation", (False,)),
            "thumbnail_cache": (files, "_clean_thumbnail_cache", ()),
            "recent_items": (windows, "_clean_recent_items", ()),
        }
        with ExitStack() as stack:
            mocks = {}
            for module, name in {value[:2] for value in routes.values()} | {
                (windows, "_run_rammap"), (app_cache, "_clean_app_cache"), (files, "_remove_tree_contents")
            }:
                mocks[module, name] = stack.enter_context(patch.object(module, name, return_value=CleanResult(name)))
            stack.enter_context(patch.object(files, "_paths", return_value={
                "user_temp": (Path("temporary"), 0), "windows_temp": (Path("windows-temp"), 600)
            }))
            roots = {"wechat_cache": "wechat-root", "qq_cache": "qq-root"}
            for definition in CLEANERS:
                with self.subTest(key=definition.key):
                    for mock in mocks.values():
                        mock.reset_mock()
                    cleaners.clean_cleaner(definition.key, roots, hide_windows=False)
                    if definition.kind == "rammap":
                        module, name, args = windows, "_run_rammap", (definition.key, False)
                    elif definition.kind == "app_cache":
                        module, name, args = app_cache, "_clean_app_cache", (definition.key, definition.name, roots[definition.key])
                    elif definition.key in routes:
                        module, name, args = routes[definition.key]
                    else:
                        root, age = files._paths()[definition.key]
                        module, name, args = files, "_remove_tree_contents", (root, definition.name, age)
                    mocks[module, name].assert_called_once_with(*args)
                    self.assertEqual(sum(mock.call_count for mock in mocks.values()), 1)

    def test_scanning_system_items_never_invokes_windows_adapters(self):
        with patch.object(cleaners, "windows") as adapter:
            for definition in CLEANERS:
                if definition.kind in {"system", "command", "rammap"}:
                    result = cleaners.scan_cleaner(definition.key)
                    self.assertEqual(result.message, "系统项无法预估大小")
            self.assertEqual(adapter.mock_calls, [])

    def test_source_rammap_lookup_uses_project_tools(self):
        with patch.object(windows.sys, "frozen", False, create=True):
            result = windows.find_rammap()
        expected = Path(__file__).resolve().parents[1] / "tools"
        available = [expected / name for name in ("RAMMap.exe", "RAMMap64.exe") if (expected / name).is_file()]
        self.assertEqual(result, available[0] if available else None)


class PathProtectionTests(unittest.TestCase):
    def test_scan_and_delete_reject_link_root_before_enumeration(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(files, "_is_reparse_point", return_value=True), patch.object(files.os, "scandir") as scan:
                self.assertEqual(files._path_stats(root), (0, 0, 0))
                result = files._remove_tree_contents(root, "isolated")
                self.assertTrue(result.errors)
                self.assertIn("联接点", result.errors[0])
                scan.assert_not_called()

    def test_scan_delete_and_custom_root_reject_linked_ancestor(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            child = root / "WeChat Files"
            child.mkdir()
            original = files._is_reparse_point
            with patch.object(files, "_is_reparse_point", side_effect=lambda path: path == root or original(path)):
                self.assertFalse(files._is_safe_cleanup_root(child))
                self.assertEqual(files._path_stats(child), (0, 0, 0))
                self.assertTrue(files._remove_tree_contents(child, "isolated").errors)
                self.assertIsNone(app_cache.validate_app_cache_root("wechat_cache", str(child)))

    def test_thumbnail_scan_and_cleanup_share_root_guard(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            candidate = root / "thumbcache_test.db"
            candidate.write_bytes(b"preserve")
            with patch.object(files, "_paths", return_value={"thumbnail_cache": (root, 0)}), patch.object(files, "_is_reparse_point", return_value=True):
                self.assertEqual(files._matching_cache_stats(root), (0, 0, 0))
                self.assertTrue(files._clean_thumbnail_cache().errors)
            self.assertEqual(candidate.read_bytes(), b"preserve")

    def test_thumbnail_link_entry_is_not_counted_or_removed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            candidate = root / "thumbcache_test.db"
            candidate.write_bytes(b"preserve")
            original = files._is_reparse_point
            with patch.object(files, "_paths", return_value={"thumbnail_cache": (root, 0)}), patch.object(files, "_is_reparse_point", side_effect=lambda path: path == candidate or original(path)):
                self.assertEqual(files._matching_cache_stats(root), (0, 0, 1))
                result = files._clean_thumbnail_cache()
                self.assertEqual(result.skipped, 1)
                self.assertIn(str(candidate), result.unprocessed[0])
            self.assertTrue(candidate.exists())

    def test_cache_discovery_does_not_enter_link_directories(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            normal = root / "normal" / "Cache"
            linked = root / "linked"
            normal.mkdir(parents=True)
            (linked / "Cache").mkdir(parents=True)
            original = app_cache._is_reparse_point
            with patch.object(app_cache, "_is_reparse_point", side_effect=lambda path: path == linked or original(path)):
                found = list(app_cache._directories(root, recursive=True))
            self.assertIn(normal, found)
            self.assertNotIn(linked, found)
            self.assertNotIn(linked / "Cache", found)

    def test_unprocessed_detail_limit_is_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for index in range(105):
                (root / f"{index}.tmp").write_bytes(b"new")
            result = files._remove_tree_contents(root, "isolated", min_age_seconds=3600)
            self.assertEqual(result.skipped, 105)
            self.assertEqual(len(result.unprocessed), 100)
            self.assertEqual(result.files, 0)

    @unittest.skipUnless(os.name == "nt", "Windows directory junction integration")
    def test_real_junction_root_ancestor_and_nested_entry_preserve_target(self):
        import _winapi

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "target"
            (target / "Cache").mkdir(parents=True)
            preserved = target / "Cache" / "keep.bin"
            preserved.write_bytes(b"preserve")
            cleanup = root / "cleanup"
            cleanup.mkdir()
            link = cleanup / "WeChat Files"
            _winapi.CreateJunction(str(target), str(link))
            try:
                self.assertEqual(files._path_stats(link), (0, 0, 0))
                self.assertTrue(files._remove_tree_contents(link, "isolated").errors)
                self.assertEqual(files._path_stats(link / "Cache"), (0, 0, 0))
                self.assertTrue(files._remove_tree_contents(link / "Cache", "isolated").errors)
                self.assertIsNone(app_cache.validate_app_cache_root("wechat_cache", str(link)))
                self.assertEqual(list(app_cache._directories(cleanup, recursive=True)), [])
                result = files._remove_tree_contents(cleanup, "isolated")
                self.assertEqual(result.files, 0)
                self.assertEqual(result.skipped, 1)
                self.assertEqual(preserved.read_bytes(), b"preserve")
            finally:
                # Remove only the temporary junction itself, never its target.
                link.rmdir()

    def test_wechat_and_qq_cache_boundaries_preserve_chat_data(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            wechat = root / "WeChat Files"
            qq = root / "QQNT"
            wechat_cache = wechat / "account" / "FileStorage" / "Cache"
            qq_cache = qq / "STemp"
            for path in (wechat_cache, qq_cache):
                path.mkdir(parents=True)
                (path / "cache.bin").write_bytes(b"cache")
            chat_files = [wechat / "account" / "Msg.db", qq / "messages.db"]
            for path in chat_files:
                path.write_bytes(b"chat")
            with isolated_environment(root):
                for key, custom in (("wechat_cache", wechat), ("qq_cache", qq)):
                    result = cleaners.clean_cleaner(key, {key: str(custom)})
                    self.assertEqual(result.files, 1)
            for path in chat_files:
                self.assertEqual(path.read_bytes(), b"chat")


if __name__ == "__main__":
    unittest.main()
