from os import getenv

from dotenv import load_dotenv

from bot import SewentyBot
from utils.logger import setup_logging


def main() -> None:
    load_dotenv()
    setup_logging()

    token = getenv("BOT_TOKEN")
    if not token:
        raise ValueError("BOT_TOKEN is not set in the environment variables.")

    bot = SewentyBot(max_messages=None)
    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()
