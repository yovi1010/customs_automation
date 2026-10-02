import logging
from typing import cast

from app.db.batch_files import BatchFileRepository
from customs_assistant.batch.orchestration import BatchJobRepository
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.batch.retention import BatchRetentionService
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
    raw_repository = BatchFileRepository(settings.batch_file_repository_path)
    retention_service = BatchRetentionService(
        raw_repository=raw_repository,
        job_repository=repository,
        ttl_minutes=settings.batch_retention_ttl_minutes,
        max_age_minutes=settings.batch_retention_max_age_minutes,
    )
    return BatchProcessor(
        job_repository=repository,
        retention_service=retention_service,
    )


def recover_batch_jobs(processor: BatchProcessor) -> int:
    """Recover eligible durable work at the application startup boundary."""

    return processor.recover_pending_jobs()


batch_processor = build_batch_processor()
batch_retention_service = cast("BatchRetentionService", batch_processor.retention_service)
batch_files = cast("BatchFileRepository", batch_retention_service.raw_repository)
logger = logging.getLogger(__name__)
