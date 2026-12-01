"""
Herdr IPC client for interacting over UNIX domain socket and CLI commands.
"""

import asyncio
import json
import logging

logger = logging.getLogger("shepherd.clients.herdr")

# A session snapshot with many workspaces easily exceeds asyncio's 64 KiB line limit
SOCKET_READ_LIMIT = 16 * 1024 * 1024

# A hung CLI call must not freeze the poll loop
CLI_TIMEOUT_SECONDS = 10.0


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

    async def _run_cli(self, *args: str, timeout: float = CLI_TIMEOUT_SECONDS) -> tuple[int, str, str]:
        """Runs `herdr <args>` and returns (exit code, stdout, stderr)."""
        proc = await asyncio.create_subprocess_exec(
            "herdr", *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
            raise
        return proc.returncode, stdout.decode("utf-8", errors="replace"), stderr.decode("utf-8", errors="replace")

    async def list_agents(self) -> list[dict] | None:
        """Returns the running agents, or None when Herdr could not be queried.

        None (unknown) must not be treated as an empty list (no agents running).
        """
        try:
            code, out, err = await self._run_cli("agent", "list")
            if code != 0:
                logger.debug(f"herdr agent list exited with {code}: {err.strip()[:200]}")
                return None
            agents = json.loads(out)["result"]["agents"]
            return agents if isinstance(agents, list) else None
        except Exception as e:
            logger.debug(f"herdr agent list failed: {e!r}")
            return None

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
            code, _, err = await self._run_cli("agent", "send-keys", target, *keys)
            if code != 0:
                logger.warning(f"herdr agent send-keys {target} failed: {err.strip()[:200]}")
            return code == 0
        except Exception as e:
            logger.error(f"Error sending keys to agent {target}: {e!r}")
            return False

    async def read_agent(self, target: str, lines: int = 60) -> str:
        try:
            _, out, _ = await self._run_cli(
                "agent", "read", target, "--source", "recent-unwrapped", "--lines", str(lines)
            )
            return out
        except Exception as e:
            logger.error(f"Error reading agent pane {target}: {e!r}")
            return ""
