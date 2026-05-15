import logging

from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.session import CustomsAssistant

assistant = CustomsAssistant()
batch_processor = BatchProcessor()
logger = logging.getLogger(__name__)
