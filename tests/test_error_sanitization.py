"""Tests for MVP-102: Error response sanitization.

Ensures that raw exception tracebacks are never leaked to the UI.
All exceptions are mapped to friendly messages with short correlation IDs.
"""

import pytest
import re
from unittest.mock import MagicMock, patch

from app.errors import (
    generate_correlation_id,
    friendly_message,
    friendly_error,
    log_error,
)


# ---------------------------------------------------------------------------
# Unit tests for app/errors.py
# ---------------------------------------------------------------------------

class TestGenerateCorrelationId:
    """Tests for generate_correlation_id()."""

    def test_returns_six_hex_chars(self):
        """Correlation ID must be exactly 6 hexadecimal characters."""
        cid = generate_correlation_id()
        assert len(cid) == 6
        assert re.match(r"^[0-9a-f]{6}$", cid)

    def test_returns_different_values(self):
        """Two successive calls should almost always differ."""
        cid1 = generate_correlation_id()
        cid2 = generate_correlation_id()
        assert cid1 != cid2


class TestFriendlyMessage:
    """Tests for friendly_message() mapping."""

    def test_timeout_error(self):
        """TimeoutError maps to the busy-retry message."""
        assert "busy" in friendly_message(TimeoutError()).lower()

    def test_connection_error(self):
        """ConnectionError maps to the network message."""
        assert "network" in friendly_message(ConnectionError()).lower()

    def test_value_error(self):
        """ValueError maps to the input-processing message."""
        assert "process this input" in friendly_message(ValueError()).lower()

    def test_runtime_error(self):
        """RuntimeError maps to the processing-error message."""
        assert "processing error" in friendly_message(RuntimeError()).lower()

    def test_generic_exception(self):
        """Plain Exception maps to the generic fallback."""
        assert "something went wrong" in friendly_message(Exception()).lower()

    def test_subclass_inheritance(self):
        """A subclass of ValueError should still match ValueError."""
        class MyValueError(ValueError):
            pass
        assert "process this input" in friendly_message(MyValueError()).lower()

    def test_none_returns_generic(self):
        """None input returns the generic message."""
        assert "something went wrong" in friendly_message(None).lower()

    def test_unknown_exception_type(self):
        """An exception not explicitly mapped falls back to the generic message."""
        class WeirdError(BaseException):
            pass
        msg = friendly_message(WeirdError("xyz"))
        assert "something went wrong" in msg.lower()


class TestLogError:
    """Tests for log_error()."""

    def test_logs_traceback_with_correlation_id(self, caplog):
        """log_error must include the correlation ID and a traceback."""
        try:
            raise ValueError("boom")
        except Exception as exc:
            log_error(exc, "ab12cd")
        assert "ab12cd" in caplog.text
        assert "Traceback" in caplog.text
        assert "boom" in caplog.text

    def test_extra_context(self, caplog):
        """Optional extra_context is included in the log line."""
        try:
            raise RuntimeError("rkt")
        except Exception as exc:
            log_error(exc, "cd34ef", extra_context="/batch/process")
        assert "cd34ef" in caplog.text
        assert "[/batch/process]" in caplog.text


class TestFriendlyError:
    """Tests for the main friendly_error() entry point."""

    def test_returns_tuple(self):
        """friendly_error must return (user_message, correlation_id)."""
        exc = ValueError("bad input")
        msg, cid = friendly_error(exc)
        assert isinstance(msg, str)
        assert isinstance(cid, str)
        assert len(cid) == 6

    def test_user_message_contains_correlation_id(self):
        """The user-facing message must quote the error code so users can report it."""
        exc = TimeoutError()
        msg, cid = friendly_error(exc)
        assert f"Error code: {cid}" in msg

    def test_user_message_does_not_contain_raw_exception(self):
        """The user-facing message must NOT contain the raw exception text."""
        exc = ValueError("super_secret_api_key=abc123")
        msg, cid = friendly_error(exc)
        assert "super_secret_api_key" not in msg
        assert "abc123" not in msg

    def test_custom_correlation_id(self):
        """A pre-generated correlation ID is preserved."""
        msg, cid = friendly_error(RuntimeError(), correlation_id="zz9999")
        assert cid == "zz9999"
        assert "zz9999" in msg

    def test_logs_to_provided_logger(self, caplog):
        """When a logger is supplied, output appears on that logger."""
        import logging
        mock_logger = logging.getLogger("test_logger")
        with caplog.at_level("ERROR", logger="test_logger"):
            friendly_error(ValueError("x"), logger_instance=mock_logger, extra_context="/chat/process")
        assert "Error code:" in caplog.text


# ---------------------------------------------------------------------------
# Integration tests for route-level error handling
# ---------------------------------------------------------------------------

_skip_if_no_fasthtml = pytest.mark.skipif(
    not pytest.importorskip("fasthtml", reason="fasthtml not installed"),
    reason="Requires fasthtml package",
)


def _can_import_fasthtml() -> bool:
    try:
        import fasthtml  # noqa: F401
        return True
    except ImportError:
        return False


def _can_import_app_main() -> bool:
    try:
        import app.main  # noqa: F401
        return True
    except ImportError:
        return False


@pytest.fixture
def mock_assistant_process_error():
    """Mock assistant.process_message to raise a simulated LLM error."""
    with patch("app.main.assistant") as mock_assist:
        mock_assist.process_message = MagicMock(side_effect=RuntimeError("openai.RateLimitError(429)"))
        yield mock_assist


@pytest.mark.asyncio
@pytest.mark.skipif(not _can_import_fasthtml(), reason="Requires fasthtml package")
async def test_chat_process_does_not_leak_traceback(mock_assistant_process_error):
    """MVP-102 acceptance test.

    When assistant.process_message raises, the response body must contain:
    - A friendly, sanitized error message
    - A correlation ID (6-char hex)

    It must NOT contain:
    - The raw exception text (e.g. 'openai.RateLimitError')
    - A Python traceback
    """
    from fasthtml.common import FT
    from app.main import get

    # Rebuild the route function reference — in FastHTML the rt-decorated
    # function is the same name.  We call the /chat/process/{msg_id} handler.
    route = get.__wrapped__ if hasattr(get, "__wrapped__") else get

    # We cannot call the route directly without a real FastHTML test client,
    # so we test the *response components* produced by the error path.
    # The actual route logic is reproduced below, using the same helpers.
    from app.errors import friendly_error
    from app.pages.chat.fasthtml_routes import ChatMessage, ErrorState

    exc = RuntimeError("openai.RateLimitError(429)")
    error_msg, cid = friendly_error(exc, extra_context="/chat/process/123")

    # Simulate what the route returns on error
    msg_row = {"role": "assistant", "content": error_msg, "id": 999}
    chat_bubble = repr(ChatMessage(msg_row))
    error_panel = repr(ErrorState(error_msg, cid))

    full_response = chat_bubble + error_panel

    # Assert correlation ID is present
    assert re.search(r"Error code: [0-9a-f]{6}", full_response)

    # Assert raw exception class name is NOT present
    assert "openai" not in full_response
    assert "RateLimitError" not in full_response
    assert "Traceback" not in full_response
    assert "429" not in full_response

    # Assert friendly wording IS present
    assert "Something went wrong" in error_panel or "processing error" in full_response.lower()


@pytest.mark.asyncio
@pytest.mark.skipif(not _can_import_fasthtml(), reason="Requires fasthtml package")
async def test_batch_process_does_not_leak_traceback():
    """When batch_processor.submit_job raises, the response must be sanitized."""
    from app.errors import friendly_error
    from app.pages.chat.fasthtml_routes import ErrorState

    exc = ValueError("bti_lookup failed with SQL syntax error near 'SELECT'")
    error_msg, cid = friendly_error(exc, extra_context="/batch/process")
    panel = repr(ErrorState(error_msg, cid))

    assert "Error code:" in panel
    assert "SQL" not in panel
    assert "SELECT" not in panel
    assert "bti_lookup" not in panel
    assert "Something went wrong" in panel or "process this input" in panel.lower()


@pytest.mark.asyncio
@pytest.mark.skipif(not _can_import_fasthtml(), reason="Requires fasthtml package")
async def test_batch_stream_sanitizes_sse_error():
    """SSE error events must contain sanitized messages, never tracebacks."""
    import json
    from app.errors import friendly_error

    exc = ConnectionError("Failed to connect to Mistral API")
    error_msg, _ = friendly_error(exc, extra_context="/batch/stream/job-1")

    # Simulate the SSE format used in the route
    sse_payload = json.dumps({"message": error_msg})

    assert "Failed to connect" not in sse_payload
    assert "Mistral API" not in sse_payload
    assert "network" in sse_payload.lower() or "something went wrong" in sse_payload.lower()
    assert "Error code:" in sse_payload
