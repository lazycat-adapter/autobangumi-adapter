"""Contract tests for autobangumi-adapter (cloud.lazycat.app.autobangumi)."""

from pathlib import Path
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


class AdapterContractTest(unittest.TestCase):
    def test_required_files_exist(self) -> None:
        required = [
            'package.yml',
            'lzc-manifest.yml',
            'lzc-build.yml',
            'lazycat-action.yml',
            'icon.png',
            'content/run.sh',
            'content/migrate_pre_v33.py',
        ]
        for rel in required:
            self.assertTrue((ROOT / rel).is_file(), f"missing {rel}")

    def test_run_script_is_executable(self) -> None:
        for rel in ('content/run.sh', 'content/migrate_pre_v33.py'):
            mode = (ROOT / rel).stat().st_mode
            self.assertTrue(mode & 0o111, f"{rel} must be executable (mode={oct(mode)})")
        run_sh = (ROOT / 'content/run.sh').read_text(encoding='utf-8')
        self.assertIn('migrate_pre_v33.py', run_sh)

    def test_package_and_action_config(self) -> None:
        pkg = yaml.safe_load((ROOT / "package.yml").read_text(encoding="utf-8"))
        self.assertEqual(pkg.get("package"), 'cloud.lazycat.app.autobangumi')
        self.assertTrue(pkg.get("version"))

        cfg = yaml.safe_load((ROOT / "lazycat-action.yml").read_text(encoding="utf-8"))
        self.assertEqual(cfg.get("version"), 2)
        self.assertEqual(cfg["build"]["compat_check"], "strict")
        self.assertEqual(cfg["images"][0]["service"], 'web')
        self.assertEqual(cfg["images"][0]["delivery"]["mode"], "lazycat")
        self.assertFalse(cfg["stores"]["official"]["create_if_missing"])

    def test_manifest_upgrade_compatibility(self) -> None:
        mf = yaml.safe_load((ROOT / "lzc-manifest.yml").read_text(encoding="utf-8"))
        app = mf.get("application", {})
        self.assertEqual(app.get("subdomain"), 'autobangumi')
        self.assertEqual(bool(app.get("multi_instance", False)), True)
        services = mf.get("services") or {}
        self.assertIn('web', services)
        self.assertEqual(services['web'].get("binds") or [], ['/lzcapp/var/config:/app/config', '/lzcapp/var/data:/app/data'])
        self.assertIn('qb', services)
        self.assertEqual(services['qb'].get("binds") or [], ['/lzcapp/run/mnt/home/autobangumi:/downloads', '/lzcapp/var/qBconfig:/config'])
        self.assertTrue(mf.get("ext_config", {}).get("enable_document_access") is True)
        self.assertEqual(mf["services"]["qb"]["image"], "registry.lazycat.cloud/superng6/qbittorrent:4.6.0.10-1")


if __name__ == "__main__":
    unittest.main()
