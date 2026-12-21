import time

import jwt
import pytest
import requests

from geo_search_api.api import authentication
from geo_search_api.api.authentication import (
    JWKS_MIN_REFRESH_INTERVAL,
    Auth0TokenAuthentication,
    jwks_cache,
)
from geo_search_api.api.exceptions import (
    AuthenticationUnavailableException,
    InvalidTokenException,
)

BAD_TOKEN = """
eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCIsImtpZCI6ImtpZCJ9.
eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkpvaG4gRG9lIiwiaWF0IjoxNTE2MjM5MDIyfQ.
TRNreu-GjJRGdRUlQTWBAGpBrqhywP3g_W-UPc-wnvE
"""
RSA_N = """
tSKfSeI0fukRIX38AHlKB1YPpX8PUYN2JdvfM-XjNmLfU1M74N0VmdzIX95sneQGO9kC2xMIE-AIlt52Yf_KgBZggAlS9Y0Vx8
DsSL2HvOjguAdXir3vYLvAyyHin_mUisJOqccFKChHKjnk0uXy_38-1r17_cYTp76brKpU1I4kM20M__dbvLBWjfzyw9ehufr7
4aVwr-0xJfsBVr2oaQFww_XHGz69Q7yHK6DbxYO4w4q2sIfcC4pT8XTPHo4JZ2M733Ea8a7HxtZS563_mhhRZLU5aynQpwaVv2
U--CL6EvGt8TlNZOkeRv8wz-Rt8B70jzoRpVK36rR-pHKlXhMGT619v82LneTdsqA25Wi2Ld_c0niuul24A6-aaj2u9SWbxA9L
mVtFntvNbRaHXE1SLpLPoIp8uppGF02Nz2v3ld8gCnTTWfq_BQ80Qy8e0coRRABECZrjIMzHEg6MloRDy4na0pRQv61VogqRKD
U2r3_VezFPQDb3ciYsZjWBr3HpNOkUjTrvLmFyOE9Q5R_qQGmc6BYtfk5rn7iIfXlkJAZHXhBy-ElBuiBM-YSkFM7dH92sSIoZ
05V4MP09Xcppx7kdwsJy72Sust9Hnd9B7V35YnVF6W791lVHnenhCJOziRmkH4xLLbPkaST2Ks3IHH7tVltM6NsRk3jNdVM
"""
JWKS_URL = "test_domain/.well-known/jwks.json"
CACHE_TTL = 600
FETCH_TIMEOUT = 2.5
HEADERS = {
    "kty": "RSA",
    "kid": "kid",
}
PAYLOAD = {
    "iss": "test_issuer/",
    "aud": "test_audience",
    "iat": 1614698924,
    "exp": time.time() + 1000,
}


def jwk(kid="kid"):
    return {
        "n": "".join(RSA_N.splitlines()),
        "e": "AQAB",
        "kty": "RSA",
        "kid": kid,
        "use": "sig",
    }


def jwks_response(mocker, *kids):
    response = mocker.Mock()
    response.json.return_value = {"keys": [jwk(kid) for kid in kids]}
    return response


def make_request(authorization):
    class Request:
        META = {"HTTP_AUTHORIZATION": authorization}

    return Request


@pytest.fixture(autouse=True)
def clear_jwks_cache():
    jwks_cache.clear()
    yield
    jwks_cache.clear()


@pytest.fixture
def mock_settings(settings):
    settings.AUTH0_DOMAIN = "test_domain/"
    settings.AUTH0_ISSUER = "test_issuer/"
    settings.AUTH0_API_AUDIENCE = "test_audience"
    settings.AUTH0_JWKS_CACHE_TTL = CACHE_TTL
    settings.AUTH0_JWKS_TIMEOUT = FETCH_TIMEOUT
    return settings


@pytest.fixture
def private_key():
    with open("tests/keys/private_key", "rb") as prv_file:
        private_key = prv_file.read()
    return private_key


@pytest.fixture
def clock(mocker):
    """Controls the monotonic clock the JWKS cache reads."""
    mocked_time = mocker.patch("geo_search_api.api.authentication.time")
    mocked_time.monotonic.return_value = 1000.0
    return mocked_time.monotonic


@pytest.fixture
def jwks_get(mocker):
    """Patches the JWKS fetch; by default Auth0 serves the key with id "kid"."""
    return mocker.patch(
        "geo_search_api.api.authentication.requests.get",
        return_value=jwks_response(mocker, "kid"),
    )


@pytest.fixture
def mock_response(jwks_get):
    return jwks_get


def bearer(private_key, kid="kid", payload=None):
    token = jwt.encode(
        payload=payload or PAYLOAD,
        key=private_key,
        headers={**HEADERS, "kid": kid},
        algorithm="RS256",
    )
    return make_request("Bearer {}".format(token)), token


def test_auth0_token_authentication_fail_if_no_auth_provided(mock_settings):
    auth = Auth0TokenAuthentication()
    with pytest.raises(InvalidTokenException) as ex:
        auth.authenticate(make_request("Bearer"))
    assert str(ex.value) == "Authentication failed"


def test_auth0_token_authentication_fail_if_empty_auth_provided(mock_settings):
    auth = Auth0TokenAuthentication()
    with pytest.raises(InvalidTokenException):
        auth.authenticate(make_request(""))


def test_auth0_token_authentication_fail_if_wrong_format_auth_provided(mock_settings):
    auth = Auth0TokenAuthentication()
    with pytest.raises(InvalidTokenException) as ex:
        auth.authenticate(make_request("Bearer test test"))
    assert str(ex.value) == "Authentication failed"


def test_auth0_token_authentication_fail_if_wrong_token_provided(mock_settings, jwks_get):
    auth = Auth0TokenAuthentication()
    with pytest.raises(InvalidTokenException):
        auth.authenticate(make_request("Bearer test_token"))
    jwks_get.assert_not_called()


def test_auth0_token_authentication_positive_scenario(private_key, mock_settings, mock_response):
    auth = Auth0TokenAuthentication()
    request, token = bearer(private_key)
    assert auth.authenticate(request) == ({"id": "", "roles": None}, token.encode())


def test_auth0_token_authentication_returns_user_id_and_roles(
    private_key, mock_settings, mock_response
):
    auth = Auth0TokenAuthentication()
    payload = {**PAYLOAD, "sub": "auth0|user-1", "permissions": ["admin"]}
    request, token = bearer(private_key, payload=payload)
    assert auth.authenticate(request) == ({"id": "user-1", "roles": ["admin"]}, token.encode())


def test_auth0_token_authentication_fail_if_token_is_expired(
    private_key, mock_settings, mock_response
):
    auth = Auth0TokenAuthentication()
    request, _ = bearer(private_key, payload={**PAYLOAD, "exp": time.time() - 10})
    with pytest.raises(InvalidTokenException) as ex:
        auth.authenticate(request)
    assert str(ex.value) == "Token is expired"


def test_auth0_token_authentication_fail_if_issuer_is_wrong(
    mock_settings, private_key, mock_response
):
    auth = Auth0TokenAuthentication()
    request, _ = bearer(private_key.decode(), payload={**PAYLOAD, "iss": "another_test"})
    with pytest.raises(InvalidTokenException) as ex:
        auth.authenticate(request)
    assert str(ex.value) == "Incorrect claims, please check issuer"


def test_auth0_token_authentication_fail_if_audience_is_wrong(
    mock_settings, private_key, mock_response
):
    auth = Auth0TokenAuthentication()
    request, _ = bearer(private_key.decode(), payload={**PAYLOAD, "aud": "another_test"})
    with pytest.raises(InvalidTokenException) as ex:
        auth.authenticate(request)
    assert str(ex.value) == "Incorrect claims, please check audience"


def test_auth0_token_authentication_fail_if_token_is_in_wrong_format(
    mock_settings, private_key, mock_response
):
    auth = Auth0TokenAuthentication()
    request = make_request("Bearer {}".format("".join(BAD_TOKEN.splitlines())))
    with pytest.raises(InvalidTokenException) as ex:
        auth.authenticate(request)
    assert str(ex.value) == "Unable to parse authentication"


def test_auth0_token_authentication_fail_if_token_has_another_id(
    mocker, mock_settings, private_key, jwks_get
):
    auth = Auth0TokenAuthentication()
    jwks_get.return_value = jwks_response(mocker, "another_id")
    request, _ = bearer(private_key)
    with pytest.raises(InvalidTokenException) as ex:
        auth.authenticate(request)
    assert str(ex.value) == "Authentication failed"


def test_auth0_token_authentication_fail_if_token_has_no_key_id(
    mock_settings, private_key, jwks_get
):
    auth = Auth0TokenAuthentication()
    token = jwt.encode(payload=PAYLOAD, key=private_key, algorithm="RS256")
    with pytest.raises(InvalidTokenException) as ex:
        auth.authenticate(make_request("Bearer {}".format(token)))
    assert str(ex.value) == "Authentication failed"
    jwks_get.assert_not_called()


class TestJwksCache:
    def test_fetch_uses_the_jwks_url_and_a_timeout(self, mock_settings, private_key, jwks_get):
        Auth0TokenAuthentication().authenticate(bearer(private_key)[0])
        jwks_get.assert_called_once_with(JWKS_URL, timeout=FETCH_TIMEOUT)

    def test_keys_are_reused_within_the_ttl(self, mock_settings, private_key, jwks_get, clock):
        auth = Auth0TokenAuthentication()
        for _ in range(3):
            auth.authenticate(bearer(private_key)[0])
            clock.return_value += CACHE_TTL / 4
        assert jwks_get.call_count == 1

    def test_cache_is_shared_between_authenticator_instances(
        self, mock_settings, private_key, jwks_get
    ):
        Auth0TokenAuthentication().authenticate(bearer(private_key)[0])
        Auth0TokenAuthentication().authenticate(bearer(private_key)[0])
        assert jwks_get.call_count == 1

    def test_keys_are_refetched_after_the_ttl(self, mock_settings, private_key, jwks_get, clock):
        auth = Auth0TokenAuthentication()
        auth.authenticate(bearer(private_key)[0])
        clock.return_value += CACHE_TTL
        auth.authenticate(bearer(private_key)[0])
        assert jwks_get.call_count == 2

    def test_ttl_is_read_from_settings(self, mock_settings, private_key, jwks_get, clock):
        mock_settings.AUTH0_JWKS_CACHE_TTL = 60
        auth = Auth0TokenAuthentication()
        auth.authenticate(bearer(private_key)[0])
        clock.return_value += 60
        auth.authenticate(bearer(private_key)[0])
        assert jwks_get.call_count == 2

    def test_unknown_key_id_refetches_once_to_pick_up_a_rotated_key(
        self, mocker, mock_settings, private_key, jwks_get, clock
    ):
        auth = Auth0TokenAuthentication()
        auth.authenticate(bearer(private_key)[0])
        jwks_get.return_value = jwks_response(mocker, "kid", "rotated")
        clock.return_value += JWKS_MIN_REFRESH_INTERVAL

        user, _ = auth.authenticate(bearer(private_key, kid="rotated")[0])

        assert user == {"id": "", "roles": None}
        assert jwks_get.call_count == 2

    def test_unknown_key_ids_cannot_force_a_fetch_per_request(
        self, mock_settings, private_key, jwks_get, clock
    ):
        auth = Auth0TokenAuthentication()
        auth.authenticate(bearer(private_key)[0])
        for i in range(5):
            clock.return_value += 1
            with pytest.raises(InvalidTokenException):
                auth.authenticate(bearer(private_key, kid=f"made-up-{i}")[0])
        assert jwks_get.call_count == 1

        clock.return_value += JWKS_MIN_REFRESH_INTERVAL
        with pytest.raises(InvalidTokenException):
            auth.authenticate(bearer(private_key, kid="made-up-again")[0])
        assert jwks_get.call_count == 2

    def test_known_keys_still_work_while_unknown_ones_are_rate_limited(
        self, mock_settings, private_key, jwks_get, clock
    ):
        auth = Auth0TokenAuthentication()
        auth.authenticate(bearer(private_key)[0])
        with pytest.raises(InvalidTokenException):
            auth.authenticate(bearer(private_key, kid="made-up")[0])
        auth.authenticate(bearer(private_key)[0])
        assert jwks_get.call_count == 1

    @pytest.mark.parametrize(
        "failure",
        [
            requests.Timeout("read timed out"),
            requests.ConnectionError("connection refused"),
            requests.HTTPError("503 Server Error"),
        ],
    )
    def test_stale_keys_are_used_when_a_refetch_fails(
        self, mock_settings, private_key, jwks_get, clock, failure
    ):
        auth = Auth0TokenAuthentication()
        auth.authenticate(bearer(private_key)[0])
        clock.return_value += CACHE_TTL
        jwks_get.side_effect = failure

        user, _ = auth.authenticate(bearer(private_key)[0])

        assert user == {"id": "", "roles": None}
        assert jwks_get.call_count == 2

    def test_failed_refetches_are_rate_limited_too(
        self, mock_settings, private_key, jwks_get, clock
    ):
        auth = Auth0TokenAuthentication()
        auth.authenticate(bearer(private_key)[0])
        clock.return_value += CACHE_TTL
        jwks_get.side_effect = requests.Timeout()
        auth.authenticate(bearer(private_key)[0])
        clock.return_value += 1
        auth.authenticate(bearer(private_key)[0])
        assert jwks_get.call_count == 2

    def test_cache_recovers_after_a_failed_refetch(
        self, mocker, mock_settings, private_key, jwks_get, clock
    ):
        auth = Auth0TokenAuthentication()
        auth.authenticate(bearer(private_key)[0])
        clock.return_value += CACHE_TTL
        jwks_get.side_effect = requests.Timeout()
        auth.authenticate(bearer(private_key)[0])

        jwks_get.side_effect = None
        jwks_get.return_value = jwks_response(mocker, "kid", "rotated")
        clock.return_value += JWKS_MIN_REFRESH_INTERVAL
        auth.authenticate(bearer(private_key, kid="rotated")[0])
        assert jwks_get.call_count == 3

    def test_no_keys_ever_fetched_answers_503(self, mock_settings, private_key, jwks_get):
        jwks_get.side_effect = requests.Timeout("read timed out")
        with pytest.raises(AuthenticationUnavailableException) as ex:
            Auth0TokenAuthentication().authenticate(bearer(private_key)[0])
        assert ex.value.status_code == 503

    def test_http_error_status_is_a_failed_fetch(
        self, mocker, mock_settings, private_key, jwks_get
    ):
        response = jwks_response(mocker, "kid")
        response.raise_for_status.side_effect = requests.HTTPError("500 Server Error")
        jwks_get.return_value = response
        with pytest.raises(AuthenticationUnavailableException):
            Auth0TokenAuthentication().authenticate(bearer(private_key)[0])
        response.json.assert_not_called()

    @pytest.mark.parametrize(
        "body",
        [ValueError("not json"), {"no_keys": []}, {"keys": None}, {"keys": [{"kid": "kid"}]}],
    )
    def test_malformed_jwks_is_a_failed_fetch(
        self, mocker, mock_settings, private_key, jwks_get, body
    ):
        response = mocker.Mock()
        if isinstance(body, Exception):
            response.json.side_effect = body
        else:
            response.json.return_value = body
        jwks_get.return_value = response
        with pytest.raises(AuthenticationUnavailableException):
            Auth0TokenAuthentication().authenticate(bearer(private_key)[0])

    def test_keys_without_a_key_id_are_skipped(self, mocker, mock_settings, private_key, jwks_get):
        response = jwks_response(mocker, "kid")
        response.json.return_value["keys"].insert(0, {k: v for k, v in jwk().items() if k != "kid"})
        jwks_get.return_value = response
        Auth0TokenAuthentication().authenticate(bearer(private_key)[0])

    def test_failed_fetch_is_logged(self, mock_settings, private_key, jwks_get, caplog):
        jwks_get.side_effect = requests.Timeout("read timed out")
        with pytest.raises(AuthenticationUnavailableException):
            Auth0TokenAuthentication().authenticate(bearer(private_key)[0])
        assert "Could not refresh Auth0 signing keys: Timeout: read timed out" in caplog.text

    def test_empty_key_set_is_a_401_not_a_503(self, mocker, mock_settings, private_key, jwks_get):
        jwks_get.return_value = jwks_response(mocker)
        with pytest.raises(InvalidTokenException):
            Auth0TokenAuthentication().authenticate(bearer(private_key)[0])

    def test_clear_forgets_the_keys(self, mock_settings, private_key, jwks_get):
        Auth0TokenAuthentication().authenticate(bearer(private_key)[0])
        authentication.jwks_cache.clear()
        Auth0TokenAuthentication().authenticate(bearer(private_key)[0])
        assert jwks_get.call_count == 2
