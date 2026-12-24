import sys

from aiohttp import web

COMMAND = [sys.executable, "-m", "secret_santa_telegram_bot"]
TELEGRAM_TOKEN = "123456:example-token-for-local-tests"
CLIENT_SECRET = "example-client-secret-for-local-tests"
BOT_USERNAME = "secret_santa_test_bot"


def bot_environment(fake_url: str) -> dict[str, str]:
    return {
        "TELEGRAM_BOT_TOKEN": TELEGRAM_TOKEN,
        "TELEGRAM_API_BASE_URL": fake_url,
        "TOKEN_BOT_CLIENT_SECRET": CLIENT_SECRET,
        "BACKEND_API_BASE_URL": fake_url,
        "TOKEN_ISSUER_URL": fake_url,
        "PYTHONWARNINGS": "default",
    }


def bot_identity() -> web.Response:
    return web.json_response(
        {
            "ok": True,
            "result": {
                "id": 123456,
                "is_bot": True,
                "first_name": "Test",
                "username": BOT_USERNAME,
                "can_join_groups": True,
                "can_read_all_group_messages": False,
                "supports_guest_queries": False,
                "supports_inline_queries": False,
                "needs_inline_query_location": False,
                "can_connect_to_business": False,
                "has_main_web_app": False,
                "has_topics_enabled": False,
                "allows_users_to_create_topics": False,
                "has_topic_sidebar": False,
                "can_manage_bots": False,
                "supports_join_request_queries": False,
            },
        }
    )
