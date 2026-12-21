"""Exercise a new user profile with a stub account and temporary files. No login required."""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
APP = PACKAGE / "sync_app"
CENTER = PACKAGE / "scripts" / "center.py"
TOOL = PACKAGE / "scripts" / "assets.py"


@contextmanager
def clean_profile(empty=False):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        media = root / "素材样例"
        media.mkdir()
        data = root / "state"
        if empty:
            data.mkdir()
        cli = root / "updream.exe"
        ff = root / "ffmpeg.exe"
        cli.touch()
        ff.touch()
        before = sys.path[:]
        modules = set(sys.modules)
        env = {"UPDREAM_ASSETS_DATA": str(data)}
        with patch.dict(os.environ, env):
            os.environ.pop("UPDREAM_API_KEY", None)
            os.environ.pop("UPDREAM_ASSETS_HOME", None)
            spec = importlib.util.spec_from_file_location("test_launcher", CENTER)
            launcher = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(launcher)
            import remote
            import storage

            forbidden = AssertionError("Network and actual CLI must not run in this test")
            with (
                patch.object(socket, "create_connection", side_effect=forbidden),
                patch.object(remote.Client, "ask", side_effect=forbidden),
                patch.object(remote.Client, "owner", return_value=storage.digest("fictional account")),
            ):
                try:
                    yield launcher, media, cli, ff, data
                finally:
                    sys.path[:] = before
                    for name in set(sys.modules) - modules:
                        mod = sys.modules.get(name)
                        if getattr(mod, "__file__", None) and Path(
                            mod.__file__
                        ).resolve().is_relative_to(APP):
                            sys.modules.pop(name, None)


def run_json(path, *args):
    p = subprocess.run([sys.executable, "-I", "-B", str(path), *args], timeout=30, capture_output=True)
    if p.stderr:
        raise AssertionError("Unexpected diagnostic output")
    return json.loads(p.stdout)


@unittest.skipUnless(
    os.name == "nt" and sys.version_info >= (3, 13), "Desktop app needs Windows and Python 3.13"
)
class CenterTests(unittest.TestCase):
    def test_first_run_and_offline_skill(self):
        with clean_profile() as (launcher, media, cli, ff, data):
            self.assertEqual(run_json(TOOL, "status")["error"]["code"], "UNCONFIGURED")
            self.assertFalse(data.exists())
            result = launcher.initialize(media, cli, ff)
            self.assertTrue(result["initialized"])
            self.assertFalse(result["files_enabled"] or result["web_editor"])
            self.assertEqual(list(media.iterdir()), [])
            self.assertTrue((data / "创作资产库.html").is_file())
            self.assertTrue((data / "sync_app" / "catalog.sqlite3").is_file())
            settings = json.loads((data / "settings.json").read_text("utf8"))
            self.assertEqual(set(settings), {"library", "cli", "ffmpeg"})
            self.assertEqual(Path(settings["library"]), media)
            before = (data / "sync_app" / "catalog.sqlite3").read_bytes()
            with self.assertRaisesRegex(ValueError, "ALREADY_CONFIGURED"):
                launcher.initialize(media, cli, ff)
            self.assertEqual(run_json(TOOL, "status")["indexed"], 0)
            status = run_json(TOOL, "file-status")
            self.assertEqual((status["enabled"], status["linked"]), (False, 0))
            self.assertEqual(run_json(TOOL, "search", "日落")["total_cards"], 0)
            self.assertEqual(before, (data / "sync_app" / "catalog.sqlite3").read_bytes())
            self.assertFalse((data / "sync_app" / "file-sync.json").exists())
            settings["library"] = str(media.parent / "other")
            (data / "settings.json").write_text(json.dumps(settings), "utf8")
            self.assertEqual(run_json(TOOL, "status")["error"]["code"], "UNSAFE_ROOT")

    def test_first_refresh_generates_library_and_escapes_input(self):
        with clean_profile(empty=True) as (launcher, media, cli, ff, data):
            launcher.initialize(media, cli, ff)
            import engine
            import reconcile
            import storage as st
            from PIL import Image

            class EmptyService:
                def projects(self):
                    return []

                def owner(self):
                    return st.digest("fictional account")

                def inventory(self):
                    return {}, {}

            item = media / "示例图库" / "风景" / "日落.png"
            item.parent.mkdir(parents=True)
            Image.new("RGB", (4, 4), "navy").save(item)
            service = EmptyService()
            result = engine.run(client=service, book=service)
            self.assertEqual(result["stats"]["local"], 1)
            self.assertFalse(result["warnings"])
            self.assertTrue(result["fullLibrary"])
            self.assertFalse(reconcile.inspect_config()["enabled"])
            snapshot = reconcile.read_state()
            self.assertEqual(snapshot["local"][0]["name"], "日落")
            page = st.LIB.read_text("utf8")
            payload = json.loads(page.split('id="libdata">')[1].split("</script>")[0])
            self.assertEqual(payload["libraryRoot"], media.as_posix() + "/")
            self.assertEqual(len(payload["items"]), 1)
            self.assertIn("data:image/jpeg;base64,", page)
            snapshot["local"][0]["name"] = "</script><img src=x>"
            self.assertNotIn("</script><img src=x>", engine.make_html(snapshot, {}))
            self.assertEqual(run_json(TOOL, "search", "日落")["total_cards"], 1)
            self.assertEqual(run_json(TOOL, "sync-mode", "metadata")["enabled"], False)

    def test_unsafe_roots_and_unverified_accounts(self):
        with clean_profile() as (launcher, media, cli, ff, data):
            import location
            import remote
            import storage

            for path in (PACKAGE, data, data.parent, Path("relative")):
                with self.assertRaises(ValueError):
                    location.options(path, cli, ff)
            with self.assertRaises(ValueError):
                location.options(media, media / cli.name, ff)
            with patch.object(remote.Client, "owner", side_effect=storage.Fault("AUTH_INVALID")):
                with self.assertRaises(storage.Fault):
                    launcher.initialize(media, cli, ff)
            self.assertFalse(data.exists())

    def test_download_and_upload_destination_checks(self):
        with clean_profile() as (launcher, media, cli, ff, data):
            import filing
            import media_transfer as transfer
            import storage

            for destination in (
                "https://example.invalid/object?test",
                "http://boss-shjd.biliapi.net/path?test",
                "https://boss-shjd.biliapi.net.example.invalid/path?test",
            ):
                with self.assertRaises(storage.Fault):
                    transfer.allowed(destination, signed=True)
            self.assertEqual(filing.folder_for("示例图库/风景/日落.png"), "示例图库/风景")
            self.assertEqual(filing.folder_for("Updream云端/示例图库/日落.png"), "示例图库")
            self.assertEqual(filing.folder_for("日落.png"), "待整理")
            with self.assertRaises(storage.Fault):
                filing.folder_for("../test.jpg")

    def test_preview_modes_do_not_load_a_local_profile(self):
        with clean_profile() as (launcher, media, cli, ff, data):
            for flag, expected in (("--demo", "DEMO_ONLY"), ("--from-cli", "CLI_READ_ONLY")):
                for args in (("mirror",), ("reconcile",), ("sync-mode", "two-way"), ("file-status",)):
                    self.assertEqual(run_json(TOOL, flag, *args)["error"]["code"], expected)
            self.assertFalse(data.exists())


if __name__ == "__main__":
    unittest.main()
