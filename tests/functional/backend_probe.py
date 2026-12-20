"""Invoke the SDK from a separate process for HTTP contract tests."""

import asyncio
import json
import sys

from secret_santa_telegram_bot.repositories.backend import BackendClient, BackendResponseError, BackendUnavailableError
from secret_santa_telegram_bot.repositories.backend_sdk import UserRegistrationRequest


async def list_participations(client: BackendClient, user_id: int) -> list[dict[str, object]] | dict[str, int | str]:
    try:
        cards = await client.call(lambda api: api.list_user_participations(user_id=user_id))
    except BackendResponseError as error:
        return {"error": str(error), "status": error.status}
    return [card.model_dump(mode="json") for card in cards]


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

        if "participations_user_id" in options:
            result = await list_participations(client, options["participations_user_id"])
        else:
            registrations = []
            for wave in options["waves"]:
                now = wave["at"]
                registrations.append(await asyncio.gather(*(register(login) for login in wave["logins"])))
            result = registrations

    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
