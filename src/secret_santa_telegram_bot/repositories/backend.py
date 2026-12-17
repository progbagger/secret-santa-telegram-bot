import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from time import monotonic
from types import TracebackType

from aiohttp import (
    ClientError,
    ClientHandlerType,
    ClientRequest,
    ClientResponse,
    ClientSession,
    ClientTimeout,
    encode_basic_auth,
)
from yarl import URL

from secret_santa_telegram_bot.repositories.backend_sdk import ApiClient, Configuration, DefaultApi
from secret_santa_telegram_bot.repositories.backend_sdk.exceptions import ApiException


class BackendUnavailableError(RuntimeError):
    """The backend or its token issuer could not complete the request."""


class BackendResponseError(RuntimeError):
    """The backend rejected the operation."""

    def __init__(self, status: int, data: object = None) -> None:
        super().__init__(f"API бэкенда вернул HTTP {status}")
        self.status = status
        self.data = data


@dataclass(frozen=True, slots=True)
class _AccessToken:
    value: str = field(repr=False)
    expires_at: float


class BackendClient:
    """Run generated API operations with service authentication."""

    def __init__(
        self,
        *,
        api_base_url: str,
        token_issuer_url: str,
        client_secret: str,
        request_timeout: float = 5.0,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._api_origin = URL(api_base_url).origin()
        self._request_timeout = request_timeout
        self._clock = clock
        self._token: _AccessToken | None = None
        self._refresh_task: asyncio.Task[_AccessToken] | None = None
        self._closed = False

        configuration = Configuration(
            host=str(self._api_origin),
            ignore_operation_servers=True,
            client_session_kwargs={"middlewares": (self._authorize,), "trust_env": False},
        )
        self._sdk = ApiClient(configuration=configuration)
        self._api = DefaultApi(self._sdk)
        self._issuer = ClientSession(
            base_url=token_issuer_url,
            headers={"Authorization": encode_basic_auth("bot", client_secret)},
            timeout=ClientTimeout(total=request_timeout),
        )

    async def __aenter__(self) -> BackendClient:
        return self

    async def __aexit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._closed = True
        refresh = self._refresh_task
        try:
            if refresh is not None:
                refresh.cancel()
                await asyncio.gather(refresh, return_exceptions=True)
        finally:
            try:
                await self._sdk.close()
            finally:
                await self._issuer.close()

    async def call[T](self, operation: Callable[[DefaultApi], Awaitable[T]]) -> T:
        if self._closed:
            raise BackendUnavailableError("Клиент API бэкенда закрыт")

        try:
            async with asyncio.timeout(self._request_timeout):
                return await operation(self._api)
        except ApiException as error:
            if error.status is None or error.status <= 0:
                raise BackendUnavailableError("Не удалось выполнить запрос к API бэкенда") from None
            raise BackendResponseError(error.status, error.data) from None
        except ClientError, TimeoutError:
            raise BackendUnavailableError("API бэкенда недоступен или не ответил вовремя") from None

    async def _authorize(self, request: ClientRequest, handler: ClientHandlerType) -> ClientResponse:
        if request.url.origin() != self._api_origin:
            raise BackendUnavailableError("Неожиданный адрес запроса к API бэкенда")

        if request.url.path != "/api/v1" and not request.url.path.startswith("/api/v1/"):
            return await self._send(request, handler)

        token = await self._get_token()
        request.headers["Authorization"] = f"Bearer {token.value}"
        response = await self._send(request, handler)
        if not _is_bearer_rejection(response):
            return response

        response.release()
        self._invalidate(token)
        token = await self._get_token()
        request.headers["Authorization"] = f"Bearer {token.value}"
        response = await self._send(request, handler)
        if _is_bearer_rejection(response):
            self._invalidate(token)
        return response

    async def _send(self, request: ClientRequest, handler: ClientHandlerType) -> ClientResponse:
        try:
            response = await handler(request)
        except ClientError, TimeoutError:
            # Keep aiohttp from retrying a failed transport outside the token policy.
            raise BackendUnavailableError("Не удалось отправить запрос к API бэкенда") from None

        if response.status in {301, 302, 303, 307, 308}:
            response.release()
            raise BackendResponseError(response.status)

        return response

    def _invalidate(self, token: _AccessToken) -> None:
        if self._token is token:
            self._token = None

    async def _get_token(self) -> _AccessToken:
        if self._token is not None and self._clock() < self._token.expires_at:
            return self._token

        refresh = self._refresh_task
        if refresh is None:
            refresh = asyncio.create_task(self._issue_token())
            self._refresh_task = refresh
            refresh.add_done_callback(self._finish_refresh)

        return await asyncio.shield(refresh)

    def _finish_refresh(self, task: asyncio.Task[_AccessToken]) -> None:
        self._refresh_task = None
        if not task.cancelled():
            # All waiters may have been cancelled before the issuer answered.
            task.exception()

    async def _issue_token(self) -> _AccessToken:
        requested_at = self._clock()
        try:
            async with self._issuer.post(
                "/token", data={"grant_type": "client_credentials"}, allow_redirects=False
            ) as response:
                if response.status != 200:
                    raise BackendUnavailableError(f"Сервис выдачи токенов вернул HTTP {response.status}")
                payload = await response.json()
        except ClientError, TimeoutError, ValueError:
            raise BackendUnavailableError("Сервис выдачи токенов недоступен или вернул некорректный ответ") from None

        if not isinstance(payload, dict):
            raise BackendUnavailableError("Некорректный ответ сервиса выдачи токенов")

        value = payload.get("access_token")
        token_type = payload.get("token_type")
        ttl = payload.get("expires_in")
        if (
            not isinstance(value, str)
            or not value
            or not value.isascii()
            or not value.isprintable()
            or any(character.isspace() for character in value)
            or token_type != "Bearer"
            or type(ttl) is not int
            or ttl <= 0
        ):
            raise BackendUnavailableError("Некорректный ответ сервиса выдачи токенов")

        token = _AccessToken(value=value, expires_at=requested_at + ttl)
        self._token = token
        return token


def _is_bearer_rejection(response: ClientResponse) -> bool:
    return response.status == 401 and any(
        challenge.strip().partition(" ")[0].casefold() == "bearer"
        for challenge in response.headers.getall("WWW-Authenticate", [])
    )
