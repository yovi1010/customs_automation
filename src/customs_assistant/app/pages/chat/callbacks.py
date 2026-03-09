"""
Chat/Investigation workflow callbacks.

This barrel module imports all chat callback sub-modules so that
`import customs_assistant.app.pages.chat.callbacks` in main.py
continues to register every Dash callback.
"""

# Import sub-modules to register their @app.callback decorators
# import customs_assistant.app.pages.chat.callbacks_session   # noqa: F401
import customs_assistant.app.pages.chat.callbacks_input     # noqa: F401
import customs_assistant.app.pages.chat.callbacks_results   # noqa: F401
import customs_assistant.app.pages.chat.callbacks_layout    # noqa: F401
