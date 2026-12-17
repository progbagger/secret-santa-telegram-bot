import asyncio
import base64
import json
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import pytest
from aiohttp import web
from hamcrest import assert_that, contains_exactly, equal_to, has_entries

from tests.functional.http_support import run_process, serve_http

SECRET = "test-client-secret"
ERROR_MARKER = "private backend response marker"
PROBE = Path(__file__).with_name("backend_probe.py")


class BackendFakes:
    def __init__(self) -> None:
        self.issuer_calls: list[tuple[str, str, str | None, str]] = []
        self.api_calls: list[tuple[str, str, str | None, dict[str, str]]] = []
        self.issuer_reply: Callable[[web.Request], Awaitable[web.Response]] = self.issue_token
        self.api_reply: Callable[[str | None, str], Awaitable[web.Response]] = self.register_user
        self.issuer_url = ""
        self.api_url = ""

    async def issuer(self, request: web.Request) -> web.Response:
        form = await request.post() if request.method == "POST" else {}
        self.issuer_calls.append(
            (request.method, request.path, request.headers.get("Authorization"), str(form.get("grant_type", "")))
        )
        return await self.issuer_reply(request)

    async def issue_token(self, _: web.Request) -> web.Response:
        return web.json_response(
            {"access_token": f"token-{len(self.issuer_calls)}", "token_type": "Bearer", "expires_in": 10}
        )

    async def api(self, request: web.Request) -> web.Response:
        authorization = request.headers.get("Authorization")
        body = await request.json()
        self.api_calls.append((request.method, request.path, authorization, body))
        return await self.api_reply(authorization, body["login"])

    @staticmethod
    async def register_user(_: str | None, login: str) -> web.Response:
        return web.json_response(
            {
                "id": 71,
                "login": login,
                "display_name": None,
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
            },
            status=201,
        )

    async def probe(self, *waves: tuple[float, list[str]], timeout: float = 3.0) -> list[list[dict[str, object]]]:
        options = {
            "issuer": self.issuer_url,
            "backend": self.api_url,
            "secret": SECRET,
            "timeout": timeout,
            "waves": [{"at": moment, "logins": logins} for moment, logins in waves],
        }
        async with run_process([sys.executable, str(PROBE)]) as process:
            output, _ = await asyncio.wait_for(process.communicate(json.dumps(options).encode()), timeout=12)
        assert process.returncode == 0, output.decode()
        assert SECRET.encode() not in output
        assert b"token-1" not in output
        assert ERROR_MARKER.encode() not in output
        return json.loads(output)


@pytest.fixture
async def services() -> AsyncIterator[BackendFakes]:
    fakes = BackendFakes()
    async with serve_http(fakes.issuer) as issuer_url, serve_http(fakes.api) as api_url:
        fakes.issuer_url = issuer_url
        fakes.api_url = api_url
        yield fakes


def expected_issuer_call() -> tuple[str, str, str, str]:
    basic = base64.b64encode(f"bot:{SECRET}".encode()).decode()
    return "POST", "/token", f"Basic {basic}", "client_credentials"


async def test_registers_through_generated_sdk_and_reuses_the_service_token(services: BackendFakes) -> None:
    # arrange
    logins = ["telegram:100", "telegram:200"]

    # act
    results = await services.probe((0, logins[:1]), (1, logins[1:]))

    # assert
    assert_that(results, equal_to([[{"id": 71, "login": login, "display_name": None}] for login in logins]))
    assert_that(services.issuer_calls, contains_exactly(expected_issuer_call()))
    assert_that(
        services.api_calls,
        equal_to([("POST", "/api/v1/users", "Bearer token-1", {"login": login}) for login in logins]),
    )


async def test_concurrent_requests_refresh_the_expired_token_once(services: BackendFakes) -> None:
    # arrange
    setup_login = "telegram:100"
    next_logins = ["telegram:200", "telegram:300", "telegram:400"]

    # act
    results = await services.probe((0, [setup_login]), (10, next_logins))

    # assert
    assert_that(services.issuer_calls, contains_exactly(expected_issuer_call(), expected_issuer_call()))
    assert_that([call[2] for call in services.api_calls], equal_to(["Bearer token-1"] + ["Bearer token-2"] * 3))
    assert_that([user["login"] for user in results[1]], equal_to(next_logins))


async def test_concurrent_bearer_rejections_share_a_refresh_and_replay_each_request(services: BackendFakes) -> None:
    # arrange
    both_requests_received = asyncio.Event()
    first_attempts = 0

    async def reject_old_token(authorization: str | None, login: str) -> web.Response:
        nonlocal first_attempts
        if authorization == "Bearer token-1":
            first_attempts += 1
            if first_attempts == 2:
                both_requests_received.set()
            await asyncio.wait_for(both_requests_received.wait(), timeout=5)
            return web.Response(status=401, headers={"WWW-Authenticate": "Bearer"}, text=ERROR_MARKER)
        return await services.register_user(authorization, login)

    services.api_reply = reject_old_token
    logins = ["telegram:100", "telegram:200"]

    # act
    results = await services.probe((0, logins))

    # assert
    assert_that([user["login"] for user in results[0]], equal_to(logins))
    assert_that(services.issuer_calls, contains_exactly(expected_issuer_call(), expected_issuer_call()))
    assert_that(
        sorted((method, path, auth, body["login"]) for method, path, auth, body in services.api_calls),
        equal_to([("POST", "/api/v1/users", f"Bearer token-{token}", login) for token in (1, 2) for login in logins]),
    )


@pytest.mark.parametrize(
    ("status", "challenge", "attempts"),
    [(401, "Bearer", 2), (401, "Basic", 1), (503, None, 1)],
)
async def test_limits_retries_to_one_for_the_bearer_challenge(
    services: BackendFakes, status: int, challenge: str | None, attempts: int
) -> None:
    # arrange
    async def reject_request(_: str | None, __: str) -> web.Response:
        headers = {"WWW-Authenticate": challenge} if challenge is not None else None
        return web.Response(status=status, headers=headers, text=ERROR_MARKER)

    services.api_reply = reject_request

    # act
    ((error,),) = await services.probe((0, ["telegram:100"]))

    # assert
    assert_that(error, has_entries(status=status))
    assert len(services.issuer_calls) == attempts
    assert len(services.api_calls) == attempts


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"access_token": "not valid", "expires_in": 10, "token_type": "Bearer"},
        {"access_token": "token-1", "expires_in": True, "token_type": "Bearer"},
    ],
)
async def test_rejects_malformed_issuer_responses(services: BackendFakes, payload: object) -> None:
    # arrange
    async def malformed_token(_: web.Request) -> web.Response:
        if payload is None:
            return web.Response(text=ERROR_MARKER, content_type="application/json")
        return web.json_response(payload)

    services.issuer_reply = malformed_token

    # act
    ((error,),) = await services.probe((0, ["telegram:100"]))

    # assert
    assert_that(error, has_entries(status=None))
    assert "сервис" in str(error["error"]).lower()
    assert not services.api_calls


async def test_issuer_unavailability_stops_before_the_backend_request(services: BackendFakes) -> None:
    # arrange
    async def unavailable_issuer(_: web.Request) -> web.Response:
        return web.Response(status=503, text=ERROR_MARKER)

    services.issuer_reply = unavailable_issuer

    # act
    ((error,),) = await services.probe((0, ["telegram:100"]))

    # assert
    assert_that(error, has_entries(status=None, error="Сервис выдачи токенов вернул HTTP 503"))
    assert_that(services.issuer_calls, contains_exactly(expected_issuer_call()))
    assert not services.api_calls


async def test_times_out_without_resending_an_unconfirmed_post(services: BackendFakes) -> None:
    # arrange
    release = asyncio.Event()

    async def stall_backend(_: str | None, __: str) -> web.Response:
        await release.wait()
        return web.Response(text=ERROR_MARKER)

    services.api_reply = stall_backend

    # act
    try:
        ((error,),) = await services.probe((0, ["telegram:100"]), timeout=0.25)
    finally:
        release.set()

    # assert
    assert_that(error, has_entries(status=None, error="API бэкенда недоступен или не ответил вовремя"))
    assert len(services.api_calls) == 1


async def test_transport_disconnect_does_not_resend_a_post(services: BackendFakes) -> None:
    # arrange
    requests = []

    async def disconnect(request: web.Request) -> web.Response:
        requests.append(await request.json())
        assert request.transport is not None
        request.transport.abort()
        return web.Response(status=500)

    async with serve_http(disconnect) as backend_url:
        services.api_url = backend_url

        # act
        ((error,),) = await services.probe((0, ["telegram:100"]))

    # assert
    assert_that(error, has_entries(status=None, error="Не удалось отправить запрос к API бэкенда"))
    assert_that(requests, contains_exactly({"login": "telegram:100"}))


@pytest.mark.parametrize("redirect_from", ["issuer", "backend"])
async def test_does_not_follow_redirects_from_either_service(services: BackendFakes, redirect_from: str) -> None:
    # arrange
    redirected_requests = []

    async def redirected_to(request: web.Request) -> web.Response:
        redirected_requests.append(request.path)
        return web.Response(status=200)

    async with serve_http(redirected_to) as redirect_url:

        async def redirect_issuer(_: web.Request) -> web.Response:
            return web.Response(status=307, headers={"Location": f"{redirect_url}/redirect"})

        async def redirect_backend(_: str | None, __: str) -> web.Response:
            return web.Response(status=307, headers={"Location": f"{redirect_url}/redirect"})

        if redirect_from == "issuer":
            services.issuer_reply = redirect_issuer
        else:
            services.api_reply = redirect_backend

        # act
        ((error,),) = await services.probe((0, ["telegram:100"]))

    # assert
    assert_that(error, has_entries(status=None if redirect_from == "issuer" else 307))
    assert not redirected_requests
