#!/usr/bin/env python3
"""Idempotent pre-3.3 -> 3.3.7 migration bridge for AutoBangumi.

LazyCat App Store skipped 3.2.x and 3.3.x (jumping 3.1.19 -> 4.0.0 -> 4.0.3).
AutoBangumi 4.0.x refuses to start on pre-3.3 data (UnsupportedUpgradeError)
and dropped 3.1.x -> 3.3.x config migrations while retaining DB migrations
v1..v28.

This script runs before AutoBangumi starts. When it detects a 3.1.x or 3.2.x
installation that has not yet booted 4.x, it:
  1. Backs up data.db, version.info, and config.json (without overwriting).
  2. Self-heals if a previous 4.0.x boot already rewrote config.json and left
     the original config in config.json.v3.bak.
  3. Applies the 3.1.x/3.2.x -> 3.3.7 config field migrations.
  4. Appends 3.3.7 to config/version.info so AutoBangumi 4.0.x proceeds with
     its native config v3->v4 migration, database backup, and DB v1->v28
     migrations.
"""

from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
from typing import Any

TARGET_BRIDGE_VERSION = "3.3.7"
V3_MAX_SCHEMA_VERSION = 24
_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)(?:\.(\d+))?")
_MASK_SENTINEL = "********"
_SENSITIVE_KEYS = ("password", "api_key", "token", "secret")
_OFFICIAL_OPENAI_URLS = ("https://api.openai.com/v1", "https://api.openai.com/")


def _log(msg: str) -> None:
    print(f"[migrate-pre-v33] {msg}", flush=True)


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def _backup_file_once(src: Path, dst: Path) -> None:
    if not src.exists() or dst.exists():
        return
    tmp = dst.with_name(f"{dst.name}.tmp")
    tmp.unlink(missing_ok=True)
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)
    _log(f"Backed up {src} -> {dst}")


def _backup_sqlite_once(src: Path, dst: Path) -> None:
    if not src.exists() or dst.exists():
        return
    tmp = dst.with_name(f"{dst.name}.tmp")
    tmp.unlink(missing_ok=True)
    with closing(sqlite3.connect(src)) as src_conn:
        with closing(sqlite3.connect(tmp)) as dst_conn:
            src_conn.backup(dst_conn)
    os.replace(tmp, dst)
    _log(f"Backed up SQLite DB {src} -> {dst}")


def _parse_major_minor(text: str) -> tuple[int, int] | None:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    m = _VERSION_RE.match(lines[-1])
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def _inspect_db(db_path: Path) -> tuple[bool, bool, int | None]:
    """Return (has_bangumi, has_rssitem, schema_version)."""
    with closing(sqlite3.connect(db_path)) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        has_bangumi = "bangumi" in tables
        has_rssitem = "rssitem" in tables
        schema_version: int | None = None
        if "schema_version" in tables:
            row = conn.execute(
                "SELECT version FROM schema_version WHERE id = 1"
            ).fetchone()
            if row is not None:
                schema_version = int(row[0])
        return has_bangumi, has_rssitem, schema_version


def _scrub_corrupted_masks(obj: Any) -> int:
    count = 0
    if isinstance(obj, dict):
        for k, v in list(obj.items()):
            if isinstance(v, (dict, list)):
                count += _scrub_corrupted_masks(v)
            elif v == _MASK_SENTINEL and any(s in k.lower() for s in _SENSITIVE_KEYS):
                obj[k] = ""
                count += 1
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                count += _scrub_corrupted_masks(item)
    return count


def _load_json_dict(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _log(f"WARNING: Failed to parse {path}: {exc}")
        return None
    if not isinstance(data, dict):
        _log(f"WARNING: {path} does not contain a JSON object")
        return None
    return data


def _has_legacy_config_markers(cfg: dict[str, Any]) -> bool:
    if "downloader" in cfg:
        return True
    if "experimental_openai" in cfg:
        return True
    notif = cfg.get("notification")
    if isinstance(notif, dict) and notif.get("type"):
        return True
    return False


def _migrate_config_dict(config: dict[str, Any]) -> list[str]:
    """Apply 3.1.x / 3.2.x -> 3.3.7 config migrations in place."""
    changes: list[str] = []

    # 1. program field renames & cleanup
    program = config.get("program")
    if isinstance(program, dict):
        if "sleep_time" in program:
            val = program.pop("sleep_time")
            if "rss_time" not in program:
                program["rss_time"] = val
                changes.append("program.sleep_time->rss_time")
            else:
                changes.append("program.sleep_time(dropped)")
        if "times" in program:
            val = program.pop("times")
            if "rename_time" not in program:
                program["rename_time"] = val
                changes.append("program.times->rename_time")
            else:
                changes.append("program.times(dropped)")
        if "data_version" in program:
            program.pop("data_version", None)
            changes.append("program.data_version(dropped)")

    # 2. rss_parser deprecated keys
    rss_parser = config.get("rss_parser")
    if isinstance(rss_parser, dict):
        for key in ("type", "custom_url", "token", "enable_tmdb"):
            if key in rss_parser:
                rss_parser.pop(key, None)
                changes.append(f"rss_parser.{key}(dropped)")

    # 3. experimental_openai -> llm
    if "experimental_openai" in config:
        openai_conf = config.pop("experimental_openai")
        if isinstance(openai_conf, dict):
            llm_conf = config.get("llm")
            llm_dict = llm_conf if isinstance(llm_conf, dict) else {}
            llm_configured = bool(llm_dict.get("enable") or llm_dict.get("api_key"))
            openai_configured = bool(
                openai_conf.get("enable") or openai_conf.get("api_key")
            )
            if not llm_configured and openai_configured:
                base_url = openai_conf.get(
                    "base_url", openai_conf.get("api_base", "")
                )
                if not isinstance(base_url, str):
                    base_url = ""
                if base_url in _OFFICIAL_OPENAI_URLS:
                    base_url = ""
                config["llm"] = {
                    "enable": bool(openai_conf.get("enable", False)),
                    "provider": "openai",
                    "api_key": openai_conf.get("api_key", ""),
                    "model": openai_conf.get("model") or "gpt-6.1-terra",
                    "base_url": base_url,
                    "mode": "primary",
                }
                changes.append("experimental_openai->llm")
            else:
                changes.append("experimental_openai(dropped)")

    # 4. notification single-channel -> providers[]
    notif = config.get("notification")
    if isinstance(notif, dict):
        legacy_type = notif.get("type")
        providers = notif.get("providers")
        if legacy_type and not providers:
            notif["providers"] = [
                {
                    "type": legacy_type,
                    "enabled": True,
                    "token": notif.get("token") or "",
                    "chat_id": notif.get("chat_id") or "",
                }
            ]
            changes.append("notification.legacy->providers")
        for key in ("type", "token", "chat_id"):
            if key in notif:
                notif.pop(key, None)
                changes.append(f"notification.{key}(dropped)")

    # 5. Scrub corrupted mask sentinels ("********")
    scrubbed = _scrub_corrupted_masks(config)
    if scrubbed:
        changes.append(f"scrub_masks({scrubbed})")

    return changes


def migrate(config_dir: Path, data_dir: Path) -> bool:
    """Run pre-3.3 -> 3.3.7 bridge if applicable. Return True if migrated."""
    version_v4_path = config_dir / "version_v4.info"
    version_path = config_dir / "version.info"
    config_path = config_dir / "config.json"
    config_v3_bak_path = config_dir / "config.json.v3.bak"
    legacy_data_path = data_dir / "data.json"
    db_path = data_dir / "data.db"

    # Gate 1: already booted on 4.x
    if version_v4_path.exists():
        _log("Skip: version_v4.info exists (already on 4.x).")
        return False

    # Gate 2: legacy 2.x data.json — let upstream fail with explicit hint
    if legacy_data_path.exists():
        _log("WARNING: Legacy 2.x data/data.json detected; skipping bridge.")
        return False

    # Gate 3: fresh install (no database yet)
    if not db_path.exists():
        _log("Skip: data/data.db does not exist (fresh install).")
        return False

    # Gate 4: inspect SQLite schema
    has_bangumi, has_rssitem, schema_version = _inspect_db(db_path)
    if not has_rssitem:
        _log(
            "WARNING: Database lacks rssitem table (3.0.x schema); skipping bridge."
        )
        return False
    if not has_bangumi:
        _log("WARNING: Database lacks bangumi table; skipping bridge.")
        return False
    if schema_version is not None and schema_version > V3_MAX_SCHEMA_VERSION:
        _log(
            f"Skip: schema_version={schema_version} (> {V3_MAX_SCHEMA_VERSION}, already 4.x)."
        )
        return False

    # Gate 5: check config/version.info
    if not version_path.exists():
        # Store v3.1.19 (3.1.18) does not create version.info until after its
        # first restart. If schema_version is absent and config.json still has
        # pre-4.0 layout, migrate legacy config fields without creating
        # version.info (4.0.2 allows missing version.info when rssitem exists).
        if schema_version is None and config_path.exists():
            current_cfg = _load_json_dict(config_path)
            if current_cfg is not None and not (
                "plugins" in current_cfg and "downloader" not in current_cfg
            ):
                _backup_file_once(config_path, config_dir / "config.json.pre_v33.bak")
                changes = _migrate_config_dict(current_cfg)
                if changes:
                    _atomic_write_text(
                        config_path,
                        json.dumps(current_cfg, indent=4, ensure_ascii=False) + "\n",
                    )
                    _log(
                        f"Migrated config (missing version.info, no schema_version) "
                        f"-> {config_path} (changes: {', '.join(changes)})."
                    )
                    return True
        _log("Skip: config/version.info does not exist.")
        return False

    version_text = version_path.read_text(encoding="utf-8")
    parsed = _parse_major_minor(version_text)
    if parsed is None:
        _log("Skip: could not parse last line of config/version.info.")
        return False

    major, minor = parsed
    if (major, minor) >= (3, 3):
        _log(f"Skip: version.info already at {major}.{minor}.x (>= 3.3).")
        return False
    if (major, minor) < (3, 1):
        _log(f"WARNING: version.info at {major}.{minor}.x (< 3.1); skipping bridge.")
        return False

    _log(
        f"Detected pre-3.3 installation ({major}.{minor}.x); running bridge to {TARGET_BRIDGE_VERSION}."
    )

    # Backups (never overwrite existing .pre_v33.bak files)
    _backup_sqlite_once(db_path, data_dir / "data.db.pre_v33.bak")
    _backup_file_once(version_path, config_dir / "version.info.pre_v33.bak")
    _backup_file_once(config_path, config_dir / "config.json.pre_v33.bak")

    # Select source config (self-heal if a previous 4.0.x boot already rewrote config.json)
    source_cfg: dict[str, Any] | None = None
    source_label: str | None = None

    current_cfg = _load_json_dict(config_path) if config_path.exists() else None
    if current_cfg is not None:
        is_rewritten_v4 = "plugins" in current_cfg and "downloader" not in current_cfg
        if is_rewritten_v4 and config_v3_bak_path.exists():
            bak_cfg = _load_json_dict(config_v3_bak_path)
            if bak_cfg is not None and _has_legacy_config_markers(bak_cfg):
                source_cfg = bak_cfg
                source_label = str(config_v3_bak_path)
                _log(
                    f"Self-healing: restoring pre-4.0 config from {config_v3_bak_path} "
                    "(leaving backup intact)."
                )
        if source_cfg is None:
            source_cfg = current_cfg
            source_label = str(config_path)
    elif config_v3_bak_path.exists():
        bak_cfg = _load_json_dict(config_v3_bak_path)
        if bak_cfg is not None and _has_legacy_config_markers(bak_cfg):
            source_cfg = bak_cfg
            source_label = str(config_v3_bak_path)
            _log(f"Self-healing: loading missing config.json from {config_v3_bak_path}.")

    if source_cfg is not None:
        changes = _migrate_config_dict(source_cfg)
        _atomic_write_text(
            config_path,
            json.dumps(source_cfg, indent=4, ensure_ascii=False) + "\n",
        )
        _log(
            f"Migrated config from {source_label} -> {config_path} "
            f"(changes: {', '.join(changes) if changes else 'none'})."
        )
    else:
        _log("No config.json found to migrate; advancing version.info only.")

    # Append 3.3.7 to config/version.info so 4.0.x allows startup & native migration
    prefix = version_text
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    _atomic_write_text(version_path, prefix + f"{TARGET_BRIDGE_VERSION}\n")
    _log(f"Updated {version_path} with {TARGET_BRIDGE_VERSION}.")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Idempotent AutoBangumi pre-3.3 -> 3.3.7 migration bridge."
    )
    parser.add_argument(
        "--config-dir",
        type=Path,
        default=Path("/app/config"),
        help="Path to AutoBangumi config directory (default: /app/config)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path("/app/data"),
        help="Path to AutoBangumi data directory (default: /app/data)",
    )
    args = parser.parse_args(argv)
    migrate(args.config_dir, args.data_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
