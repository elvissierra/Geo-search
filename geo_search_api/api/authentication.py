import json
import logging
import threading
import time

import jwt
import requests
from django.conf import settings
from jwt.exceptions import DecodeError
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from geo_search_api.api.exceptions import (
    AuthenticationUnavailableException,
    InvalidTokenException,
)

logger = logging.getLogger(__name__)

JWKS_PATH = ".well-known/jwks.json"
# Minimum seconds between two JWKS fetch attempts (see JwksCache).
JWKS_MIN_REFRESH_INTERVAL = 30


class JwksError(Exception):
    """The JWKS document could not be fetched or parsed."""


class JwksCache:
    """
    Process-wide cache of the Auth0 signing keys, keyed by key id.

    Keys are fetched with a timeout and kept for AUTH0_JWKS_CACHE_TTL seconds. A token whose key id
    is not cached triggers a refetch (key rotation). Fetch attempts are at least
    JWKS_MIN_REFRESH_INTERVAL seconds apart, so neither unknown key ids nor an Auth0 outage turn
    every request into a call to Auth0. If a refetch fails, the keys already cached keep being
    used; if no fetch has ever succeeded, authentication answers 503.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self.clear()

    def clear(self):
        self._keys = {}
        self._fetched_at = None
        self._last_attempt_at = None

    def get_key(self, kid):
        with self._lock:
            now = time.monotonic()
            stale = self._is_expired(now) or kid not in self._keys
            if stale and self._can_refresh(now):
                self._refresh(now)
            if self._fetched_at is None:
                raise AuthenticationUnavailableException()
            return self._keys.get(kid)

    def _is_expired(self, now):
        return self._fetched_at is None or now - self._fetched_at >= settings.AUTH0_JWKS_CACHE_TTL

    def _can_refresh(self, now):
        return (
            self._last_attempt_at is None
            or now - self._last_attempt_at >= JWKS_MIN_REFRESH_INTERVAL
        )

    def _refresh(self, now):
        self._last_attempt_at = now
        try:
            keys = self._fetch()
        except JwksError as error:
            logger.warning("Could not refresh Auth0 signing keys: %s", error)
            return
        self._keys = keys
        self._fetched_at = now

    @staticmethod
    def _fetch():
        try:
            response = requests.get(
                settings.AUTH0_DOMAIN + JWKS_PATH, timeout=settings.AUTH0_JWKS_TIMEOUT
            )
            response.raise_for_status()
            jwks = response.json()
            return {
                key["kid"]: jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(key))
                for key in jwks["keys"]
                if "kid" in key
            }
        except (
            requests.RequestException,
            jwt.PyJWTError,
            ValueError,
            KeyError,
            TypeError,
        ) as error:
            raise JwksError(f"{type(error).__name__}: {error}") from error


jwks_cache = JwksCache()


class Auth0TokenAuthentication(BaseAuthentication):
    """
    Auth0 token based authentication.
    Clients should authenticate by passing the token key in the 'Authorization'
    HTTP header, starting with the string 'Bearer '.  For example:
        Authorization: Bearer <token data>
    """

    keyword = "Bearer"
    err_msg = "Authentication failed"

    def authenticate(self, request):
        """
        Authentication function which is called before any request to API
        """
        auth = get_authorization_header(request).split()

        if not auth or auth[0].lower() != self.keyword.lower().encode():
            raise InvalidTokenException(self.err_msg)

        if len(auth) != 2:
            raise InvalidTokenException(self.err_msg)
        token = auth[1]
        return self.authenticate_credentials(token)

    def authenticate_credentials(self, token):
        """
        Authenticator for token.
        Returns user information and token.
        """
        payload, is_valid = self.validate_token(token)
        if not is_valid:
            raise InvalidTokenException(self.err_msg)
        sub = payload.get("sub")
        user_info = {
            "id": sub.split("|")[1] if sub else "",
            "roles": payload.get("permissions"),
        }
        return user_info, token

    def validate_token(self, token):
        """
        Check that auth0 token is valid for given domain and audience.
        The signing key comes from the cached Auth0 JWKS.
        """
        try:
            unverified_header = jwt.get_unverified_header(token)
        except DecodeError:
            return {}, False
        kid = unverified_header.get("kid")
        if not kid:
            return {}, False
        public_key = jwks_cache.get_key(kid)
        if public_key is not None:
            return self.decode_token(token, public_key)
        return {}, False

    @staticmethod
    def decode_token(token, public_key):
        """
        Decode the token and match metadata.
        :param token: Auth token
        :param public_key: Public key got from auth0
        """
        try:
            payload = jwt.decode(
                token,
                public_key,
                algorithms=settings.AUTH0_ALGORITHMS,
                audience=settings.AUTH0_API_AUDIENCE,
                issuer=settings.AUTH0_ISSUER,
            )
            return payload, True
        except jwt.ExpiredSignatureError:
            raise InvalidTokenException("Token is expired") from jwt.ExpiredSignatureError
        except jwt.InvalidIssuerError:
            raise InvalidTokenException(
                "Incorrect claims, please check issuer"
            ) from jwt.InvalidIssuerError
        except jwt.InvalidAudienceError:
            raise InvalidTokenException(
                "Incorrect claims, please check audience"
            ) from jwt.InvalidAudienceError
        except Exception:
            raise InvalidTokenException("Unable to parse authentication") from Exception
