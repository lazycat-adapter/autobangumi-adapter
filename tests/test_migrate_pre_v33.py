"""Unit tests for content/migrate_pre_v33.py."""

from contextlib import closing
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "content" / "migrate_pre_v33.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("migrate_pre_v33", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _create_db(path: Path, tables: list[str], schema_version: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        for table in tables:
            conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, name TEXT)")
        if "bangumi" in tables:
            conn.execute("INSERT INTO bangumi (id, name) VALUES (1, 'Test Anime')")
        if schema_version is not None:
            conn.execute("CREATE TABLE schema_version (id INTEGER PRIMARY KEY, version INTEGER)")
            conn.execute("INSERT INTO schema_version (id, version) VALUES (1, ?)", (schema_version,))
        conn.commit()


def _sample_v31_config() -> dict:
    return {
        "program": {
            "sleep_time": 1200,
            "times": 90,
            "data_version": 4,
            "webui_port": 7892,
        },
        "downloader": {
            "type": "qbittorrent",
            "host": "http://qb:8080",
            "username": "admin",
            "password": "********",
            "path": "/downloads/Bangumi",
            "ssl": False,
        },
        "rss_parser": {
            "enable": True,
            "filter": ["720"],
            "language": "zh",
            "type": "mikan",
            "custom_url": "https://example.com",
            "token": "old-token",
            "enable_tmdb": True,
        },
        "bangumi_manage": {
            "enable": True,
            "rename_method": "pn",
        },
        "notification": {
            "enable": True,
            "type": "bark",
            "token": "bark-test-key",
            "chat_id": "",
        },
        "experimental_openai": {
            "enable": True,
            "api_key": "sk-test-migrate",
            "api_base": "https://api.openai.com/v1",
            "model": "gpt-4o-mini",
        },
    }


class MigratePreV33Test(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_module()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config_dir = self.root / "config"
        self.data_dir = self.root / "data"
        self.config_dir.mkdir(parents=True)
        self.data_dir.mkdir(parents=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_direct_v31_migration(self) -> None:
        _create_db(self.data_dir / "data.db", ["bangumi", "rssitem", "torrent", "user"])
        (self.config_dir / "version.info").write_text("3.1.19\n", encoding="utf-8")
        (self.config_dir / "config.json").write_text(
            json.dumps(_sample_v31_config(), indent=2), encoding="utf-8"
        )

        migrated = self.mod.migrate(self.config_dir, self.data_dir)
        self.assertTrue(migrated)

        # Backups created
        self.assertTrue((self.data_dir / "data.db.pre_v33.bak").is_file())
        self.assertTrue((self.config_dir / "version.info.pre_v33.bak").is_file())
        self.assertTrue((self.config_dir / "config.json.pre_v33.bak").is_file())

        # version.info advanced
        self.assertEqual(
            (self.config_dir / "version.info").read_text(encoding="utf-8"),
            "3.1.19\n3.3.7\n",
        )

        # Config migrated cleanly
        cfg = json.loads((self.config_dir / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["program"]["rss_time"], 1200)
        self.assertEqual(cfg["program"]["rename_time"], 90)
        self.assertNotIn("sleep_time", cfg["program"])
        self.assertNotIn("times", cfg["program"])
        self.assertNotIn("data_version", cfg["program"])

        for dep in ("type", "custom_url", "token", "enable_tmdb"):
            self.assertNotIn(dep, cfg["rss_parser"])

        self.assertNotIn("experimental_openai", cfg)
        self.assertEqual(
            cfg["llm"],
            {
                "enable": True,
                "provider": "openai",
                "api_key": "sk-test-migrate",
                "model": "gpt-4o-mini",
                "base_url": "",
                "mode": "primary",
            },
        )

        self.assertEqual(
            cfg["notification"]["providers"],
            [
                {
                    "type": "bark",
                    "enabled": True,
                    "token": "bark-test-key",
                    "chat_id": "",
                }
            ],
        )
        self.assertNotIn("type", cfg["notification"])
        self.assertNotIn("token", cfg["notification"])
        self.assertNotIn("chat_id", cfg["notification"])

        # Mask sentinel scrubbed
        self.assertEqual(cfg["downloader"]["password"], "")

        # Backup preserves original 3.1.19 values
        bak = json.loads(
            (self.config_dir / "config.json.pre_v33.bak").read_text(encoding="utf-8")
        )
        self.assertEqual(bak["program"]["sleep_time"], 1200)

        # Re-running is a no-op
        self.assertFalse(self.mod.migrate(self.config_dir, self.data_dir))
        self.assertEqual(
            (self.config_dir / "version.info").read_text(encoding="utf-8"),
            "3.1.19\n3.3.7\n",
        )

    def test_recovery_after_failed_v4_boot(self) -> None:
        _create_db(self.data_dir / "data.db", ["bangumi", "rssitem", "torrent", "user"])
        (self.config_dir / "version.info").write_text("3.1.19\n", encoding="utf-8")
        # Simulate config.json already overwritten to 4.0 format (lost legacy notif/openai)
        rewritten_v4 = {
            "program": {"rss_time": 900, "rename_time": 60, "webui_port": 7892},
            "notification": {"enable": True, "providers": []},
            "plugins": {"slots": {"downloader": "default"}, "instances": []},
        }
        original_v31 = _sample_v31_config()
        (self.config_dir / "config.json").write_text(
            json.dumps(rewritten_v4, indent=2), encoding="utf-8"
        )
        (self.config_dir / "config.json.v3.bak").write_text(
            json.dumps(original_v31, indent=2), encoding="utf-8"
        )

        migrated = self.mod.migrate(self.config_dir, self.data_dir)
        self.assertTrue(migrated)

        # config.json.v3.bak left untouched
        self.assertEqual(
            json.loads((self.config_dir / "config.json.v3.bak").read_text(encoding="utf-8")),
            original_v31,
        )
        # Recovered legacy notification & llm & program.rss_time from backup
        cfg = json.loads((self.config_dir / "config.json").read_text(encoding="utf-8"))
        self.assertIn("downloader", cfg)
        self.assertEqual(cfg["program"]["rss_time"], 1200)
        self.assertEqual(cfg["notification"]["providers"][0]["token"], "bark-test-key")
        self.assertEqual(cfg["llm"]["api_key"], "sk-test-migrate")
        self.assertEqual(
            (self.config_dir / "version.info").read_text(encoding="utf-8"),
            "3.1.19\n3.3.7\n",
        )

    def test_skip_when_version_v4_info_exists(self) -> None:
        _create_db(self.data_dir / "data.db", ["bangumi", "rssitem"])
        (self.config_dir / "version.info").write_text("3.1.19\n", encoding="utf-8")
        (self.config_dir / "version_v4.info").write_text("4.0.2\n", encoding="utf-8")
        self.assertFalse(self.mod.migrate(self.config_dir, self.data_dir))
        self.assertEqual(
            (self.config_dir / "version.info").read_text(encoding="utf-8"),
            "3.1.19\n",
        )

    def test_skip_when_version_is_already_33(self) -> None:
        _create_db(self.data_dir / "data.db", ["bangumi", "rssitem"])
        (self.config_dir / "version.info").write_text("3.3.7\n", encoding="utf-8")
        self.assertFalse(self.mod.migrate(self.config_dir, self.data_dir))
        self.assertFalse((self.data_dir / "data.db.pre_v33.bak").exists())

    def test_skip_fresh_install_without_db(self) -> None:
        (self.config_dir / "version.info").write_text("3.1.19\n", encoding="utf-8")
        self.assertFalse(self.mod.migrate(self.config_dir, self.data_dir))
        self.assertEqual(
            (self.config_dir / "version.info").read_text(encoding="utf-8"),
            "3.1.19\n",
        )

    def test_skip_legacy_v2_data_json(self) -> None:
        _create_db(self.data_dir / "data.db", ["bangumi", "rssitem"])
        (self.data_dir / "data.json").write_text("{}", encoding="utf-8")
        (self.config_dir / "version.info").write_text("3.1.19\n", encoding="utf-8")
        self.assertFalse(self.mod.migrate(self.config_dir, self.data_dir))
        self.assertEqual(
            (self.config_dir / "version.info").read_text(encoding="utf-8"),
            "3.1.19\n",
        )

    def test_skip_v30_db_without_rssitem(self) -> None:
        _create_db(self.data_dir / "data.db", ["bangumi", "torrent", "user"])
        (self.config_dir / "version.info").write_text("3.1.0\n", encoding="utf-8")
        self.assertFalse(self.mod.migrate(self.config_dir, self.data_dir))
        self.assertEqual(
            (self.config_dir / "version.info").read_text(encoding="utf-8"),
            "3.1.0\n",
        )

    def test_skip_already_migrated_v4_schema(self) -> None:
        _create_db(self.data_dir / "data.db", ["bangumi", "rssitem"], schema_version=28)
        (self.config_dir / "version.info").write_text("3.1.19\n", encoding="utf-8")
        self.assertFalse(self.mod.migrate(self.config_dir, self.data_dir))
        self.assertEqual(
            (self.config_dir / "version.info").read_text(encoding="utf-8"),
            "3.1.19\n",
        )

    def test_migrates_v32_and_preserves_existing_llm_and_normalizes_openai_url(self) -> None:
        _create_db(self.data_dir / "data.db", ["bangumi", "rssitem"])
        (self.config_dir / "version.info").write_text("3.2.8\n", encoding="utf-8")
        cfg = {
            "program": {"sleep_time": 100, "rss_time": 600},
            "llm": {"enable": True, "provider": "openai", "api_key": "sk-new"},
            "experimental_openai": {"enable": True, "api_key": "sk-old"},
        }
        (self.config_dir / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

        self.assertTrue(self.mod.migrate(self.config_dir, self.data_dir))
        out = json.loads((self.config_dir / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(out["program"]["rss_time"], 600)
        self.assertNotIn("sleep_time", out["program"])
        self.assertEqual(out["llm"]["api_key"], "sk-new")
        self.assertNotIn("experimental_openai", out)

    def test_migrates_config_when_v31_never_restarted_without_version_info(self) -> None:
        _create_db(self.data_dir / "data.db", ["bangumi", "rssitem", "torrent", "user"])
        # No config/version.info (matches fresh v3.1.19 before first restart)
        (self.config_dir / "config.json").write_text(
            json.dumps(_sample_v31_config(), indent=2), encoding="utf-8"
        )

        self.assertTrue(self.mod.migrate(self.config_dir, self.data_dir))
        self.assertFalse((self.config_dir / "version.info").exists())
        self.assertTrue((self.config_dir / "config.json.pre_v33.bak").is_file())
        cfg = json.loads((self.config_dir / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["program"]["rss_time"], 1200)
        self.assertEqual(cfg["notification"]["providers"][0]["token"], "bark-test-key")
        self.assertEqual(cfg["llm"]["api_key"], "sk-test-migrate")
        self.assertNotIn("experimental_openai", cfg)
        # Re-running after changes already applied is a no-op
        self.assertFalse(self.mod.migrate(self.config_dir, self.data_dir))


if __name__ == "__main__":
    unittest.main()
