from rest_framework.exceptions import APIException


class InvalidTokenException(APIException):
    status_code = 401
    default_detail = "You do not have permission to perform this action."
    default_code = "Invalid Token"


class AuthenticationUnavailableException(APIException):
    status_code = 503
    default_detail = "Authentication is temporarily unavailable, please try again later."
    default_code = "Authentication Unavailable"
