from __future__ import annotations

from fastapi.routing import APIRoute

from saleor_app_stancer.app import app


def test_no_route_path_ends_with_a_slash() -> None:
    """Saleor calls exactly the path the manifest declares, and nothing redirects."""
    offenders = [
        route.path for route in app.routes if isinstance(route, APIRoute) and route.path.endswith("/")
    ]
    assert offenders == []


def test_a_trailing_slash_is_not_redirected() -> None:
    assert app.router.redirect_slashes is False
