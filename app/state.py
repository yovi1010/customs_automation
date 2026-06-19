import logging

from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.session import CustomsAssistant


class LazyCustomsAssistant:
    """Lazily construct the shared chat assistant.

    The FastHTML app imports global state during route registration and test
    collection. Deferring the real assistant avoids opening LLM clients until a
    route actually needs chat/session behavior.
    """

    def __init__(self) -> None:
        """Initialize the lazy assistant holder."""

        self._assistant: CustomsAssistant | None = None

    def get(self) -> CustomsAssistant:
        """Return the shared assistant, constructing it on first use.

        Returns:
            Shared customs assistant instance.
        """

        if self._assistant is None:
            self._assistant = CustomsAssistant()
        return self._assistant

    def __getattr__(self, name: str) -> object:
        """Delegate attribute access to the shared assistant.

        Args:
            name: Attribute name requested by route code.

        Returns:
            Attribute from the underlying assistant.
        """

        return getattr(self.get(), name)


assistant = LazyCustomsAssistant()
batch_processor = BatchProcessor()
logger = logging.getLogger(__name__)
