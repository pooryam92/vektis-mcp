"""The dev-only mock must answer from fixtures or fail; it never reaches Vektis."""

from __future__ import annotations

import httpx
import pytest

from tests.mock_vektis import FixtureRouter, UnmockedRequest
from vektis_mcp.agb.constants import FORM_URL


def test_fixture_urls_are_served() -> None:
    response = FixtureRouter()(httpx.Request("GET", FORM_URL))

    assert response.status_code == 200


def test_unknown_record_is_the_rendered_404() -> None:
    response = FixtureRouter()(httpx.Request("GET", "https://www.vektis.nl/agb-register/zorgverlener-01999999"))

    assert response.status_code == 404


@pytest.mark.parametrize(
    "method, url",
    [
        ("GET", "https://www.vektis.nl/"),
        ("GET", "https://example.com/agb-register/zorgverlener-01999001"),
        ("POST", "https://www.vektis.nl/agb-register/zorgverlener-01999001"),
    ],
)
def test_requests_without_a_fixture_fail(method: str, url: str) -> None:
    with pytest.raises(UnmockedRequest):
        FixtureRouter()(httpx.Request(method, url))
