"""The bridge and Shepherd can talk over private Unix sockets instead of ports."""

import os
import tempfile
import unittest
from unittest import mock

from aiohttp import web

import onboard
import shepherd.clients.whatsapp
from shepherd.clients.whatsapp import WhatsAppClient
from shepherd.registry import ShepherdRegistry
from shepherd.utils import check_private_folder


class TestUnixSockets(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    async def test_client_registers_its_socket_through_the_bridge_socket(self):
        seen = []

        async def hook(request):
            seen.append(await request.json())
            return web.json_response({"success": True})

        app = web.Application()
        app.router.add_post("/shepherd/webhook", hook)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        path = os.path.join(self.tmp, "b.sock")
        await web.UnixSite(runner, path).start()
        client = WhatsAppClient(f"unix:{path}")
        self.addAsyncCleanup(client.close)
        with mock.patch.object(shepherd.clients.whatsapp, "WEBHOOK_SOCKET", "/x/s.sock"):
            self.assertTrue(await client.register_webhook("http://localhost/webhook"))
        self.assertEqual(seen, [{"url": "http://localhost/webhook", "socketPath": "/x/s.sock"}])

    async def test_missing_bridge_socket_is_safe_to_retry(self):
        client = WhatsAppClient(f"unix:{self.tmp}/none.sock")
        self.addAsyncCleanup(client.close)
        self.assertTrue((await client._post_json("/send", {}))["retryable"])
        self.assertFalse(await client.health_check())

    def test_shared_folder_is_refused(self):
        check_private_folder(self.tmp)
        os.chmod(self.tmp, 0o750)
        with self.assertRaises(RuntimeError):
            check_private_folder(self.tmp)

    def test_registry_is_private(self):
        path = os.path.join(self.tmp, "r.json")
        ShepherdRegistry(path).save()
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_onboard_call_reports_a_missing_socket(self):
        self.assertIn("error", onboard.call(os.path.join(self.tmp, "none"), "/health"))


if __name__ == "__main__":
    unittest.main()
