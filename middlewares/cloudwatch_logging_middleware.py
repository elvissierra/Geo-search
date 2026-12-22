"""
Logs every response to the "watchtower" logger (CloudWatch when deployed).

Django builds one instance of this middleware per process and shares it between every request
and every thread, so nothing request-specific may live on ``self``. The parsed body and the
exception captured by ``process_exception`` are stored on the request object instead.
"""
import dataclasses
import json
import logging
import traceback
import uuid

from rest_framework import status

from utils import ExceptionLogMessage

# Paths are matched by prefix: the health checks live under /api/health_check/ and
# /api/health_check/cluster, and polling them must not flood the logs.
IGNORED_PATH_PREFIXES = ("/api/health_check/",)
JSON_HEADER = "application/json"

# Request attributes holding the per-request state.
BODY_ATTRIBUTE = "_cloudwatch_body"
EXCEPTION_ATTRIBUTE = "_cloudwatch_exception_log"


def is_ignored_path(path: str) -> bool:
    return path.startswith(IGNORED_PATH_PREFIXES)


def parse_body(request) -> dict:
    """
    The JSON body of a non-GET request, or {} when there is none or it is not valid JSON.

    It has to be read before the view runs: once the view consumes the stream, request.body
    can no longer be read. Non-JSON bodies (multipart uploads) are not read into memory.
    """
    if request.method == "GET" or JSON_HEADER not in request.content_type:
        return {}
    try:
        return json.loads(request.body) if request.body else {}
    except ValueError:
        return {}


class CloudwatchLoggingMiddleware:
    def __init__(self, get_response):
        self._get_response = get_response
        self._logger = logging.getLogger("watchtower")

    def process_exception(self, request, exception):
        tb = [
            msg.strip()
            for msg in traceback.format_exception(
                type(exception), value=exception, tb=exception.__traceback__
            )
        ]
        query_params = request.META.get("QUERY_STRING", "")
        url = f"{request.method} {request.path_info}{'?' + query_params if query_params else ''}"
        setattr(
            request,
            EXCEPTION_ATTRIBUTE,
            ExceptionLogMessage(
                str(uuid.uuid4()),
                "geo-search",
                url,
                getattr(request, BODY_ATTRIBUTE, {}),
                str(exception),
                tb,
            ),
        )

    def __call__(self, request):
        setattr(request, BODY_ATTRIBUTE, parse_body(request))
        response = self._get_response(request)
        if response.status_code < status.HTTP_500_INTERNAL_SERVER_ERROR:
            if not is_ignored_path(request.path):
                self._logger.debug(self._response_summary(request, response))
        else:
            exception_log = getattr(request, EXCEPTION_ATTRIBUTE, None)
            if exception_log is not None:
                self._logger.error(dataclasses.asdict(exception_log))
            else:
                self._logger.error(self._response_summary(request, response, with_reason=True))
        return response

    @staticmethod
    def _response_summary(request, response, with_reason=False):
        """The response data for DRF JSON responses, otherwise a one-line summary."""
        data = getattr(response, "data", None)
        if data is not None and JSON_HEADER in response.headers.get("Content-Type", ""):
            return data
        summary = f"{request.method} {request.path} {response.status_code}"
        return f"{summary} {response.reason_phrase}" if with_reason else summary
