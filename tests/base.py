"""Shared test plumbing: signing in as a web user and as an API client."""

from django.test import TestCase
from rest_framework.authtoken.models import Token

from .factories import PASSWORD


def username_of(who) -> str:
    """Accept a username, a User or an Employee."""
    if isinstance(who, str):
        return who
    return getattr(who, "username", None) or who.user.username


class AppTestCase(TestCase):
    def login(self, who="emp"):
        """Sign in to the web app as `who`, replacing any earlier session. Fails loudly if it cannot."""
        self.client.logout()
        self.assertTrue(self.client.login(username=username_of(who), password=PASSWORD), f"could not log in as {who}")

    def token_headers(self, who) -> dict:
        """Request headers that authenticate an API call as `who`."""
        user = who if hasattr(who, "username") else who.user
        token, _ = Token.objects.get_or_create(user=user)
        return {"HTTP_AUTHORIZATION": f"Token {token.key}"}
