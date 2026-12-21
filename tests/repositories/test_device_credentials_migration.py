"""Schema-only regression tests for reversible device credential columns."""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "d5e6f7a8b9c0_add_device_encrypted_credentials.py"
)


def _load_migration():
    assert MIGRATION_PATH.is_file(), "device credential migration is missing"
    spec = importlib.util.spec_from_file_location("device_credentials_migration", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_extends_current_head_without_touching_live_data():
    migration = _load_migration()

    assert migration.revision == "d5e6f7a8b9c0"
    assert migration.down_revision == "b4c5d6e7f8a9"


def test_upgrade_adds_only_nullable_encrypted_columns(monkeypatch):
    migration = _load_migration()
    op = MagicMock()
    monkeypatch.setattr(migration, "op", op)

    migration.upgrade()

    columns = [call.args[1] for call in op.add_column.call_args_list]
    assert [column.name for column in columns] == [
        "sip_password_encrypted",
        "web_password_encrypted",
    ]
    assert all(call.args[0] == "devices" for call in op.add_column.call_args_list)
    assert all(column.type.length == 512 for column in columns)
    assert all(column.nullable is True for column in columns)
    op.execute.assert_not_called()


def test_downgrade_drops_encrypted_columns_in_reverse_order(monkeypatch):
    migration = _load_migration()
    op = MagicMock()
    monkeypatch.setattr(migration, "op", op)

    migration.downgrade()

    assert [call.args[1] for call in op.drop_column.call_args_list] == [
        "web_password_encrypted",
        "sip_password_encrypted",
    ]
    op.execute.assert_not_called()
