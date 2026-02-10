"""
App-level shared state — singleton CustomsAssistant instance.
Imported by chat and shared callbacks so they share one session manager.
"""

import logging
from customs_assistant.core.session import CustomsAssistant

assistant = CustomsAssistant()
logger = logging.getLogger(__name__)
