import pytest


@pytest.fixture(autouse=True)
def no_requests_to_other_services(monkeypatch):
    """Fail a test that would call a real service. Such calls must be patched."""

    def refuse(self, method, url, **kwargs):
        raise AssertionError(f'A test tried to call {method} {url}')

    monkeypatch.setattr('requests.sessions.Session.request', refuse)


@pytest.fixture(autouse=True)
def responses_match_the_api_description(monkeypatch):
    """Fail a test if the API answers in another way than the OpenAPI description says."""
    from rest_framework.test import APIClient

    from ecommerce_api.tests.contract import check_response

    request = APIClient.request

    def checked_request(self, **kwargs):
        response = request(self, **kwargs)
        check_response(kwargs['REQUEST_METHOD'], kwargs['PATH_INFO'], response)
        return response

    monkeypatch.setattr(APIClient, 'request', checked_request)
