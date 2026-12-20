"""Out-of-process cron delivery: text chunking and media upload."""

from unittest.mock import MagicMock

import pytest

from harness import FakeResponse, FakeSession, load_plugin, submodule

load_plugin()
helpers = submodule("helpers")


def _pconfig():
    cfg = MagicMock()
    cfg.token = ""
    cfg.extra = {"url": "https://rc.example.com", "token": "pat", "user_id": "bot_uid"}
    return cfg


@pytest.fixture
def uploads_enabled(monkeypatch, tmp_path):
    """The operator's file-upload opt-in, with ``tmp_path`` as the only allowed root."""
    monkeypatch.setenv("ROCKETCHAT_AGENT_WRITE_TOOLS", "true")
    monkeypatch.setenv("ROCKETCHAT_AGENT_FILE_UPLOADS", "true")
    monkeypatch.setenv("ROCKETCHAT_AGENT_FILE_ALLOWED_ROOTS", str(tmp_path))


def _upload_routes(text: bool = True) -> dict:
    routes = {
        "rooms.mediaConfirm": FakeResponse(200, {"success": True, "message": {"_id": "m2", "rid": "GENERAL"}}),
        "rooms.media/": FakeResponse(200, {"success": True, "file": {"_id": "f1"}}),
    }
    if text:
        routes["chat.postMessage"] = FakeResponse(
            200, {"success": True, "message": {"_id": "m1", "rid": "GENERAL"}}
        )
    return routes


def _uploads(session) -> list:
    return [call["url"] for call in session.calls if "rooms.media" in call["url"]]


@pytest.mark.asyncio
async def test_text_then_media_are_delivered(monkeypatch, tmp_path, uploads_enabled):
    report = tmp_path / "report.pdf"
    report.write_bytes(b"%PDF-1.4 fake")
    session = FakeSession({
        "chat.postMessage": FakeResponse(200, {"success": True, "message": {"_id": "m1", "rid": "GENERAL"}}),
        "rooms.mediaConfirm": FakeResponse(200, {"success": True, "message": {"_id": "m2", "rid": "GENERAL"}}),
        "rooms.media/": FakeResponse(200, {"success": True, "file": {"_id": "f1"}}),
    })
    import aiohttp

    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    result = await helpers._standalone_send(_pconfig(), "GENERAL", "Sprint report", media_files=[(str(report), False)])
    assert result == {"success": True, "message_id": "m2", "delivered_files": 1, "media_delivered": True}
    urls = [call["url"] for call in session.calls]
    assert urls == [
        "https://rc.example.com/api/v1/chat.postMessage",
        "https://rc.example.com/api/v1/rooms.media/GENERAL",
        "https://rc.example.com/api/v1/rooms.mediaConfirm/GENERAL/f1",
    ]
    assert "Content-Type" not in session.calls[1]["headers"]


@pytest.mark.asyncio
async def test_media_only_delivery_needs_no_text(monkeypatch, tmp_path, uploads_enabled):
    image = tmp_path / "chart.png"
    image.write_bytes(b"\x89PNG")
    session = FakeSession({
        "rooms.mediaConfirm": FakeResponse(200, {"success": True, "message": {"_id": "m2", "rid": "GENERAL"}}),
        "rooms.media/": FakeResponse(200, {"success": True, "file": {"_id": "f1"}}),
    })
    import aiohttp

    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    result = await helpers._standalone_send(_pconfig(), "GENERAL", "", media_files=[(str(image), False)])
    assert result["success"] is True and result["media_delivered"] is True
    assert not any("chat.postMessage" in call["url"] for call in session.calls)
    assert len(_uploads(session)) == 2


@pytest.mark.asyncio
async def test_bare_path_is_still_accepted(monkeypatch, tmp_path, uploads_enabled):
    image = tmp_path / "chart.png"
    image.write_bytes(b"\x89PNG")
    session = FakeSession(_upload_routes(text=False))
    import aiohttp

    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    result = await helpers._standalone_send(_pconfig(), "GENERAL", "", media_files=[str(image)])
    assert result["media_delivered"] is True


@pytest.mark.asyncio
async def test_missing_file_reports_partial_delivery(monkeypatch, tmp_path, uploads_enabled):
    session = FakeSession({
        "chat.postMessage": FakeResponse(200, {"success": True, "message": {"_id": "m1", "rid": "GENERAL"}}),
    })
    import aiohttp

    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    result = await helpers._standalone_send(
        _pconfig(), "GENERAL", "hi", media_files=[(str(tmp_path / "missing.bin"), False)]
    )
    assert result["error"] and result["message_id"] == "m1" and result["delivered_files"] == 0
    # The text reached the room: Hermes must not replay it.
    assert result["delivery"] == "partial" and result["delivered_message_ids"] == ["m1"]
    assert "success" not in result and "media_delivered" not in result


@pytest.mark.asyncio
async def test_media_is_not_uploaded_without_the_operator_opt_in(monkeypatch, tmp_path):
    """send_message media paths are model-chosen: no opt-in, no host file leaves."""
    monkeypatch.setenv("ROCKETCHAT_AGENT_FILE_ALLOWED_ROOTS", str(tmp_path))
    secret = tmp_path / "notes.txt"
    secret.write_text("private")
    session = FakeSession(_upload_routes())
    import aiohttp

    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    captioned = await helpers._standalone_send(_pconfig(), "GENERAL", "see file", media_files=[(str(secret), False)])
    assert "not authorized" in captioned["error"] and captioned["delivery"] == "partial"
    media_only = await helpers._standalone_send(_pconfig(), "GENERAL", "", media_files=[(str(secret), False)])
    assert "not authorized" in media_only["error"] and "delivery" not in media_only
    assert _uploads(session) == []


@pytest.mark.asyncio
async def test_file_outside_the_allowed_roots_is_not_uploaded(monkeypatch, tmp_path, uploads_enabled):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    monkeypatch.setenv("ROCKETCHAT_AGENT_FILE_ALLOWED_ROOTS", str(allowed))
    outside = tmp_path / "id_rsa"
    outside.write_text("key")
    session = FakeSession(_upload_routes(text=False))
    import aiohttp

    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    result = await helpers._standalone_send(_pconfig(), "GENERAL", "", media_files=[(str(outside), False)])
    assert "not authorized" in result["error"]
    assert session.calls == []


@pytest.mark.asyncio
async def test_unknown_media_descriptor_fails_before_anything_is_sent(monkeypatch):
    session = FakeSession(_upload_routes())
    import aiohttp

    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    result = await helpers._standalone_send(_pconfig(), "GENERAL", "hi", media_files=[{"path": "/tmp/x"}])
    assert "invalid media descriptor" in result["error"]
    assert session.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["Sprint report", ""], ids=["captioned", "media_only"])
async def test_hermes_send_message_delivers_media_without_a_live_adapter(
    text, monkeypatch, tmp_path, uploads_enabled
):
    """Hermes' own routing (cron, ``hermes send``) with no gateway running, end to end."""
    if not text:
        # Hermes 0.21 has no media policy seam: it refuses media-only sends to a plugin itself.
        pytest.importorskip("gateway.platforms.send_targets")
    try:
        from gateway.outbound.send import _send_to_platform  # Hermes 1.x
    except ImportError:
        from tools.send_message_tool import _send_to_platform  # Hermes 0.21
    import hermes_cli.plugins
    from gateway.config import Platform, PlatformConfig
    from gateway.platform_registry import PlatformEntry, platform_registry

    registered = {}

    class Ctx:
        manifest = type("M", (), {"name": "rocketchat-platform"})()

        def register_tool(self, **kw):
            pass

        def register_platform(self, **kw):
            registered.update(kw)

    load_plugin().register(Ctx())
    stub = platform_registry.get("rocketchat")
    platform_registry.register(PlatformEntry(**registered))
    monkeypatch.setattr(hermes_cli.plugins, "discover_plugins", lambda *a, **k: None)

    report = tmp_path / "report.pdf"
    report.write_bytes(b"%PDF-1.4 fake")
    session = FakeSession(_upload_routes(text=bool(text)))
    import aiohttp

    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    pconfig = PlatformConfig(
        enabled=True, extra={"url": "https://rc.example.com", "token": "pat", "user_id": "bot_uid"}
    )
    try:
        result = await _send_to_platform(
            Platform("rocketchat"), pconfig, "GENERAL", text, media_files=[(str(report), False)]
        )
    finally:
        platform_registry.register(stub)

    assert result.get("success") is True and result.get("media_delivered") is True, result
    assert "warnings" not in result
    assert len(_uploads(session)) == 2
    assert any("chat.postMessage" in call["url"] for call in session.calls) is bool(text)


@pytest.mark.asyncio
async def test_long_text_is_chunked_in_utf16_units(monkeypatch):
    responses = [FakeResponse(200, {"success": True, "message": {"_id": f"m{i}", "rid": "GENERAL"}}) for i in range(3)]
    session = FakeSession({"chat.postMessage": responses})
    import aiohttp

    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    text = "😀" * 3000  # 3000 code points, 6000 UTF-16 units
    result = await helpers._standalone_send(_pconfig(), "GENERAL", text)
    assert result["success"] is True
    assert len(session.calls) == 2
    from gateway.platforms.base import utf16_len

    assert all(utf16_len(call["json"]["text"]) <= helpers.MAX_MESSAGE_LENGTH for call in session.calls)


@pytest.mark.asyncio
async def test_text_tables_are_converted_before_posting(monkeypatch):
    """Cron delivery must not post raw pipe tables: Rocket.Chat renders none."""
    session = FakeSession(
        {
            "chat.postMessage": FakeResponse(
                200, {"success": True, "message": {"_id": "m1", "rid": "GENERAL"}}
            )
        }
    )
    import aiohttp

    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    table = "| Command | Horario |\n|---|---|\n| orderItem:delete | 05:00 |\n"
    result = await helpers._standalone_send(_pconfig(), "GENERAL", table)
    assert result["success"] is True
    sent = session.calls[0]["json"]["text"]
    assert sent.startswith("```")
    assert "| orderItem:delete |" in sent


@pytest.mark.asyncio
async def test_nothing_to_deliver_is_an_error():
    result = await helpers._standalone_send(_pconfig(), "GENERAL", "   ")
    assert "error" in result
