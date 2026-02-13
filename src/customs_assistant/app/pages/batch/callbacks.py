"""
Batch processing workflow callbacks.

This barrel module imports all batch callback sub-modules so that
`import customs_assistant.app.pages.batch.callbacks` in main.py
continues to register every Dash callback.
"""

# Import sub-modules to register their @app.callback decorators
import customs_assistant.app.pages.batch.callbacks_upload       # noqa: F401
import customs_assistant.app.pages.batch.callbacks_processing   # noqa: F401
import customs_assistant.app.pages.batch.callbacks_table        # noqa: F401
import customs_assistant.app.pages.batch.callbacks_reclassify   # noqa: F401
import customs_assistant.app.pages.batch.callbacks_export       # noqa: F401
import customs_assistant.app.pages.batch.callbacks_ocr          # noqa: F401
import customs_assistant.app.pages.batch.callbacks_origin       # noqa: F401
import customs_assistant.app.pages.batch.callbacks_bulk         # noqa: F401
import customs_assistant.app.pages.batch.callbacks_detail       # noqa: F401
