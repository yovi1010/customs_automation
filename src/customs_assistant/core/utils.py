import asyncio
import logging

logger = logging.getLogger(__name__)


async def retry_async(coro_func, *args, max_retries: int = 3, base_delay: float = 1.0, **kwargs):
    """
    Retry an async function with exponential backoff.
    Handles transient LLM errors like rate limits, timeouts, etc.
    """
    last_exception = None
    for attempt in range(max_retries):
        try:
            return await coro_func(*args, **kwargs)
        except Exception as e:
            last_exception = e
            error_str = str(e).lower()
            # Only retry on transient errors
            is_transient = any(x in error_str for x in [
                'rate limit', 'timeout', 'connection', '429', '503', '502', '500',
                'temporarily', 'overloaded', 'capacity', 'internal_server_error',
                'service unavailable'
            ])
            if not is_transient or attempt == max_retries - 1:
                raise
            delay = base_delay * (2 ** attempt)
            logger.warning(f"Transient error (attempt {attempt + 1}/{max_retries}): {e}. Retrying in {delay}s...")
            await asyncio.sleep(delay)
    raise last_exception
