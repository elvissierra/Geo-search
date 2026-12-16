import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth.models import AnonymousUser
from rest_framework import status
from rest_framework.response import Response
from rest_framework.reverse import reverse

from geo_search_api.api.permissions import IsAdmin
from geo_search_api.environments import PossibleEnvironments
from tests.test_data import TEST_DOC_ID, TEST_INDEX

CLIENT_PATH = "geo_search_api.api.opensearch.views.OpenSearchClient"
# HTTP method -> OpenSearchClient proxy method it is forwarded to
WRITE_METHODS = {"POST": "create", "PUT": "update", "DELETE": "delete"}
ALL_METHODS = {"GET": "get", **WRITE_METHODS}
LOCAL_ENVIRONMENTS = [
    PossibleEnvironments.CI_UNIT_TESTS,
    PossibleEnvironments.LOCAL_UNIT_TESTS,
    PossibleEnvironments.LOCAL_DO_NOT_VALIDATE_TOKEN,
    PossibleEnvironments.LOCAL_VALIDATE_TOKEN,
    PossibleEnvironments.LOCAL_DOCKER,
]
DEPLOYED_ENVIRONMENTS = [
    PossibleEnvironments.DEV,
    PossibleEnvironments.STAGE,
    PossibleEnvironments.PROD,
]
PAYLOAD = {"id": TEST_DOC_ID, "document": {"text": "test"}}


def _send(app, method):
    return app.generic(
        method=method,
        path=reverse("OpenSearch", (TEST_INDEX,)),
        data=json.dumps(PAYLOAD),
        content_type="application/json",
    )


@pytest.fixture
def opensearch_mock():
    with patch(CLIENT_PATH) as client_cls:
        for proxy_method in ALL_METHODS.values():
            getattr(client_cls.return_value, proxy_method).return_value = Response(
                {"data": {"id": TEST_DOC_ID}}, status.HTTP_200_OK
            )
        yield client_cls


class TestOpenSearchProxyAccess:
    @pytest.mark.parametrize("method", ALL_METHODS)
    def test_unauthenticated_request_is_rejected(
        self, method, opensearch_mock, test_app_unauthorized
    ):
        response = _send(test_app_unauthorized, method)
        assert response.status_code == status.HTTP_401_UNAUTHORIZED
        opensearch_mock.assert_not_called()

    @pytest.mark.parametrize("method", ALL_METHODS)
    def test_non_admin_user_is_forbidden(self, method, opensearch_mock, test_app):
        response = _send(test_app, method)
        assert response.status_code == status.HTTP_403_FORBIDDEN
        opensearch_mock.assert_not_called()

    @pytest.mark.parametrize("method", ALL_METHODS)
    def test_user_without_roles_claim_is_forbidden(self, method, opensearch_mock, mocker):
        from rest_framework.test import APIClient

        mocker.patch(
            "geo_search_api.api.authentication.Auth0TokenAuthentication.authenticate",
            return_value=({"id": "no_roles_user", "roles": None}, ""),
        )
        response = _send(APIClient(), method)
        assert response.status_code == status.HTTP_403_FORBIDDEN
        opensearch_mock.assert_not_called()


class TestOpenSearchProxyByEnvironment:
    @pytest.mark.parametrize("environment", LOCAL_ENVIRONMENTS)
    @pytest.mark.parametrize("method,proxy_method", ALL_METHODS.items())
    def test_admin_can_use_every_method_locally(
        self, environment, method, proxy_method, opensearch_mock, test_app_admin, settings
    ):
        settings.CURRENT_ENVIRONMENT = environment
        response = _send(test_app_admin, method)
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["data"]["id"] == TEST_DOC_ID
        getattr(opensearch_mock.return_value, proxy_method).assert_called_once()

    @pytest.mark.parametrize("environment", DEPLOYED_ENVIRONMENTS)
    def test_admin_can_read_when_deployed(
        self, environment, opensearch_mock, test_app_admin, settings
    ):
        settings.CURRENT_ENVIRONMENT = environment
        response = _send(test_app_admin, "GET")
        assert response.status_code == status.HTTP_200_OK
        opensearch_mock.return_value.get.assert_called_once()

    @pytest.mark.parametrize("environment", DEPLOYED_ENVIRONMENTS)
    @pytest.mark.parametrize("method", WRITE_METHODS)
    def test_admin_cannot_write_when_deployed(
        self, environment, method, opensearch_mock, test_app_admin, settings
    ):
        settings.CURRENT_ENVIRONMENT = environment
        response = _send(test_app_admin, method)
        assert response.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
        assert response.json()["detail"] == f'Method "{method}" not allowed.'
        opensearch_mock.assert_not_called()

    def test_query_params_are_forwarded(self, opensearch_mock, test_app_admin):
        url = reverse("OpenSearch", (f"{TEST_INDEX}/_search",))
        response = test_app_admin.get(url, {"size": 5})
        assert response.status_code == status.HTTP_200_OK
        path, _ = opensearch_mock.return_value.get.call_args.args
        assert path == f"{TEST_INDEX}/_search?size=5"


class TestIsAdmin:
    @pytest.mark.parametrize(
        "user,expected",
        [
            ({"id": "a", "roles": ["admin"]}, True),
            ({"id": "a", "roles": ["reader", "admin"]}, True),
            ({"id": "a", "roles": ["reader"]}, False),
            ({"id": "a", "roles": []}, False),
            ({"id": "a", "roles": None}, False),
            ({"id": "a"}, False),
            (AnonymousUser(), False),
            (None, False),
        ],
    )
    def test_has_permission(self, user, expected):
        request = SimpleNamespace(user=user)
        assert IsAdmin().has_permission(request, view=None) is expected
