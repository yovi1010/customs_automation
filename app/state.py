import logging

from customs_assistant.batch.orchestration import BatchJobRepository
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.config import CustomsConfig, get_config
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


def build_batch_processor(config: CustomsConfig | None = None) -> BatchProcessor:
    """Build the shared processor with authoritative durable storage."""

    settings = config or get_config()
    repository = BatchJobRepository(settings.batch_job_repository_path)
    return BatchProcessor(job_repository=repository)


def recover_batch_jobs(processor: BatchProcessor) -> int:
    """Recover eligible durable work at the application startup boundary."""

    return processor.recover_pending_jobs()


batch_processor = build_batch_processor()
logger = logging.getLogger(__name__)
