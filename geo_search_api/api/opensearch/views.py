from urllib.parse import urlencode

from django.conf import settings
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from drf_spectacular.utils import extend_schema
from drf_spectacular.openapi import OpenApiTypes

from clients.opensearch import OpenSearchClient
from geo_search_api.api.permissions import IsAdmin
from geo_search_api.environments import PossibleEnvironments

# Deployed environments where the proxy may only read from the cluster.
READ_ONLY_ENVIRONMENTS = frozenset(
    {PossibleEnvironments.DEV, PossibleEnvironments.STAGE, PossibleEnvironments.PROD}
)


@extend_schema(deprecated=True, responses=OpenApiTypes.OBJECT)
@api_view(["GET", "POST", "PUT", "DELETE"])
@permission_classes([IsAdmin])
def opensearch(request, url):
    """
    Opensearch proxy requests. Admins only; GET only in dev, stage and prod.
    """
    if request.method != "GET" and settings.CURRENT_ENVIRONMENT in READ_ONLY_ENVIRONMENTS:
        return Response(
            {"detail": f'Method "{request.method}" not allowed.'},
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    params = urlencode(request.GET)
    path = f"{url}?{params}" if params else url
    client = OpenSearchClient()

    if request.method == "POST":
        return client.create(path, request.body)
    if request.method == "PUT":
        return client.update(path, request.body)
    if request.method == "DELETE":
        return client.delete(path, request.body)
    return client.get(path, request.body)
