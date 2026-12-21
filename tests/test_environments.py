from unittest.mock import patch

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from geo_search_api.environments import (
    INSECURE_LOCAL_SECRET_KEY,
    CIUnitTestsEnvironment,
    DevEnvironment,
    LocalDockerEnvironment,
    LocalDoNotValidateTokenEnvironment,
    LocalUnitTestsEnvironment,
    ProdEnvironment,
    StageEnvironment,
)

MODULE = "geo_search_api.environments"
LOCAL_HOSTS = ["localhost", "0.0.0.0", "127.0.0.1"]
POD_IP = "10.0.0.7"
DEPLOYED_SECRET_KEY = "x" * 50
LOAD_BALANCER_HOST = "geo-search.elb.amazonaws.com"
LOCAL_ENVIRONMENT_CLASSES = [
    CIUnitTestsEnvironment,
    LocalUnitTestsEnvironment,
    LocalDoNotValidateTokenEnvironment,
    LocalDockerEnvironment,
]
DEPLOYED_ENVIRONMENT_CLASSES = [DevEnvironment, StageEnvironment, ProdEnvironment]
SECURITY_VARIABLES = [
    "DJANGO_SECRET_KEY",
    "DJANGO_ALLOWED_HOSTS",
    "CORS_ALLOWED_ORIGINS",
    "AWS_LOAD_BALANCER_URL",
]


class FakeSecretManager:
    """Stands in for AWS Secrets Manager; values are keyed by secret name."""

    aws_region = "us-east-1"
    values = {}

    class DataAboutSecret:
        def __init__(self, secret_arn):
            self.secret_arn = secret_arn

    def add_secret(self, name, data_about_secret):
        pass

    def get_secret(self, name):
        return self.values[name]


@pytest.fixture
def clean_env(monkeypatch):
    for name in SECURITY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    for name in ["AUTH0_DOMAIN", "AUTH0_ISSUER", "AUTH0_API_AUDIENCE"]:
        monkeypatch.setenv(name, name.lower())
    for name in ["DB_HOST", "DB_PORT", "DB_NAME"]:
        monkeypatch.setenv(name, "db")
    monkeypatch.setenv("AWS_OPENSEARCH_HOST", "http://opensearch:9200")
    return monkeypatch


@pytest.fixture
def deployed_env(clean_env):
    for name in [
        "DB_USERNAME",
        "DB_PASSWORD",
        "DJANGO_SECRET_KEY",
        "AWS_OPENSEARCH_HOST",
        "CLOUDWATCH_LOG_GROUP",
        "CLOUDWATCH_STREAM_NAME",
    ]:
        clean_env.setenv(name, f"arn:{name.lower()}")
    clean_env.setenv("AWS_LOAD_BALANCER_URL", f"https://{LOAD_BALANCER_HOST}/")
    clean_env.setattr(
        FakeSecretManager,
        "values",
        {
            "DB_USERNAME": {"Username": "user"},
            "DB_PASSWORD": {"Password": "password"},
            "DJANGO_SECRET_KEY": DEPLOYED_SECRET_KEY,
            "AWS_OPENSEARCH_HOST": "https://opensearch.example.com",
        },
    )
    with patch(f"{MODULE}.SecretManager", FakeSecretManager), patch(
        f"{MODULE}.boto3.client"
    ), patch(f"{MODULE}.socket.gethostname", return_value="pod"), patch(
        f"{MODULE}.socket.gethostbyname", return_value=POD_IP
    ):
        yield clean_env


def _set_secret_key(value):
    FakeSecretManager.values["DJANGO_SECRET_KEY"] = value


class TestSettings:
    def test_allowed_hosts_come_from_the_environment(self):
        assert "*" not in settings.ALLOWED_HOSTS
        assert set(LOCAL_HOSTS) <= set(settings.ALLOWED_HOSTS)

    def test_secret_key_is_set(self):
        assert settings.SECRET_KEY


class TestAuth0JwksSettings:
    def test_defaults(self, clean_env, monkeypatch):
        monkeypatch.delenv("AUTH0_JWKS_CACHE_TTL", raising=False)
        monkeypatch.delenv("AUTH0_JWKS_TIMEOUT", raising=False)
        environment = LocalDockerEnvironment()
        assert environment.auth0_jwks_cache_ttl == 600
        assert environment.auth0_jwks_timeout == 5.0

    def test_values_from_env_are_cast(self, clean_env, monkeypatch):
        monkeypatch.setenv("AUTH0_JWKS_CACHE_TTL", "120")
        monkeypatch.setenv("AUTH0_JWKS_TIMEOUT", "2.5")
        environment = LocalDockerEnvironment()
        assert environment.auth0_jwks_cache_ttl == 120
        assert environment.auth0_jwks_timeout == 2.5

    def test_settings_expose_the_values(self):
        assert isinstance(settings.AUTH0_JWKS_CACHE_TTL, int)
        assert isinstance(settings.AUTH0_JWKS_TIMEOUT, float)


class TestLocalEnvironments:
    @pytest.mark.parametrize("environment_class", LOCAL_ENVIRONMENT_CLASSES)
    def test_insecure_key_only_when_none_is_given(self, clean_env, environment_class):
        assert environment_class().secret_key == INSECURE_LOCAL_SECRET_KEY

    @pytest.mark.parametrize("environment_class", LOCAL_ENVIRONMENT_CLASSES)
    def test_secret_key_from_env(self, clean_env, environment_class):
        clean_env.setenv("DJANGO_SECRET_KEY", "local-key")
        assert environment_class().secret_key == "local-key"

    @pytest.mark.parametrize("environment_class", LOCAL_ENVIRONMENT_CLASSES)
    def test_no_wildcard_or_blank_host_by_default(self, clean_env, environment_class):
        environment = environment_class()
        assert environment.allowed_hosts == LOCAL_HOSTS
        assert environment.cors_allow_all_origins is True
        assert environment.cors_allowed_origins == []

    @pytest.mark.parametrize(
        "load_balancer_url",
        [
            LOAD_BALANCER_HOST,
            f"https://{LOAD_BALANCER_HOST}",
            f"http://{LOAD_BALANCER_HOST}:8080/api/",
            f"  {LOAD_BALANCER_HOST.upper()}  ",
        ],
    )
    def test_load_balancer_url_becomes_a_hostname(self, clean_env, load_balancer_url):
        clean_env.setenv("AWS_LOAD_BALANCER_URL", load_balancer_url)
        assert LocalUnitTestsEnvironment().allowed_hosts == [*LOCAL_HOSTS, LOAD_BALANCER_HOST]

    def test_extra_hosts_are_split_and_trimmed(self, clean_env):
        clean_env.setenv("DJANGO_ALLOWED_HOSTS", " api.example.com, ,.example.org,")
        assert LocalUnitTestsEnvironment().allowed_hosts == [
            *LOCAL_HOSTS,
            "api.example.com",
            ".example.org",
        ]


class TestDeployedEnvironments:
    @pytest.mark.parametrize("environment_class", DEPLOYED_ENVIRONMENT_CLASSES)
    def test_secure_settings(self, deployed_env, environment_class):
        deployed_env.setenv("DJANGO_ALLOWED_HOSTS", "api.example.com")
        deployed_env.setenv(
            "CORS_ALLOWED_ORIGINS", "https://app.example.com, https://admin.example.com"
        )

        environment = environment_class()

        assert environment.secret_key == DEPLOYED_SECRET_KEY
        assert environment.allowed_hosts == [
            *LOCAL_HOSTS,
            LOAD_BALANCER_HOST,
            "api.example.com",
            POD_IP,
        ]
        assert environment.cors_allow_all_origins is False
        assert environment.cors_allowed_origins == [
            "https://app.example.com",
            "https://admin.example.com",
        ]

    def test_no_cross_origin_access_unless_configured(self, deployed_env):
        environment = ProdEnvironment()
        assert environment.cors_allow_all_origins is False
        assert environment.cors_allowed_origins == []

    def test_host_from_allowed_hosts_alone_is_enough(self, deployed_env):
        deployed_env.delenv("AWS_LOAD_BALANCER_URL")
        deployed_env.setenv("DJANGO_ALLOWED_HOSTS", "api.example.com")
        assert ProdEnvironment().allowed_hosts == [*LOCAL_HOSTS, "api.example.com", POD_IP]

    @pytest.mark.parametrize("environment_class", DEPLOYED_ENVIRONMENT_CLASSES)
    @pytest.mark.parametrize("secret", ["", "   ", None, {"key": "value"}])
    def test_missing_secret_key_fails_startup(self, deployed_env, environment_class, secret):
        _set_secret_key(secret)
        with pytest.raises(ImproperlyConfigured, match="DJANGO_SECRET_KEY must point"):
            environment_class()

    @pytest.mark.parametrize("secret", [INSECURE_LOCAL_SECRET_KEY, "django-insecure-abc"])
    def test_insecure_secret_key_fails_startup(self, deployed_env, secret):
        _set_secret_key(secret)
        with pytest.raises(ImproperlyConfigured, match="insecure development key"):
            ProdEnvironment()

    def test_secret_key_arn_is_required(self, deployed_env):
        deployed_env.delenv("DJANGO_SECRET_KEY")
        with pytest.raises(ImproperlyConfigured, match="DJANGO_SECRET_KEY"):
            ProdEnvironment()

    @pytest.mark.parametrize("load_balancer_url", ["", "   ", "https://"])
    def test_no_public_host_fails_startup(self, deployed_env, load_balancer_url):
        deployed_env.setenv("AWS_LOAD_BALANCER_URL", load_balancer_url)
        with pytest.raises(ImproperlyConfigured, match="AWS_LOAD_BALANCER_URL or DJANGO_ALLOWED"):
            ProdEnvironment()

    @pytest.mark.parametrize("hosts", ["*", "api.example.com,*"])
    def test_wildcard_host_fails_startup(self, deployed_env, hosts):
        deployed_env.setenv("DJANGO_ALLOWED_HOSTS", hosts)
        with pytest.raises(ImproperlyConfigured, match="DJANGO_ALLOWED_HOSTS may not"):
            ProdEnvironment()

    def test_wildcard_load_balancer_host_fails_startup(self, deployed_env):
        deployed_env.setenv("AWS_LOAD_BALANCER_URL", "*")
        with pytest.raises(ImproperlyConfigured, match="may not contain the '\\*' wildcard"):
            ProdEnvironment()

    def test_wildcard_cors_origin_fails_startup(self, deployed_env):
        deployed_env.setenv("CORS_ALLOWED_ORIGINS", "https://app.example.com,*")
        with pytest.raises(ImproperlyConfigured, match="CORS_ALLOWED_ORIGINS may not"):
            ProdEnvironment()
