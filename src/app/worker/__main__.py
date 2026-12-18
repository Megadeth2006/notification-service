import argparse
import asyncio
import logging
from contextlib import suppress

from app.core.enums import Channel
from app.worker.consumer import run


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("channel", choices=[channel.value for channel in Channel])
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    with suppress(KeyboardInterrupt):
        asyncio.run(run(Channel(args.channel)))


if __name__ == "__main__":
    main()
