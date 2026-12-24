import logging

from django.db import connection
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from clients.opensearch import OpenSearchClient
from .serializers import (
    CHECK_OK,
    CHECK_UNAVAILABLE,
    HealthCheckSerializer,
    ReadinessSerializer,
)

logger = logging.getLogger(__name__)

# Seconds the OpenSearch ping may take. Kept well under a probe's timeout, so a slow cluster
# makes the probe get a 503 instead of timing out.
OPENSEARCH_PING_TIMEOUT = 2


def check_postgres() -> bool:
    """Whether the default database answers `SELECT 1`."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            return cursor.fetchone() == (1,)
    except Exception:  # a readiness check must answer 503, never raise
        logger.exception("Readiness check: postgres is unavailable")
        return False


def check_opensearch() -> bool:
    """Whether the OpenSearch cluster answers a ping within OPENSEARCH_PING_TIMEOUT seconds."""
    try:
        reachable = OpenSearchClient().ping(timeout=OPENSEARCH_PING_TIMEOUT)
    except Exception:  # e.g. a misconfigured host makes the client constructor raise
        logger.exception("Readiness check: opensearch client could not be created")
        return False
    if not reachable:
        logger.error("Readiness check: opensearch did not answer the ping")
    return reachable


class HealthCheckView(APIView):
    @extend_schema(responses=HealthCheckSerializer)
    def get(self, request):
        """
        Get request to check connection
        """
        return Response(data={"message": "OK"}, status=status.HTTP_200_OK)


class HealthCheckClusterView(APIView):
    """
    Liveness: answers as long as the process serves requests, without touching any dependency,
    so an outage of postgres or opensearch never gets healthy pods restarted.
    """

    authentication_classes = []  # disables authentication

    @extend_schema(responses=HealthCheckSerializer)
    def get(self, request):
        """
        Get request to check connection
        """
        return Response(data={"message": "OK"}, status=status.HTTP_200_OK)


class ReadinessCheckView(APIView):
    """
    Readiness: 200 only when postgres and opensearch both answer, otherwise 503, so the pod is
    taken out of the load balancer until its dependencies are back.
    """

    authentication_classes = []  # probes carry no token
    permission_classes = []

    @extend_schema(responses={200: ReadinessSerializer, 503: ReadinessSerializer})
    def get(self, request):
        """
        Check that postgres and opensearch are reachable
        """
        checks = {
            "postgres": CHECK_OK if check_postgres() else CHECK_UNAVAILABLE,
            "opensearch": CHECK_OK if check_opensearch() else CHECK_UNAVAILABLE,
        }
        ready = all(state == CHECK_OK for state in checks.values())
        return Response(
            data={"status": CHECK_OK if ready else CHECK_UNAVAILABLE, "checks": checks},
            status=status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE,
        )
