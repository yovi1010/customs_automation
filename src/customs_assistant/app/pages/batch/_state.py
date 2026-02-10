"""
Shared batch state — singleton BatchProcessor and logger.
Imported by all batch callback sub-modules so they share one instance.
"""

import logging
from customs_assistant.batch.processor import BatchProcessor

batch_processor = BatchProcessor()
logger = logging.getLogger(__name__)
