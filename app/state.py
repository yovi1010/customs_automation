import logging
from customs_assistant.core.session import CustomsAssistant
from customs_assistant.batch.processor import BatchProcessor

assistant = CustomsAssistant()
batch_processor = BatchProcessor()
logger = logging.getLogger(__name__)
