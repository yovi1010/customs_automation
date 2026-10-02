"""Browser and HTTP journey capture using the existing signed session boundary."""

from __future__ import annotations

import json
import re
import time
from collections import OrderedDict
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.responses import Response
from starlette.routing import Match

from app.i18n import STRINGS
from customs_assistant.core.config import get_config
from customs_assistant.observability.journey import (
    _outcome,
    failure_metadata,
    journey_context,
)
from customs_assistant.observability.logger import emit_event
from customs_assistant.observability.models import TelemetrySeverity, TelemetryStatus

if TYPE_CHECKING:
    from collections.abc import Iterator

    from starlette.requests import Request
    from starlette.types import ASGIApp, Receive, Scope, Send

_ID = re.compile(r"^[a-f0-9-]{32,36}$")
_CONTROLS = {
    "flow-export-xml",
    "flow-source-review",
    "flow-drop-zone",
    "flow-upload-form",
    "flow-file-input",
    "flow-declaration-date",
    "flow-draft-body",
    "flow-modal",
    "flow-sheet",
    "send-button",
}
_rates: OrderedDict[str, tuple[float, int]] = OrderedDict()


def _labels(values: dict, prefix: str = "") -> Iterator[tuple[str, str]]:
    for key, value in values.items():
        label = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            yield from _labels(value, label)
        elif isinstance(value, str) and len(value) <= 160 and "{" not in value:
            yield value.strip(), label


# These are static application translations, never document-derived strings.
UI_LABELS = dict(pair for locale in STRINGS.values() for pair in _labels(locale))
_CONTROLS.update(UI_LABELS.values())


class Interaction(BaseModel):
    """Bounded browser evidence; never accepts text, form values, or credentials."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["click", "change", "submit", "page", "section", "client_error", "network_error", "hidden", "visible"]
    path: str = Field(max_length=512)
    target_path: str = Field(default="", max_length=512)
    action_id: str = Field(pattern=r"^[a-f0-9-]{32,36}$")
    control: str = Field(default="", max_length=96)
    element_index: int = Field(default=0, ge=0, le=10000)
    sequence: int = Field(ge=0, le=2_147_483_647)
    disabled: bool = False


def route_details(app: object, path: str, method: str) -> tuple[str, dict]:
    """Resolve only registered route templates; drop query strings and free paths."""
    if not path.startswith("/") or path.startswith("//"):
        return "unmatched", {}
    scope = {
        "type": "http",
        "path": path.split("?", 1)[0],
        "method": method,
        "root_path": "",
        "headers": [],
        "scheme": "http",
        "server": ("localhost", 80),
    }
    for route in app.routes:
        match, child = route.matches(scope)
        if match in {Match.FULL, Match.PARTIAL}:
            template = getattr(route, "path", "unmatched")
            if template.startswith(("/assets", "/static", "/observability")):
                return "unmatched", {}
            return template, child.get("path_params", {})
    return "unmatched", {}


class JourneyCookieGuardMiddleware:
    """Prevent telemetry replies from replacing a newer workflow session cookie."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def guarded_send(message: dict) -> None:
            if scope.get("path", "").startswith("/observability/") and message["type"] == "http.response.start":
                message["headers"] = [(key, value) for key, value in message.get("headers", [])
                                      if key.lower() != b"set-cookie"]
            await send(message)
        await self.app(scope, receive, guarded_send)


async def capture_labels(request: Request) -> Response:
    """Serve cacheable static UI labels separately from workflow page content."""
    if not get_config().journey_enabled:
        return Response(status_code=404)
    labels = json.dumps(UI_LABELS, ensure_ascii=True).replace("<", "\\u003c")
    return Response("window.customsJourneyLabels=" + labels + ";", media_type="application/javascript",
                    headers={"Cache-Control": "private, max-age=3600"})


class JourneyMiddleware:
    """Correlate HTTP, domain events, and inherited asynchronous worker events."""

    def __init__(self, app: ASGIApp, *, router: object) -> None:
        self.app, self.router = app, router

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (
            scope["type"] != "http"
            or not get_config().journey_enabled
            or path.startswith(("/health", "/assets", "/static", "/observability"))
            or path == "/favicon.ico"
        ):
            await self.app(scope, receive, send)
            return
        session = scope.get("session")
        if session is None:
            await self.app(scope, receive, send)
            return
        session.setdefault("session_id", str(uuid4()))
        route, params = route_details(self.router, path, scope["method"])
        headers = dict(scope.get("headers", []))
        action = headers.get(b"x-journey-action", b"").decode("ascii", errors="ignore")
        action = action if _ID.fullmatch(action) else uuid4().hex
        job_id = params.get("job_id") or session.get("flow_job_id")
        poll = route.endswith(("/body", "/scan/log", "/scan/list", "/events", "/status"))
        started, status = time.monotonic(), 500
        outcome = {"status": "http_completed"}
        token = _outcome.set(outcome)
        details = {"route": route, "method": scope["method"], "source": "server",
                   "app_revision": get_config().journey_app_revision}
        with journey_context(
            session_id=session["session_id"],
            job_id=job_id,
            document_id=str(params.get("file_id") or params.get("document_id") or "") or None,
            trace_id=uuid4().hex,
            correlation_id=action,
        ):
            if not poll:
                emit_event("journey.request.started", status=TelemetryStatus.STARTED, safe_details=details)

            async def observed_send(message: dict) -> None:
                nonlocal status
                if message["type"] == "http.response.start":
                    status = message["status"]
                    message.setdefault("headers", []).append((b"x-journey-action", action.encode()))
                await send(message)

            try:
                await self.app(scope, receive, observed_send)
            except BaseException as exc:
                outcome["status"] = "failure"
                emit_event(
                    "journey.request.failed",
                    status=TelemetryStatus.FAILURE,
                    severity=TelemetrySeverity.ERROR,
                    safe_details={**details, **failure_metadata(exc)},
                )
                raise
            finally:
                # Do not call HTTP 200 business success: domain events carry that.
                if not poll or status >= 400 or outcome["status"] != "http_completed":
                    with journey_context(job_id=params.get("job_id") or session.get("flow_job_id")):
                        emit_event(
                            "journey.request.completed",
                            status=TelemetryStatus.FAILURE if status >= 400 or outcome["status"] == "failure" else None,
                            duration_ms=(time.monotonic() - started) * 1000,
                            safe_details={**details, "http_status": status, "outcome": outcome["status"]},
                        )
                _outcome.reset(token)


async def capture_interactions(request: Request) -> Response:
    """Accept small same-origin batches and label them as client-reported evidence."""
    if not get_config().journey_enabled:
        return Response(status_code=204)
    session = request.scope.get("session", {})
    owner = session.get("session_id")
    origin = request.headers.get("origin")
    if (
        not owner
        or request.headers.get("sec-fetch-site") == "cross-site"
        or (origin and origin.rstrip("/") != str(request.base_url).rstrip("/"))
    ):
        return Response(status_code=403)
    now = time.monotonic()
    since, count = _rates.get(owner, (now, 0))
    if now - since > 60:
        since, count = now, 0
    _rates[owner] = (since, count + 1)
    _rates.move_to_end(owner)
    if len(_rates) > 4096:
        _rates.popitem(last=False)
    if count >= 120:
        return Response(status_code=429)
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 16384:
            return Response(status_code=413)
    try:
        values = json.loads(body)
        if not isinstance(values, list) or not 1 <= len(values) <= 20:
            return Response(status_code=400)
        events = [Interaction.model_validate(value) for value in values]
    except (ValueError, ValidationError):
        return Response(status_code=400)
    for event in events:
        route, _ = route_details(request.app, event.target_path or event.path, "GET")
        # Browser-submitted IDs cannot attribute actions to another owner's job.
        job_id = session.get("flow_job_id")
        with journey_context(session_id=owner, job_id=job_id, correlation_id=event.action_id):
            emit_event(
                "journey.browser." + event.kind,
                safe_details={
                    "source": "browser",
                    "route": route,
                    "kind": event.kind,
                    "control": event.control if event.control in _CONTROLS else "unlabelled_control",
                    "element_index": event.element_index,
                    "sequence": event.sequence,
                    "disabled": event.disabled,
                },
            )
    return Response(status_code=204)
