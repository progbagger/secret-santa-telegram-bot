"""Invoke the SDK from a separate process for HTTP contract tests."""

import asyncio
import json
import sys

from secret_santa_telegram_bot.repositories.backend import BackendClient, BackendResponseError, BackendUnavailableError
from secret_santa_telegram_bot.repositories.backend_sdk import UserRegistrationRequest


async def main() -> None:
    options = json.load(sys.stdin)
    now = 0.0
    async with BackendClient(
        api_base_url=options["backend"],
        token_issuer_url=options["issuer"],
        client_secret=options["secret"],
        request_timeout=options["timeout"],
        clock=lambda: now,
    ) as client:

        async def register(login: str) -> dict[str, int | str | None]:
            request = UserRegistrationRequest(login=login)
            try:
                user = await client.call(lambda api: api.register_user(request))
            except BackendResponseError as error:
                return {"error": str(error), "status": error.status}
            except BackendUnavailableError as error:
                return {"error": str(error), "status": None}
            return {"id": user.id, "login": user.login, "display_name": user.display_name}

        result = []
        for wave in options["waves"]:
            now = wave["at"]
            result.append(await asyncio.gather(*(register(login) for login in wave["logins"])))

    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
