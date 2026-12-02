from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler


def exception_handler(exc, context):
    """Service-layer ValidationErrors become 400s with the same wording the web UI shows."""
    if isinstance(exc, DjangoValidationError):
        messages = exc.messages
        return Response({"detail": "; ".join(messages), "errors": messages}, status=400)
    return drf_exception_handler(exc, context)
