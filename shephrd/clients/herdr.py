"""
Herdr IPC client for interacting over UNIX domain socket and CLI commands.
"""

import asyncio
import json
import logging

logger = logging.getLogger("shephrd.clients.herdr")

# A session snapshot with many workspaces easily exceeds asyncio's 64 KiB line limit
SOCKET_READ_LIMIT = 16 * 1024 * 1024

# A hung CLI call must not freeze the poll loop
CLI_TIMEOUT_SECONDS = 10.0

# Agents need a moment to read pasted images before the prompt is submitted
IMAGE_PASTE_SETTLE_SECONDS = 1.0
IMAGE_PASTE_SETTLE_PER_IMAGE = 0.25
DEFAULT_IMAGE_TEXT = "See the attached images."
# An agent still reading pasted images can swallow the Enter that submits them: if it has not
# started working this long after, Enter is pressed again
SUBMIT_CHECK_SECONDS = 5.0
SUBMIT_CHECK_STEP = 0.5

# Keys sent in one go are partly lost by agents' dialogs: they go one at a time
KEY_GAP_SECONDS = 0.3


def _is_cli_error(out: str) -> bool:
    """`herdr agent read` prints a JSON error (e.g. history unreadable while blocked) instead of text."""
    return out.lstrip().startswith('{"error"')


def image_prompt_text(agent_kind: str | None, images: list[str], text: str) -> str:
    """Prompt text that accompanies the images, as it will appear in the agent's transcript."""
    if agent_kind in ("claude", "codex"):
        return text
    if agent_kind == "agy":
        return text or DEFAULT_IMAGE_TEXT  # agy does not submit attachments without text
    # Other agents do not attach several pasted images: give them the paths to open
    return f"{text or DEFAULT_IMAGE_TEXT}\n\n" + "\n".join(["Attached images:", *images])


class HerdrClient:
    """Client for interacting with Herdr over UNIX domain socket and CLI."""

    def __init__(self, sock_path: str):
        self.sock_path = sock_path

    async def send_socket_request(self, method: str, params: dict, req_id: str = "shephrd_req") -> dict:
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

    async def prompt_agent(self, target: str, text: str, fallback: bool = True) -> bool:
        """Sends text to agent pane via herdr agent prompt.

        With `fallback`, text rejected because the agent shows an approval dialog is typed into it.
        """
        try:
            proc = await asyncio.create_subprocess_exec(
                "herdr", "agent", "prompt", target, text,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()
            if proc.returncode != 0:
                logger.warning(f"herdr agent prompt {target} failed: {stderr.decode('utf-8')}")
                if not fallback:
                    return False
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

    async def agent_status(self, target: str) -> str | None:
        """The agent_status of one pane, or None when it cannot be read."""
        for agent in await self.list_agents() or []:
            if agent.get("pane_id") == target:
                return agent.get("agent_status")
        return None

    async def prompt_agent_with_images(
        self, target: str, agent_kind: str | None, images: list[str], text: str
    ) -> bool:
        """Submits text with images attached the way the agent does when they are pasted into it."""
        before = await self.agent_status(target)
        if not await self._prompt_with_images(target, agent_kind, images, text):
            return False
        await self._make_sure_submitted(target, before)
        return True

    async def _make_sure_submitted(self, target: str, before: str | None):
        """Presses Enter again if the agent did not start: the first one came while it was
        still reading the images, and stayed in its input box."""
        if before is None:
            return
        waited = 0.0
        while waited < SUBMIT_CHECK_SECONDS:
            await asyncio.sleep(SUBMIT_CHECK_STEP)
            waited += SUBMIT_CHECK_STEP
            status = await self.agent_status(target)
            if status is None or status != before or status in ("working", "blocked"):
                return
        logger.info(f"Agent in {target} did not start after the images were pasted; pressing Enter again.")
        await self.send_keys_agent(target, "enter")

    async def _prompt_with_images(
        self, target: str, agent_kind: str | None, images: list[str], text: str
    ) -> bool:
        prompt = image_prompt_text(agent_kind, images, text)
        if agent_kind == "claude":
            # Image paths, one per line and before the text, become attachments in a single paste
            return await self.prompt_agent(target, "\n".join([*images, *([prompt] if prompt else [])]), fallback=False)
        if agent_kind not in ("agy", "codex"):
            return await self.prompt_agent(target, prompt, fallback=False)

        # agy attaches a paste made only of paths; codex accepts a single path per paste
        pastes = ["\n".join(images)] if agent_kind == "agy" else images
        for paste in pastes:
            if not await self._paste(target, paste):
                return False
            await asyncio.sleep(0.4)
        await asyncio.sleep(IMAGE_PASTE_SETTLE_SECONDS + IMAGE_PASTE_SETTLE_PER_IMAGE * len(images))
        if not prompt:
            return await self.send_keys_agent(target, "enter")
        return await self.prompt_agent(target, prompt, fallback=False)

    async def _paste(self, target: str, text: str) -> bool:
        """Pastes text into a pane without submitting it."""
        try:
            code, _, err = await self._run_cli("pane", "send-text", target, f"\x1b[200~{text}\x1b[201~")
            if code != 0:
                logger.warning(f"herdr pane send-text {target} failed: {err.strip()[:200]}")
            return code == 0
        except Exception as e:
            logger.error(f"Error pasting into {target}: {e!r}")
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
            if _is_cli_error(out):
                logger.debug(f"herdr agent read {target}: {out.strip()[:200]}")
                return ""
            return out
        except Exception as e:
            logger.error(f"Error reading agent pane {target}: {e!r}")
            return ""

    async def read_screen(self, target: str) -> str:
        """What the pane shows right now; the only readable source while a dialog is open."""
        try:
            code, out, err = await self._run_cli("agent", "read", target, "--source", "visible")
            if code != 0 or _is_cli_error(out):
                logger.debug(f"herdr agent read --source visible {target} failed: {(err or out).strip()[:200]}")
                return ""
            return out
        except Exception as e:
            logger.error(f"Error reading the screen of {target}: {e!r}")
            return ""

    async def type_text(self, target: str, text: str) -> bool:
        """Types text into a pane without submitting it."""
        try:
            code, _, err = await self._run_cli("pane", "send-text", target, text)
            if code != 0:
                logger.warning(f"herdr pane send-text {target} failed: {err.strip()[:200]}")
            return code == 0
        except Exception as e:
            logger.error(f"Error typing into {target}: {e!r}")
            return False

    async def run_key_steps(self, target: str, steps: list[tuple[str, str]]) -> bool:
        """Presses keys and types text in order, one step at a time; stops at the first failure."""
        for i, (kind, value) in enumerate(steps):
            if i:
                await asyncio.sleep(KEY_GAP_SECONDS)
            ok = await (self.type_text(target, value) if kind == "text" else self.send_keys_agent(target, value))
            if not ok:
                return False
        return True
