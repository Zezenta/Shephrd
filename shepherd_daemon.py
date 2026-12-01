#!/usr/bin/env python3
"""
Shepherd: Herdr-to-WhatsApp Community Multi-Agent Coordinator Daemon

Entrypoint runner script for systemd service and manual daemon executions.
"""

import asyncio
import hmac
import logging
import os
import signal
from logging.handlers import RotatingFileHandler
from aiohttp import web

from shepherd.config import (
    ALLOWED_SENDER_IDS,
    COMMUNITY_JID,
    ENV_FILE,
    WEBHOOK_PORT,
    WEBHOOK_SOCKET,
    authenticated_webhook_url,
    get_webhook_token,
    SYNC_INTERVAL_SECONDS,
    LOG_LEVEL,
    LOG_FILE,
)
from shepherd.utils import check_private_folder
from shepherd.coordinator import ShepherdCoordinator

# Configure root logger with stream and rotating file handlers
os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
formatter = logging.Formatter(
    "%(asctime)s [%(levelname)s] [Shepherd] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

root_logger = logging.getLogger()
root_logger.setLevel(getattr(logging, LOG_LEVEL, logging.INFO))

# Clear existing handlers if re-initialized
root_logger.handlers.clear()

stream_handler = logging.StreamHandler()
stream_handler.setFormatter(formatter)
root_logger.addHandler(stream_handler)

try:
    file_handler = RotatingFileHandler(
        LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    os.chmod(LOG_FILE, 0o600)
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)
except Exception as e:
    print(f"Warning: Failed to initialize file logger at {LOG_FILE}: {e}")

logger = logging.getLogger("shepherd")

coordinator = ShepherdCoordinator()


async def webhook_handler(request: web.Request) -> web.Response:
    token = request.query.get("token", "")
    if not hmac.compare_digest(token.encode(), get_webhook_token().encode()):
        logger.warning("Rejected /webhook request with a missing or wrong token.")
        return web.json_response({"handled": False, "error": "unauthorized"}, status=403)
    try:
        data = await request.json()
        # Answer right away: the bridge waits only 4s before giving the message to Hermes too
        handled = coordinator.accept_whatsapp_message(data)
        return web.json_response({"handled": handled})
    except Exception as e:
        logger.error(f"Webhook error: {e}")
        return web.json_response({"handled": False, "error": str(e)})


async def health_handler(request: web.Request) -> web.Response:
    metrics = coordinator.get_metrics()
    return web.json_response({
        "status": "ok",
        "uptime_seconds": metrics["uptime_seconds"],
        "online_agents": metrics["online_agents"],
    })


async def metrics_handler(request: web.Request) -> web.Response:
    return web.json_response(coordinator.get_metrics())


async def background_sync_loop(stop: asyncio.Event):
    while not stop.is_set():
        try:
            await coordinator.sync_agents()
            await coordinator.poll_agent_terminal_changes()
        except Exception as e:
            logger.error(f"Error in sync loop: {e}")
        try:
            await asyncio.wait_for(stop.wait(), timeout=SYNC_INTERVAL_SECONDS)
        except asyncio.TimeoutError:
            pass


async def init_app():
    app = web.Application()
    app.router.add_post("/webhook", webhook_handler)
    app.router.add_get("/health", health_handler)
    app.router.add_get("/metrics", metrics_handler)
    app.router.add_get("/status", metrics_handler)
    return app


async def main():
    logger.info("Starting Shepherd Coordinator...")
    if WEBHOOK_SOCKET:
        check_private_folder(os.path.dirname(WEBHOOK_SOCKET))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    if not ALLOWED_SENDER_IDS:
        logger.error(
            f"No authorized senders configured: every WhatsApp message will be ignored. "
            f"Set SHEPHERD_USER_PHONE / SHEPHERD_USER_LID in {ENV_FILE}."
        )
    if not COMMUNITY_JID:
        logger.error(f"SHEPHERD_COMMUNITY_JID is not set ({ENV_FILE}); new groups cannot be created.")

    try:
        registered = await coordinator.whatsapp.register_webhook(authenticated_webhook_url())
        logger.info(f"Registered webhook with WhatsApp Bridge: {registered}")
    except Exception as e:
        logger.warning(f"Initial webhook registration failed: {e}")

    app = await init_app()
    # No access log: it would write the webhook token to the log file
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    if WEBHOOK_SOCKET:
        site = web.UnixSite(runner, WEBHOOK_SOCKET)
    else:
        site = web.TCPSite(runner, "127.0.0.1", WEBHOOK_PORT)
    await site.start()
    if WEBHOOK_SOCKET:
        os.chmod(WEBHOOK_SOCKET, 0o600)
    logger.info(f"Shepherd Webhook listening on {WEBHOOK_SOCKET or f'http://127.0.0.1:{WEBHOOK_PORT}/webhook'}")

    try:
        sync_task = asyncio.create_task(background_sync_loop(stop))
        await stop.wait()
        logger.info("Shutting down Shepherd daemon...")
        # Let the current tick finish so a delivered message is always recorded as sent
        await asyncio.wait([sync_task], timeout=20)
        sync_task.cancel()
    finally:
        logger.info("Cleaning up runner and client connections...")
        await runner.cleanup()
        await coordinator.drain(timeout=45)  # a voice note may be being transcribed
        await coordinator.whatsapp.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
