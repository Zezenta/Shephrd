"""
Herdr IPC client for interacting over UNIX domain socket and CLI commands.
"""

import asyncio
import json
import logging

logger = logging.getLogger("shepherd.clients.herdr")

# A session snapshot with many workspaces easily exceeds asyncio's 64 KiB line limit
SOCKET_READ_LIMIT = 16 * 1024 * 1024


class HerdrClient:
    """Client for interacting with Herdr over UNIX domain socket and CLI."""

    def __init__(self, sock_path: str):
        self.sock_path = sock_path

    async def send_socket_request(self, method: str, params: dict, req_id: str = "shepherd_req") -> dict:
        try:
            reader, writer = await asyncio.open_unix_connection(self.sock_path, limit=SOCKET_READ_LIMIT)
        except (FileNotFoundError, ConnectionRefusedError, OSError) as e:
            logger.debug(f"Herdr UNIX socket ({self.sock_path}) unavailable: {e}")
            return {}
        try:
            req = {"id": req_id, "method": method, "params": params}
            payload = (json.dumps(req) + "\n").encode("utf-8")
            writer.write(payload)
            await writer.drain()

            raw_data = await reader.readline()
            if not raw_data:
                return {}
            return json.loads(raw_data.decode("utf-8"))
        except Exception as e:
            logger.warning(f"Socket request {method} error: {e!r}")
            return {}
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def get_snapshot(self) -> dict:
        res = await self.send_socket_request("session.snapshot", {})
        return res.get("result", {}).get("snapshot", {})

    async def list_agents(self) -> list[dict]:
        try:
            proc = await asyncio.create_subprocess_exec(
                "herdr", "agent", "list",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            if proc.returncode != 0:
                return []
            data = json.loads(stdout.decode("utf-8"))
            return data.get("result", {}).get("agents", [])
        except Exception as e:
            logger.debug(f"herdr agent list failed: {e}")
            return []

    async def prompt_agent(self, target: str, text: str) -> bool:
        """Sends text to agent pane via herdr agent prompt."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "herdr", "agent", "prompt", target, text,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()
            if proc.returncode != 0:
                logger.warning(f"herdr agent prompt {target} failed: {stderr.decode('utf-8')}")
                # Fallback to pane run
                p_fallback = await asyncio.create_subprocess_exec(
                    "herdr", "pane", "run", target, text,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                await p_fallback.communicate()
                return p_fallback.returncode == 0
            return True
        except Exception as e:
            logger.error(f"Error prompting agent {target}: {e}")
            return False

    async def send_keys_agent(self, target: str, *keys: str) -> bool:
        try:
            proc = await asyncio.create_subprocess_exec(
                "herdr", "agent", "send-keys", target, *keys,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()
            return proc.returncode == 0
        except Exception as e:
            logger.error(f"Error sending keys to agent {target}: {e}")
            return False

    async def read_agent(self, target: str, lines: int = 60) -> str:
        try:
            proc = await asyncio.create_subprocess_exec(
                "herdr", "agent", "read", target, "--source", "recent-unwrapped", "--lines", str(lines),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            return stdout.decode("utf-8", errors="replace")
        except Exception as e:
            logger.error(f"Error reading agent pane {target}: {e}")
            return ""
