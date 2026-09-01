import logging

from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem
from customs_assistant.core.log_safety import log_safe_event

logger = logging.getLogger(__name__)

class ResultAggregator:
    """Aggregates and summarizes batch job results."""

    def aggregate(self, job: BatchJob, results: list[ProcessedLineItem | Exception]) -> BatchJob:
        """
        Process the results of all line items, count success/warnings/errors,
        and update the batch job status accordingly.
        """
        success_count = 0
        warning_count = 0
        error_count = 0

        for i, result in enumerate(results):
            # The result might be an Exception from `_process_single_item`
            # or the ProcessedLineItem itself (which is also job.items[i]).
            item = job.items[i]
            if isinstance(result, Exception):
                log_safe_event(
                    logger,
                    logging.ERROR,
                    "batch.item_processing_failed",
                    error=result,
                    metrics={"line_index": i + 1},
                )
                item.status = ItemStatus.ERROR
                item.error_message = str(result)
                error_count += 1
            elif item.status == ItemStatus.ERROR:
                # Item was processed but marked as error internally
                error_count += 1
            elif not (item.taric_code or "").strip() or item.taric_code == "0000000000":
                # Classification failed - mark as warning
                item.status = ItemStatus.WARNING
                item.error_message = (
                    item.error_message
                    or "Classification failed - placeholder TARIC code"
                )
                warning_count += 1
            elif item.status == ItemStatus.REQUIRES_INPUT:
                warning_count += 1
            else:
                item.status = ItemStatus.SUCCESS
                success_count += 1

        job.processed_items = success_count + warning_count + error_count
        job.status = JobStatus.ERROR if error_count > 0 else JobStatus.COMPLETE
        logger.info(f"Job {job.job_id} complete. {success_count} successful, {warning_count} warnings, {error_count} errors (total: {job.total_items}).")

        return job

    def generate_summary(self, job: BatchJob) -> str:
        """Generate a text/markdown summary of the batch job."""
        return f"Job {job.job_id} completed: {job.processed_items}/{job.total_items} items successful."
