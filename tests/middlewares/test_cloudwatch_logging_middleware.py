"""
Unit tests for middlewares/cloudwatch_logging_middleware.py.

One middleware instance serves every request in a process, so the tests run several requests
through the same instance, including requests that start and finish while another one is still
in flight, as they do under threaded gunicorn.
"""
import json
import threading
from unittest.mock import MagicMock

import pytest
from django.http import HttpResponse, JsonResponse
from django.test import RequestFactory
from rest_framework.response import Response

from middlewares.cloudwatch_logging_middleware import (
    BODY_ATTRIBUTE,
    CloudwatchLoggingMiddleware,
    is_ignored_path,
    parse_body,
)

JSON = "application/json"


def drf_response(data, status_code=200):
    """A rendered DRF response, as it looks once it reaches the middleware."""
    response = Response(data, status=status_code, content_type=JSON)
    response.content = json.dumps(data).encode()
    response.headers["Content-Type"] = JSON
    return response


def make_middleware(get_response):
    middleware = CloudwatchLoggingMiddleware(get_response)
    middleware._logger = MagicMock()
    return middleware


@pytest.fixture
def rf():
    return RequestFactory()


def post(rf, path, body):
    return rf.post(path, data=json.dumps(body), content_type=JSON)


class TestParseBody:
    def test_json_body_is_parsed(self, rf):
        assert parse_body(post(rf, "/api/notes/", {"title": "a"})) == {"title": "a"}

    def test_get_body_is_ignored(self, rf):
        assert parse_body(rf.get("/api/notes/", {"q": "1"})) == {}

    def test_empty_body(self, rf):
        assert parse_body(rf.post("/api/notes/", data="", content_type=JSON)) == {}

    def test_invalid_json(self, rf):
        assert parse_body(rf.post("/api/notes/", data="{not json", content_type=JSON)) == {}

    def test_json_content_type_with_charset(self, rf):
        request = rf.put(
            "/api/notes/1",
            data=json.dumps({"a": 1}),
            content_type="application/json; charset=utf-8",
        )
        assert parse_body(request) == {"a": 1}

    def test_multipart_body_is_not_read(self, rf):
        request = rf.post("/api/notes/", data={"file": "x"})
        assert parse_body(request) == {}
        # The stream is untouched, so Django can still parse the upload itself.
        assert request.POST["file"] == "x"


class TestIgnoredPaths:
    @pytest.mark.parametrize("path", ["/api/health_check/", "/api/health_check/cluster"])
    def test_health_checks_are_ignored(self, path):
        assert is_ignored_path(path)

    @pytest.mark.parametrize("path", ["/api/notes/", "/health_check", "/api/health_checks/"])
    def test_other_paths_are_not_ignored(self, path):
        assert not is_ignored_path(path)


class TestSuccessfulResponses:
    def test_drf_json_response_logs_data(self, rf):
        middleware = make_middleware(lambda request: drf_response({"id": 1}))
        middleware(rf.get("/api/notes/1"))
        middleware._logger.debug.assert_called_once_with({"id": 1})
        middleware._logger.error.assert_not_called()

    def test_non_json_response_logs_summary(self, rf):
        middleware = make_middleware(lambda request: HttpResponse("ok", status=201))
        middleware(rf.get("/api/notes/1"))
        middleware._logger.debug.assert_called_once_with("GET /api/notes/1 201")

    def test_plain_django_json_response_without_data_logs_summary(self, rf):
        middleware = make_middleware(lambda request: JsonResponse({"a": 1}))
        middleware(rf.get("/api/notes/"))
        middleware._logger.debug.assert_called_once_with("GET /api/notes/ 200")

    def test_response_without_content_type(self, rf):
        def get_response(request):
            response = HttpResponse(status=204)
            del response.headers["Content-Type"]
            return response

        middleware = make_middleware(get_response)
        middleware(rf.delete("/api/notes/1"))
        middleware._logger.debug.assert_called_once_with("DELETE /api/notes/1 204")

    @pytest.mark.parametrize("path", ["/api/health_check/", "/api/health_check/cluster"])
    def test_health_checks_are_not_logged(self, rf, path):
        middleware = make_middleware(lambda request: drf_response({"message": "OK"}))
        middleware(rf.get(path))
        middleware._logger.debug.assert_not_called()

    def test_client_errors_are_logged_at_debug(self, rf):
        middleware = make_middleware(lambda request: drf_response({"detail": "nope"}, 404))
        middleware(rf.get("/api/notes/9"))
        middleware._logger.debug.assert_called_once_with({"detail": "nope"})
        middleware._logger.error.assert_not_called()

    def test_body_is_stored_on_the_request_not_the_middleware(self, rf):
        middleware = make_middleware(lambda request: drf_response({}))
        request = post(rf, "/api/notes/", {"title": "a"})
        middleware(request)
        assert getattr(request, BODY_ATTRIBUTE) == {"title": "a"}
        assert not hasattr(middleware, "body")


class TestServerErrors:
    def test_exception_is_logged_with_traceback_body_and_url(self, rf):
        middleware = make_middleware(None)

        def get_response(request):
            try:
                raise ValueError("boom")
            except ValueError as exc:
                middleware.process_exception(request, exc)
            return HttpResponse(status=500)

        middleware._get_response = get_response
        middleware(rf.post("/api/notes/?a=1", data=json.dumps({"t": 1}), content_type=JSON))

        middleware._logger.error.assert_called_once()
        logged = middleware._logger.error.call_args.args[0]
        assert logged["application_name"] == "geo-search"
        assert logged["url"] == "POST /api/notes/?a=1"
        assert logged["body"] == {"t": 1}
        assert logged["error_name"] == "boom"
        assert any("ValueError: boom" in line for line in logged["error_traceback"])
        assert logged["cloudwatch_id"]

    def test_url_without_query_string(self, rf):
        middleware = make_middleware(None)
        request = rf.get("/api/notes/")
        del request.META["QUERY_STRING"]

        def get_response(request):
            middleware.process_exception(request, RuntimeError("x"))
            return HttpResponse(status=500)

        middleware._get_response = get_response
        middleware(request)
        assert middleware._logger.error.call_args.args[0]["url"] == "GET /api/notes/"

    def test_same_exception_twice_is_logged_in_full_both_times(self, rf):
        middleware = make_middleware(None)

        def get_response(request):
            middleware.process_exception(request, RuntimeError("same"))
            return HttpResponse(status=500)

        middleware._get_response = get_response
        middleware(rf.get("/api/notes/"))
        middleware(rf.get("/api/notes/"))

        assert middleware._logger.error.call_count == 2
        for logged_call in middleware._logger.error.call_args_list:
            assert logged_call.args[0]["error_name"] == "same"

    def test_drf_5xx_without_exception_logs_data(self, rf):
        middleware = make_middleware(lambda request: drf_response({"detail": "down"}, 503))
        middleware(rf.get("/api/notes/"))
        middleware._logger.error.assert_called_once_with({"detail": "down"})

    def test_plain_5xx_without_exception_logs_summary_with_reason(self, rf):
        middleware = make_middleware(lambda request: HttpResponse(status=502))
        middleware(rf.get("/api/notes/"))
        middleware._logger.error.assert_called_once_with("GET /api/notes/ 502 Bad Gateway")

    def test_5xx_on_health_check_is_still_logged(self, rf):
        middleware = make_middleware(lambda request: HttpResponse(status=500))
        middleware(rf.get("/api/health_check/cluster"))
        middleware._logger.error.assert_called_once()

    def test_earlier_exception_is_not_logged_for_a_later_error(self, rf):
        middleware = make_middleware(None)

        def failing(request):
            middleware.process_exception(request, RuntimeError("first"))
            return HttpResponse(status=500)

        middleware._get_response = failing
        middleware(rf.get("/api/notes/"))
        middleware._get_response = lambda request: drf_response({"detail": "second"}, 503)
        middleware(rf.get("/api/ideas/"))

        assert middleware._logger.error.call_args_list[1].args[0] == {"detail": "second"}


class TestConcurrentRequests:
    """Requests that overlap on one middleware instance must not share state."""

    def test_other_requests_body_is_not_logged_with_an_exception(self, rf):
        middleware = make_middleware(None)
        request_a = post(rf, "/api/notes/", {"owner": "a"})
        request_b = post(rf, "/api/ideas/", {"owner": "b"})

        def get_response(request):
            if request is request_a:
                # B arrives and finishes while A's view is still running, then A fails.
                middleware(request_b)
                middleware.process_exception(request_a, RuntimeError("a failed"))
                return HttpResponse(status=500)
            return drf_response({"id": "b"}, 201)

        middleware._get_response = get_response
        middleware(request_a)

        logged = middleware._logger.error.call_args.args[0]
        assert logged["error_name"] == "a failed"
        assert logged["body"] == {"owner": "a"}
        assert logged["url"] == "POST /api/notes/"

    def test_other_requests_exception_is_not_logged_for_this_error(self, rf):
        middleware = make_middleware(None)
        request_a = rf.get("/api/notes/")
        request_b = rf.get("/api/ideas/")

        def get_response(request):
            if request is request_a:
                # A's exception is captured, then B fails without one before A responds.
                middleware.process_exception(request_a, RuntimeError("a failed"))
                middleware(request_b)
                return HttpResponse(status=500)
            return drf_response({"detail": "b unavailable"}, 503)

        middleware._get_response = get_response
        middleware(request_a)

        first, second = middleware._logger.error.call_args_list
        assert first.args[0] == {"detail": "b unavailable"}
        assert second.args[0]["error_name"] == "a failed"

    def test_threads_each_log_their_own_exception_and_body(self, rf):
        middleware = make_middleware(None)
        workers = 8
        barrier = threading.Barrier(workers)

        def get_response(request):
            # Every thread has stored its body before any of them raises.
            barrier.wait(timeout=5)
            middleware.process_exception(request, RuntimeError(request.path))
            barrier.wait(timeout=5)
            return HttpResponse(status=500)

        middleware._get_response = get_response
        requests = [post(rf, f"/api/notes/{i}", {"n": i}) for i in range(workers)]
        threads = [threading.Thread(target=middleware, args=(request,)) for request in requests]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        logged = [logged_call.args[0] for logged_call in middleware._logger.error.call_args_list]
        assert len(logged) == workers
        for entry in logged:
            n = int(entry["error_name"].rsplit("/", 1)[1])
            assert entry["body"] == {"n": n}
            assert entry["url"] == f"POST /api/notes/{n}"
