import unittest
import asyncio
from unittest.mock import AsyncMock, patch
from shepherd.clients.whatsapp import WhatsAppClient


class TestWhatsAppClient(unittest.IsolatedAsyncioTestCase):
    async def test_initialization(self):
        client = WhatsAppClient("http://127.0.0.1:3100", min_send_interval=0.1)
        self.assertEqual(client.base_url, "http://127.0.0.1:3100")
        self.assertEqual(client._min_send_interval, 0.1)

    async def test_send_message_chunks(self):
        client = WhatsAppClient("http://127.0.0.1:3100", min_send_interval=0.01)
        client.send_message = AsyncMock(return_value=True)

        chunks = ["chunk 1", "chunk 2", "chunk 3"]
        ok = await client.send_message_chunks("120363000000000003@g.us", chunks, delay=0.01)
        self.assertTrue(ok)
        self.assertEqual(client.send_message.call_count, 3)

    async def test_health_check_success(self):
        client = WhatsAppClient("http://127.0.0.1:3100")
        client._get_json = AsyncMock(return_value={"status": "healthy", "success": True})
        is_healthy = await client.health_check()
        self.assertTrue(is_healthy)

    async def test_health_check_connected_status(self):
        client = WhatsAppClient("http://127.0.0.1:3100")
        client._get_json = AsyncMock(return_value={"status": "connected", "queueLength": 0})
        is_healthy = await client.health_check()
        self.assertTrue(is_healthy)

    async def test_health_check_failure(self):
        client = WhatsAppClient("http://127.0.0.1:3100")
        client._get_json = AsyncMock(return_value={"error": "Connection refused"})
        is_healthy = await client.health_check()
        self.assertFalse(is_healthy)


if __name__ == "__main__":
    unittest.main()
