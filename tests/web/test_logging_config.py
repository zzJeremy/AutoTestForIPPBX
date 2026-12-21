"""应用日志配置：文件轮转与 journald/stderr 输出并存。"""

import io
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import main

pytestmark = pytest.mark.unit


@pytest.fixture
def isolated_root_logging():
    root = logging.getLogger()
    original_handlers = list(root.handlers)
    original_level = root.level
    journald_stream = io.StringIO()
    journald_handler = logging.StreamHandler(journald_stream)
    root.addHandler(journald_handler)
    root.setLevel(logging.INFO)

    yield root, journald_handler, journald_stream

    for handler in list(root.handlers):
        if handler not in original_handlers:
            root.removeHandler(handler)
            handler.close()
    root.setLevel(original_level)


def _file_handlers(root, path):
    resolved = path.resolve()
    return [
        handler
        for handler in root.handlers
        if getattr(handler, "_ippbx_rotating_app_log", False)
        and Path(handler.baseFilename).resolve() == resolved
    ]


def test_configures_bounded_rotating_file_handler_and_keeps_journald_output(
    tmp_path, monkeypatch, isolated_root_logging
):
    root, journald_handler, journald_stream = isolated_root_logging
    runtime_settings = SimpleNamespace(debug=False, data_dir=str(tmp_path))
    monkeypatch.setattr(main, "settings", runtime_settings)
    log_path = tmp_path / "logs" / "app.log"

    main.configure_logging(runtime_settings)
    logging.getLogger("app.logging-config-test").info("written-to-both-outputs")
    for handler in root.handlers:
        handler.flush()

    handlers = _file_handlers(root, log_path)
    assert len(handlers) == 1
    handler = handlers[0]
    assert isinstance(handler, logging.handlers.RotatingFileHandler)
    assert handler.maxBytes == main.LOG_MAX_BYTES > 0
    assert handler.backupCount == main.LOG_BACKUP_COUNT > 0
    assert handler.encoding == "utf-8"
    assert journald_handler in root.handlers
    assert "written-to-both-outputs" in journald_stream.getvalue()
    assert "written-to-both-outputs" in log_path.read_text(encoding="utf-8")


def test_file_logging_configuration_is_idempotent(tmp_path, isolated_root_logging):
    root, _, _ = isolated_root_logging
    runtime_settings = SimpleNamespace(debug=False, data_dir=str(tmp_path))
    log_path = tmp_path / "logs" / "app.log"

    main.configure_logging(runtime_settings)
    main.configure_logging(runtime_settings)

    assert len(_file_handlers(root, log_path)) == 1


def test_rotating_handler_rotates_and_bounds_backup_files(tmp_path, isolated_root_logging):
    root, _, _ = isolated_root_logging
    runtime_settings = SimpleNamespace(debug=False, data_dir=str(tmp_path))
    main.configure_logging(runtime_settings)
    handler = _file_handlers(root, tmp_path / "logs" / "app.log")[0]
    handler.maxBytes = 180
    handler.backupCount = 2
    test_logger = logging.Logger("rotation-config-test", level=logging.INFO)
    test_logger.propagate = False
    test_logger.addHandler(handler)

    for index in range(20):
        test_logger.info("rotation-entry-%02d-%s", index, "x" * 80)
    handler.flush()

    log_dir = tmp_path / "logs"
    assert (log_dir / "app.log").is_file()
    assert (log_dir / "app.log.1").is_file()
    assert (log_dir / "app.log.2").is_file()
    assert not (log_dir / "app.log.3").exists()
