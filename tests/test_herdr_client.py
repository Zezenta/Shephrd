import unittest
from shepherd.clients.herdr import HerdrClient


class TestHerdrClient(unittest.IsolatedAsyncioTestCase):
    async def test_socket_unavailable_returns_empty_dict(self):
        client = HerdrClient("/tmp/non_existent_sock_12345.sock")
        res = await client.send_socket_request("session.snapshot", {})
        self.assertEqual(res, {})

    async def test_get_snapshot_unavailable_returns_empty_dict(self):
        client = HerdrClient("/tmp/non_existent_sock_12345.sock")
        res = await client.get_snapshot()
        self.assertEqual(res, {})


if __name__ == "__main__":
    unittest.main()
