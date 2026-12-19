"""Host seams the adapter leans on instead of Hermes internals: token lock, session keys, session titles."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from harness import load_plugin, make_adapter

rc = load_plugin()


def _store_with_session(adapter, source, **entry):
    """A session store holding exactly one entry, under the key Hermes derives for *source*."""
    store = MagicMock()
    adapter._session_store = store
    key = adapter._source_session_key(source)
    store.lookup_by_session_key.side_effect = {key: SimpleNamespace(**entry)}.get
    return store


class TestTokenLock:
    @pytest.mark.asyncio
    async def test_held_credential_refuses_connect_before_any_request(self, monkeypatch):
        monkeypatch.setattr("gateway.status.acquire_scoped_lock", lambda *a, **k: (False, {"pid": 4242}))
        adapter = make_adapter()
        adapter._api_get = AsyncMock()

        assert await adapter.connect() is False

        adapter._api_get.assert_not_awaited()
        assert adapter.has_fatal_error
        # Retryable: the reconnect watcher picks the account up once the other gateway stops.
        assert adapter.fatal_error_retryable is True


class TestThreadSessionProbe:
    def test_live_session_is_found_by_the_adapter_session_key(self):
        adapter = make_adapter()
        source = adapter.build_source(chat_id="r1", chat_type="channel", user_id="u1", thread_id="t1")
        _store_with_session(adapter, source, suspended=False)

        assert adapter._has_active_session_for_thread("r1", "channel", "t1", "u1") is True
        assert adapter._has_active_session_for_thread("r1", "channel", "other-thread", "u1") is False

    def test_suspended_session_still_gets_thread_context(self):
        adapter = make_adapter()
        source = adapter.build_source(chat_id="r1", chat_type="channel", user_id="u1", thread_id="t1")
        _store_with_session(adapter, source, suspended=True)

        assert adapter._has_active_session_for_thread("r1", "channel", "t1", "u1") is False


class TestTitleSync:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("storage", ["storage_interface", "legacy_session_db"])
    async def test_session_title_becomes_room_topic(self, storage):
        adapter = make_adapter()
        adapter._room_type_cache["room1"] = "channel"
        source = adapter.build_source(chat_id="room1", chat_type="channel", user_id="u1")
        adapter._last_source["room1"] = source
        store = _store_with_session(adapter, source, session_id="s1")
        if storage == "storage_interface":  # Hermes 0.24+: SessionStore.persistence
            store.persistence.sessions.get_title.return_value = "Quarterly plan"
        else:  # Hermes 0.21-0.23: the SessionDB itself
            store.persistence = None
            store._db.get_session_title.return_value = "Quarterly plan"
        adapter._api_get = AsyncMock(return_value={"room": {"_id": "room1", "topic": "old"}})
        adapter._api_post = AsyncMock(return_value={"success": True})

        await adapter._sync_title_to_rc_topic("room1")

        adapter._api_post.assert_awaited_once_with(
            "channels.setTopic", {"roomId": "room1", "topic": "Quarterly plan"}
        )
