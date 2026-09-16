#!/home/user/.hermes/hermes-agent/venv/bin/python
"""
Shepherd: Herdr-to-WhatsApp Community Multi-Agent Coordinator Daemon

Entrypoint runner script for systemd service and manual daemon executions.
"""

import asyncio
import logging
from aiohttp import web

from shepherd.config import (
    WEBHOOK_PORT,
    WEBHOOK_URL,
    SYNC_INTERVAL_SECONDS,
)
from shepherd.coordinator import ShepherdCoordinator

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [Shepherd] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("shepherd")

coordinator = ShepherdCoordinator()


async def webhook_handler(request: web.Request) -> web.Response:
    try:
        data = await request.json()
        handled = await coordinator.handle_whatsapp_message(data)
        return web.json_response({"handled": handled})
    except Exception as e:
        logger.error(f"Webhook error: {e}")
        return web.json_response({"handled": False, "error": str(e)})


async def background_sync_loop():
    while True:
        try:
            await coordinator.sync_agents()
            await coordinator.poll_agent_terminal_changes()
        except Exception as e:
            logger.error(f"Error in sync loop: {e}")
        await asyncio.sleep(SYNC_INTERVAL_SECONDS)


async def init_app():
    app = web.Application()
    app.router.add_post("/webhook", webhook_handler)
    return app


async def main():
    logger.info("Starting Shepherd Coordinator...")

    registered = await coordinator.whatsapp.register_webhook(WEBHOOK_URL)
    logger.info(f"Registered webhook with WhatsApp Bridge: {registered}")

    await coordinator.sync_agents()

    app = await init_app()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", WEBHOOK_PORT)
    await site.start()
    logger.info(f"Shepherd Webhook listening on http://127.0.0.1:{WEBHOOK_PORT}/webhook")

    await background_sync_loop()


if __name__ == "__main__":
    asyncio.run(main())
