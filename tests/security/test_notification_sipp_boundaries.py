"""0B.2 回归测试：邮件附件/收件人与 SIPp 参数边界。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api import notification_api, test_api
from app.services import email_sender

WHITELIST_ENV = "IPPBX_NOTIFICATION_RECIPIENT_WHITELIST"


def _patch_email_settings(monkeypatch, tmp_path):
    settings = SimpleNamespace(
        report_dir=str(tmp_path),
        smtp_host="smtp.example.com",
        smtp_port=587,
        smtp_user="noreply@example.com",
        smtp_password="secret",
    )
    monkeypatch.setattr(email_sender, "get_settings", lambda: settings)
    return settings


def _write_report(tmp_path, name="report_1.pdf"):
    report = tmp_path / name
    report.write_bytes(b"report")
    return report


def _email_request(**overrides):
    values = dict(to=["ops@example.com"], subject="subject", body="body")
    values.update(overrides)
    return notification_api.EmailRequest(**values)


# ---------------------------------------------------------------------------
# 邮件附件：只能通过 report_id 引用 report_dir 下的文件
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "identifier",
    ["../secret.txt", "../../etc/passwd", "/etc/passwd", "sub/../../secret.txt"],
)
def test_report_attachment_traversal_rejected(monkeypatch, tmp_path, identifier):
    _patch_email_settings(monkeypatch, tmp_path)

    with pytest.raises(ValueError):
        email_sender.resolve_report_attachments([identifier])


def test_report_attachment_symlink_escape_rejected(monkeypatch, tmp_path):
    _patch_email_settings(monkeypatch, tmp_path)
    outside = tmp_path.parent / "outside_report.pdf"
    outside.write_bytes(b"outside")
    link = tmp_path / "link.pdf"
    link.symlink_to(outside)

    with pytest.raises(ValueError):
        email_sender.resolve_report_attachments(["link.pdf"])


async def test_notification_api_rejects_path_attachment(monkeypatch, tmp_path):
    _patch_email_settings(monkeypatch, tmp_path)
    monkeypatch.setenv(WHITELIST_ENV, "example.com")

    with pytest.raises(HTTPException) as exc:
        await notification_api.send_email_api(_email_request(attachments=["../../etc/passwd"]))

    assert exc.value.status_code == 400


async def test_notification_api_accepts_report_id(monkeypatch, tmp_path):
    _patch_email_settings(monkeypatch, tmp_path)
    monkeypatch.setenv(WHITELIST_ENV, "example.com")
    _write_report(tmp_path)
    send = AsyncMock(return_value=None)
    monkeypatch.setattr(email_sender.aiosmtplib, "send", send)

    response = await notification_api.send_email_api(_email_request(report_ids=["report_1.pdf"]))

    assert response.success is True
    sent_message = send.await_args.args[0]
    attachments = [
        part for part in sent_message.walk()
        if part.get_filename() == "report_1.pdf"
    ]
    assert len(attachments) == 1


# ---------------------------------------------------------------------------
# 收件人白名单：配置后 fail closed
# ---------------------------------------------------------------------------

def test_recipient_whitelist_rejects_disallowed_address(monkeypatch):
    monkeypatch.setenv(WHITELIST_ENV, "example.com,ops@corp.test")

    with pytest.raises(ValueError, match="not allowed"):
        email_sender.validate_recipients(["attacker@evil.test"])


def test_recipient_whitelist_allows_domain_and_exact_address(monkeypatch):
    monkeypatch.setenv(WHITELIST_ENV, "example.com,ops@corp.test")

    recipients = email_sender.validate_recipients(["a@example.com", "ops@corp.test"])

    assert recipients == ["a@example.com", "ops@corp.test"]


def test_recipient_whitelist_unset_allows_valid_address(monkeypatch):
    monkeypatch.delenv(WHITELIST_ENV, raising=False)

    assert email_sender.validate_recipients(["anyone@anywhere.test"]) == ["anyone@anywhere.test"]


async def test_notification_api_rejects_disallowed_recipient(monkeypatch, tmp_path):
    _patch_email_settings(monkeypatch, tmp_path)
    monkeypatch.setenv(WHITELIST_ENV, "example.com")
    _write_report(tmp_path)

    with pytest.raises(HTTPException) as exc:
        await notification_api.send_email_api(
            _email_request(to=["attacker@evil.test"], report_ids=["report_1.pdf"])
        )

    assert exc.value.status_code == 400


# ---------------------------------------------------------------------------
# SIPp：场景路径、目标地址与 extra_args
# ---------------------------------------------------------------------------

@pytest.fixture
def sipp_runner(monkeypatch, tmp_path):
    from app.protocol import sipp_runner as runner_module

    settings = SimpleNamespace(data_dir=str(tmp_path))
    monkeypatch.setattr(runner_module, "get_settings", lambda: settings)
    scenario_dir = tmp_path / "scenarios"
    scenario_dir.mkdir()
    (scenario_dir / "valid.xml").write_text("<scenario/>", encoding="utf-8")
    return runner_module.SippRunner(), tmp_path, scenario_dir


def _build(runner, scenario_file, extra_args=None, target_ip="198.51.100.45", target_port=5060):
    scenario = MagicMock()
    scenario.scenario_id = "s1"
    scenario.name = "s1"
    scenario.scenario_file = scenario_file
    scenario.parameters = {}
    return runner._build_command(
        scenario=scenario,
        target_ip=target_ip,
        target_port=target_port,
        local_ip=None,
        local_port=0,
        timeout=60,
        max_calls=1,
        call_rate=1,
        rate_period=1000,
        log_dir="/tmp",
        extra_args=extra_args,
    )


def test_sipp_valid_scenario_path_is_preserved(sipp_runner):
    runner, _tmp_path, scenario_dir = sipp_runner

    cmd = _build(runner, "valid.xml")

    assert str(scenario_dir / "valid.xml") in cmd


@pytest.mark.parametrize("scenario_file", ["../../etc/passwd", "/etc/passwd", "..%2f..%2fetc%2fpasswd"])
def test_sipp_scenario_path_traversal_rejected(sipp_runner, scenario_file):
    runner, _tmp_path, _scenario_dir = sipp_runner

    with pytest.raises((ValueError, FileNotFoundError)):
        _build(runner, scenario_file)


def test_sipp_scenario_symlink_escape_rejected(sipp_runner):
    runner, tmp_path, scenario_dir = sipp_runner
    outside = tmp_path / "outside.xml"
    outside.write_text("<scenario/>", encoding="utf-8")
    (scenario_dir / "link.xml").symlink_to(outside)

    with pytest.raises(ValueError, match="allowed scenario directory"):
        _build(runner, "link.xml")


@pytest.mark.parametrize("target_ip", ["not-an-ip", "198.51.100.45; rm -rf /", "198.51.100.45 5060"])
def test_sipp_target_ip_validated(sipp_runner, target_ip):
    runner, _tmp_path, _scenario_dir = sipp_runner

    with pytest.raises(ValueError, match="target_ip"):
        _build(runner, "valid.xml", target_ip=target_ip)


@pytest.mark.parametrize("target_port", [0, 70000, -1])
def test_sipp_target_port_validated(sipp_runner, target_port):
    runner, _tmp_path, _scenario_dir = sipp_runner

    with pytest.raises(ValueError, match="target_port"):
        _build(runner, "valid.xml", target_port=target_port)


def test_sipp_extra_args_rejected(sipp_runner):
    runner, _tmp_path, _scenario_dir = sipp_runner

    with pytest.raises(ValueError, match="extra_args"):
        _build(runner, "valid.xml", extra_args=["-d", "/tmp"])


def test_sipp_request_model_forbids_extra_args_field():
    with pytest.raises(ValidationError):
        test_api.SippScenarioRequest(
            scenario_id="s1",
            scenario_file="valid.xml",
            target_ip="198.51.100.45",
            extra_args=["-d", "/tmp"],
        )


async def test_sipp_api_invalid_target_returns_400(monkeypatch, sipp_runner):
    _runner, _tmp_path, _scenario_dir = sipp_runner
    monkeypatch.setattr(test_api, "_ready_sipp_plugin", AsyncMock(return_value=MagicMock()))
    request = test_api.SippScenarioRequest(
        scenario_id="s1",
        scenario_file="valid.xml",
        target_ip="not-an-ip",
    )

    with pytest.raises(HTTPException) as exc:
        await test_api.run_sipp_scenario(request, MagicMock())

    assert exc.value.status_code == 400
