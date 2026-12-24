"""Проверка собранного образа: uv run --locked python -m tests.functional.compose_smoke IMAGE."""

import asyncio
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from aiohttp import web

from tests.functional.bot_support import bot_environment, bot_identity
from tests.functional.http_support import run_process, serve_http


async def telegram(request: web.Request) -> web.Response:
    match request.path.rsplit("/", 1)[-1]:
        case "getMe":
            return bot_identity()
        case "getUpdates":
            await asyncio.sleep(0.25)
            return web.json_response({"ok": True, "result": []})
        case _:
            return web.Response(status=404)


async def run_compose(command: list[str], config: dict[str, str], *, check: bool = True) -> None:
    async with run_process(command, config) as process:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=180)
    if output:
        print(output.decode(), end="")
    if check and process.returncode:
        raise SystemExit(process.returncode)


async def smoke(image: str) -> None:
    async with serve_http(telegram, host="0.0.0.0") as fake_url:
        config = bot_environment(fake_url.replace("0.0.0.0", "host.docker.internal")) | {
            "BOT_IMAGE": image,
            "POSTGRES_PASSWORD": "compose-smoke-test",
        }
        with TemporaryDirectory() as directory:
            override = Path(directory) / "compose.json"
            bot = {"extra_hosts": ["host.docker.internal:host-gateway"]} if sys.platform == "linux" else {}
            override.write_text(json.dumps({"services": {"bot": bot}}))
            compose = [
                "docker",
                "compose",
                "--env-file",
                "/dev/null",
                "--project-name",
                f"bot-smoke-{uuid4().hex}",
                "-f",
                "compose.yaml",
                "-f",
                str(override),
            ]
            try:
                await run_compose([*compose, "up", "--no-build", "--wait", "--wait-timeout", "75"], config)
            except BaseException:
                await run_compose([*compose, "logs", "--no-color"], config, check=False)
                raise
            finally:
                await run_compose([*compose, "down", "--volumes"], config)


if __name__ == "__main__":
    asyncio.run(smoke(sys.argv[1]))
