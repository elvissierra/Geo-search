import logging
from unittest.mock import MagicMock

import pytest
from django.db import OperationalError
from drf_spectacular.generators import SchemaGenerator
from rest_framework import status
from rest_framework.test import APIClient

from geo_search_api.api.health_check import views

READY_URL = "/api/health_check/ready"


def test_health_check(test_app):
    response = test_app.get("/api/health_check/")
    assert response.status_code == status.HTTP_200_OK
    assert response.data == {"message": "OK"}


def test_health_check_cluster():
    test_app = APIClient()
    response = test_app.get("/api/health_check/cluster")
    assert response.status_code == status.HTTP_200_OK
    assert response.data == {"message": "OK"}


def test_health_check_cluster_does_not_touch_dependencies(mocker):
    postgres = mocker.patch.object(views, "check_postgres")
    opensearch = mocker.patch.object(views, "check_opensearch")
    response = APIClient().get("/api/health_check/cluster")
    assert response.status_code == status.HTTP_200_OK
    postgres.assert_not_called()
    opensearch.assert_not_called()


@pytest.fixture
def opensearch_client(mocker):
    """The OpenSearchClient the readiness view builds; its ping succeeds unless changed."""
    client = MagicMock()
    client.ping.return_value = True
    mocker.patch.object(views, "OpenSearchClient", return_value=client)
    return client


@pytest.fixture
def broken_postgres(mocker):
    connection = MagicMock()
    connection.cursor.side_effect = OperationalError("could not connect to server")
    mocker.patch.object(views, "connection", connection)
    return connection


@pytest.mark.django_db
class TestReadinessCheck:
    def test_ready_when_postgres_and_opensearch_answer(self, opensearch_client):
        response = APIClient().get(READY_URL)
        assert response.status_code == status.HTTP_200_OK
        assert response.data == {
            "status": "ok",
            "checks": {"postgres": "ok", "opensearch": "ok"},
        }

    def test_opensearch_is_pinged_with_a_short_timeout(self, opensearch_client):
        APIClient().get(READY_URL)
        opensearch_client.ping.assert_called_once_with(timeout=views.OPENSEARCH_PING_TIMEOUT)
        assert views.OPENSEARCH_PING_TIMEOUT <= 5

    def test_not_ready_when_opensearch_does_not_answer(self, opensearch_client):
        opensearch_client.ping.return_value = False
        response = APIClient().get(READY_URL)
        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert response.data == {
            "status": "unavailable",
            "checks": {"postgres": "ok", "opensearch": "unavailable"},
        }

    def test_not_ready_when_the_opensearch_client_cannot_be_created(self, mocker):
        mocker.patch.object(views, "OpenSearchClient", side_effect=ValueError("bad host"))
        response = APIClient().get(READY_URL)
        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert response.data["checks"] == {"postgres": "ok", "opensearch": "unavailable"}

    def test_not_ready_when_postgres_is_down(self, opensearch_client, broken_postgres):
        response = APIClient().get(READY_URL)
        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert response.data == {
            "status": "unavailable",
            "checks": {"postgres": "unavailable", "opensearch": "ok"},
        }

    def test_not_ready_when_select_one_returns_something_else(self, opensearch_client, mocker):
        connection = MagicMock()
        connection.cursor.return_value.__enter__.return_value.fetchone.return_value = None
        mocker.patch.object(views, "connection", connection)
        response = APIClient().get(READY_URL)
        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert response.data["checks"]["postgres"] == "unavailable"

    def test_opensearch_is_still_checked_when_postgres_is_down(
        self, opensearch_client, broken_postgres
    ):
        opensearch_client.ping.return_value = False
        response = APIClient().get(READY_URL)
        assert response.data["checks"] == {"postgres": "unavailable", "opensearch": "unavailable"}
        opensearch_client.ping.assert_called_once()

    def test_failures_are_logged_but_not_returned(self, opensearch_client, broken_postgres, caplog):
        opensearch_client.ping.return_value = False
        with caplog.at_level(logging.ERROR, logger=views.logger.name):
            response = APIClient().get(READY_URL)
        messages = [record.getMessage() for record in caplog.records]
        assert "Readiness check: postgres is unavailable" in messages
        assert "Readiness check: opensearch did not answer the ping" in messages
        assert "could not connect" not in str(response.content)

    def test_needs_no_token_even_with_auth0_enabled(
        self, set_auth_class, opensearch_client, mocker
    ):
        authenticate = mocker.patch(
            "geo_search_api.api.authentication.Auth0TokenAuthentication.authenticate"
        )
        response = APIClient().get(READY_URL)
        assert response.status_code == status.HTTP_200_OK
        authenticate.assert_not_called()

    @pytest.mark.parametrize("method", ["post", "put", "delete"])
    def test_only_get_is_allowed(self, opensearch_client, method):
        response = getattr(APIClient(), method)(READY_URL)
        assert response.status_code == status.HTTP_405_METHOD_NOT_ALLOWED


class TestHealthCheckSchema:
    """The health views document their responses, so swagger no longer has to guess them."""

    @pytest.fixture(scope="class")
    def schema(self):
        return SchemaGenerator().get_schema(request=None, public=True)

    @pytest.mark.parametrize("path", ["/api/health_check/", "/api/health_check/cluster"])
    def test_health_checks_document_their_message(self, schema, path):
        response = schema["paths"][path]["get"]["responses"]["200"]
        ref = response["content"]["application/json"]["schema"]["$ref"]
        assert ref == "#/components/schemas/HealthCheck"
        assert schema["components"]["schemas"]["HealthCheck"]["properties"] == {
            "message": {"type": "string"}
        }

    @pytest.mark.parametrize("code", ["200", "503"])
    def test_readiness_documents_both_outcomes(self, schema, code):
        response = schema["paths"][READY_URL]["get"]["responses"][code]
        ref = response["content"]["application/json"]["schema"]["$ref"]
        assert ref == "#/components/schemas/Readiness"

    def test_readiness_schema_lists_each_dependency(self, schema):
        components = schema["components"]["schemas"]
        assert set(components["Readiness"]["properties"]) == {"status", "checks"}
        assert set(components["ReadinessChecks"]["properties"]) == {"postgres", "opensearch"}
