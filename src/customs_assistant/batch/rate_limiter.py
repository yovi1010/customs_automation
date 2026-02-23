"""
Rate limiter for batch API calls.
Extracted to its own module to avoid circular imports between processor ↔ ocr ↔ chunked_extractor.
"""

import asyncio
import logging
import threading

logger = logging.getLogger(__name__)


class RateLimiter:
    """
    Token bucket rate limiter for API calls.
    Ensures requests are spaced to stay under RPM limits.
    """
    
    def __init__(self, requests_per_minute: int = 30):
        self.rpm = requests_per_minute
        self.min_interval = 60.0 / requests_per_minute  # seconds between requests
        self._lock = threading.Lock()
        self._last_request_time = 0.0
    
    async def acquire(self):
        """Wait until it's safe to make the next request."""
        import time
        wait_time = 0.0
        
        with self._lock:
            now = time.time()
            elapsed = now - self._last_request_time
            
            if elapsed < self.min_interval:
                wait_time = self.min_interval - elapsed
                # Reserve the time slot immediately
                self._last_request_time = now + wait_time
            else:
                self._last_request_time = now
                
        if wait_time > 0:
            logger.debug(f"Rate limiter: waiting {wait_time:.1f}s before next request")
            await asyncio.sleep(wait_time)
