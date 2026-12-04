from django.test import override_settings
from django.test.runner import DiscoverRunner


class FastPasswordRunner(DiscoverRunner):
    """
    Use a fast password hasher while tests run.

    Every test creates users, and the production hasher is deliberately slow, which made the suite take
    minutes. Nothing in the tests depends on the hashing algorithm. Production and the dev server are
    unaffected because this only applies inside `manage.py test`.
    """

    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        self._fast_hasher = override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
        self._fast_hasher.enable()

    def teardown_test_environment(self, **kwargs):
        self._fast_hasher.disable()
        super().teardown_test_environment(**kwargs)
