"""
WhatsApp command handlers (/status, /git, /sh...) mixed into ShephrdCoordinator.

To add a command, write a method decorated with @command("name", "alias").
"""

import asyncio
import logging
import os
import signal

from shephrd.config import LOG_FILE
from shephrd.parsers.history import fetch_recent_history, has_transcript
from shephrd.wa_format import markdown_to_whatsapp
from shephrd.parsers.terminal import extract_latest_response

logger = logging.getLogger("shephrd.commands")

# Command name -> name of the CommandHandlers method that runs it
COMMAND_METHODS: dict[str, str] = {}


def command(*names: str):
    """Registers a method as the handler of one or more command names."""
    def register(method):
        for name in names:
            COMMAND_METHODS[name] = method.__name__
        return method
    return register


def disabled_methods() -> set[str]:
    """Handlers turned off with SHEPHRD_DISABLED_COMMANDS (a command and all its aliases)."""
    from shephrd import config

    return {COMMAND_METHODS[c] for c in config.DISABLED_COMMANDS if c in COMMAND_METHODS}


def disabled_names() -> list[str]:
    methods = disabled_methods()
    return sorted(name for name, method in COMMAND_METHODS.items() if method in methods)


class CommandHandlers:
    """Handlers for every command Shephrd runs itself.

    Expects the host class to provide `herdr`, `chat`, `registry`, `_spawn`,
    `_reply` and `get_metrics`.
    """

    async def run_command(self, cmd: str, chat_id: str, entry: dict, args: list[str]) -> None:
        if COMMAND_METHODS[cmd] in disabled_methods():
            # Answered here, never passed on: the agent must not run it either
            await self.chat.send_message(
                chat_id, f"🚫 *[Shephrd]* `/{cmd}` is turned off on this machine (SHEPHRD_DISABLED_COMMANDS)."
            )
            return
        await getattr(self, COMMAND_METHODS[cmd])(chat_id, entry, cmd, args)

    def _note_keys_from_chat(self, chat_id: str) -> None:
        # A dialog closed by keys sent from the chat was not answered in Herdr
        if chat_id in self._dialogs:
            self._dialog_keyed.add(chat_id)

    @command("stop", "cancel", "interrupt", "quit", "exit")
    async def _cmd_stop(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        target_pane = entry.get("active_pane_id")
        logger.info(f"Received stop/interrupt command '{cmd}' for pane {target_pane}")
        self._note_keys_from_chat(chat_id)
        sent = bool(target_pane) and await self.herdr.send_keys_agent(target_pane, "C-c")
        entry["wa_in_flight"] = False
        entry["awaiting_turn_completion"] = False
        entry["last_typing_sent"] = 0
        self.registry.save()
        self._spawn(self.chat.send_typing(chat_id, "paused"))
        if sent:
            reply = f"🛑 *[Shephrd]* Interrupt signal (`Ctrl+C`) sent to agent pane `{target_pane}`."
        elif target_pane:
            reply = f"❌ *[Shephrd]* Could not send `Ctrl+C` to agent pane `{target_pane}`."
        else:
            reply = "⚠️ *[Shephrd]* This agent is offline; there is nothing to interrupt."
        await self.chat.send_message(chat_id, reply)

    @command("clear", "reset")
    async def _cmd_clear(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        target_pane = entry.get("active_pane_id")
        logger.info(f"Received clear/reset command for pane {target_pane}")
        entry["wa_in_flight"] = False
        entry["awaiting_turn_completion"] = False
        entry["last_typing_sent"] = 0
        self.registry.save()
        self._spawn(self.chat.send_typing(chat_id, "paused"))
        await self.chat.send_message(
            chat_id,
            f"🧹 *[Shephrd]* State reset for pane `{target_pane}`. In-flight flags and typing status cleared."
        )

    @command("history")
    async def _cmd_history(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        target_pane = entry.get("active_pane_id")
        limit = 5
        if args and args[0].isdigit():
            limit = max(1, min(int(args[0]), 20))

        logger.info(f"Received history command (limit={limit}) for pane {target_pane}")
        agent_kind = entry.get("agent_kind")
        session_id = entry.get("session_id")
        if not has_transcript(agent_kind, session_id):
            # Read from its screen: the screen holds no clean history, only the last answer sent
            last = entry.get("last_sent_response")
            await self._reply(
                chat_id,
                "📜 *[Shephrd]* This agent's history cannot be read, only its screen."
                + (f"\n\n🤖 *Last answer*:\n{last[:1500]}" if last else ""),
            )
            return
        history = await fetch_recent_history(
            self.herdr, agent_kind, session_id, target_pane, extract_latest_response, limit=limit
        )
        if not history:
            await self.chat.send_message(chat_id, "📜 *[Shephrd]* No recent history found for this session.")
        else:
            lines = [f"📜 *[Recent History ({len(history)} messages)]*"]
            for msg in history:
                role_tag = "👤 *User*" if msg.get("role") == "user" else "🤖 *Agent*"
                content = msg.get("text", "").strip()
                if msg.get("role") != "user":
                    content = markdown_to_whatsapp(content)
                if len(content) > 300:
                    content = content[:300] + "..."
                lines.append(f"\n{role_tag}:\n{content}")
            await self._reply(chat_id, "\n".join(lines))

    @command("keys", "key", "ctrl", "raw")
    async def _cmd_keys(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        target_pane = entry.get("active_pane_id")
        if not args:
            await self.chat.send_message(chat_id, "⚠️ *[Shephrd]* Usage: `/keys <key>` (e.g. `/keys C-c` or `/ctrl c`)")
            return
        if not target_pane:
            await self.chat.send_message(chat_id, "⚠️ *[Shephrd]* This agent is offline; keys were not sent.")
            return
        keys = [f"C-{args[0]}"] if cmd == "ctrl" and len(args) == 1 and len(args[0]) == 1 else args
        shown = " ".join(keys)
        self._note_keys_from_chat(chat_id)
        if await self.herdr.send_keys_agent(target_pane, *keys):
            reply = f"⌨️ *[Shephrd]* Sent key(s) `{shown}` to agent pane `{target_pane}`."
        else:
            reply = f"❌ *[Shephrd]* Could not send key(s) `{shown}` to agent pane `{target_pane}`."
        await self.chat.send_message(chat_id, reply)

    @command("status")
    async def _cmd_status(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        target_pane = entry.get("active_pane_id")
        ws_name = entry.get("workspace") or "unknown"
        agent_kind = entry.get("agent_kind") or "agent"
        status = entry.get("status") or "unknown"
        sess_id = entry.get("session_id") or "N/A"
        cwd = entry.get("cwd") or "N/A"
        in_flight = "Yes" if entry.get("wa_in_flight") or entry.get("awaiting_turn_completion") else "No"
        synced_count = len(entry.get("synced_msg_ids", []))
        muted_str = "Yes 🔕" if entry.get("muted") else "No 🔔"
        mode_str = entry.get("notification_mode", "full")
        msg = (
            f"📊 *[Shephrd Status]*\n"
            f"• *Workspace:* {ws_name}\n"
            f"• *Agent:* {agent_kind}\n"
            f"• *Pane:* `{target_pane}`\n"
            f"• *Status:* {status}\n"
            f"• *Muted:* {muted_str}\n"
            f"• *Mode:* {mode_str}\n"
            f"• *In-Flight / Busy:* {in_flight}\n"
            f"• *Synced Msgs:* {synced_count}\n"
            f"• *Session:* `{sess_id}`\n"
            f"• *Path:* `{cwd}`"
        )
        await self.chat.send_message(chat_id, msg)

    @command("mute")
    async def _cmd_mute(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        entry["muted"] = True
        self.registry.save()
        await self.chat.send_message(
            chat_id,
            "🔕 *[Shephrd]* Agent muted. Turn broadcasts paused. You will still receive [Approval Needed] prompts."
        )

    @command("unmute")
    async def _cmd_unmute(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        entry["muted"] = False
        self.registry.save()
        await self.chat.send_message(
            chat_id,
            "🔔 *[Shephrd]* Agent unmuted. Normal message broadcasts resumed."
        )

    @command("mode")
    async def _cmd_mode(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        current_mode = entry.get("notification_mode", "full")
        if args and args[0].lower() in ("compact", "full"):
            new_mode = args[0].lower()
            entry["notification_mode"] = new_mode
            self.registry.save()
            if new_mode == "compact":
                await self.chat.send_message(
                    chat_id,
                    "🎛️ *[Shephrd Mode]* Notification mode set to *compact* (desktop prompt echoes disabled; only final turn completions will be sent)."
                )
            else:
                await self.chat.send_message(
                    chat_id,
                    "🎛️ *[Shephrd Mode]* Notification mode set to *full* (all desktop prompts and turn completions will be sent)."
                )
        else:
            await self.chat.send_message(
                chat_id,
                f"🎛️ *[Shephrd Mode]* Current mode: *{current_mode}*. Usage: `/mode compact` or `/mode full`."
            )

    @command("list", "agents")
    async def _cmd_list(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        agents = await self.herdr.list_agents()
        if agents is None:
            await self.chat.send_message(chat_id, "⚠️ *[Shephrd]* Herdr is not responding.")
        elif not agents:
            await self.chat.send_message(chat_id, "📋 *[Shephrd]* No active Herdr agents detected.")
        else:
            lines = ["📋 *[Active Herdr Agents]*"]
            for a in agents:
                p = a.get("pane_id", "?")
                k = a.get("agent", "agent")
                s = a.get("agent_status", "unknown")
                d = os.path.basename(a.get("cwd", "")) or "root"
                lines.append(f"• `{p}` | *{d}* ({k}) — `{s}`")
            await self._reply(chat_id, "\n".join(lines))

    @command("git", "diff")
    async def _cmd_git(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        cwd = entry.get("cwd") or os.getcwd()
        if not os.path.exists(cwd):
            await self.chat.send_message(chat_id, f"⚠️ *[Shephrd]* Working directory `{cwd}` does not exist.")
            return

        subcmd = ["status", "-s"]
        if cmd == "diff" or (args and args[0] == "diff"):
            subcmd = ["diff", "--stat"]

        try:
            proc = await asyncio.create_subprocess_exec(
                "git", *subcmd,
                cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await proc.communicate()
            out = stdout.decode("utf-8", errors="replace").strip()
            err = stderr.decode("utf-8", errors="replace").strip()

            if proc.returncode != 0:
                await self.chat.send_message(chat_id, f"⚠️ *[Git Error]*\n`{err or 'Failed to run git'}`")
            elif not out:
                await self.chat.send_message(chat_id, "🌿 *[Git]* Working tree is clean (no uncommitted changes).")
            else:
                title = "📊 *[Git Diff Summary]*" if "diff" in subcmd else "🌿 *[Git Status]*"
                await self.chat.send_message(chat_id, f"{title}\n```\n{out[:2500]}\n```")
        except Exception as e:
            await self.chat.send_message(chat_id, f"⚠️ *[Git Error]*: {e}")

    @command("read", "cat")
    async def _cmd_read(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        if not args:
            await self.chat.send_message(chat_id, "⚠️ *[Shephrd]* Usage: `/read <filename>` (e.g. `/read README.md`)")
            return

        cwd = entry.get("cwd")
        if not cwd or not os.path.isdir(cwd):
            await self.chat.send_message(chat_id, f"⚠️ *[Shephrd]* Working directory `{cwd}` does not exist.")
            return
        rel_path = " ".join(args).strip()
        root = os.path.realpath(cwd)
        target_path = os.path.realpath(os.path.join(root, os.path.expanduser(rel_path)))
        # Only files inside the agent's workspace (symlinks resolved) can be read
        if os.path.commonpath([root, target_path]) != root:
            await self.chat.send_message(
                chat_id, f"⛔ *[Shephrd]* `{rel_path}` is outside the workspace `{cwd}`."
            )
            return

        if not os.path.exists(target_path):
            await self.chat.send_message(chat_id, f"❌ *[Shephrd]* File not found: `{rel_path}`")
            return

        if os.path.isdir(target_path):
            entries = os.listdir(target_path)[:30]
            dir_list = "\n".join(f"• {e}/" if os.path.isdir(os.path.join(target_path, e)) else f"• {e}" for e in entries)
            await self.chat.send_message(chat_id, f"📁 *[Directory Contents ({rel_path})]*\n{dir_list}")
            return

        try:
            with open(target_path, "r", encoding="utf-8", errors="replace") as f:
                lines = [f.readline() for _ in range(60)]
                content = "".join(lines).strip()
                if not content:
                    content = "_(File is empty)_"
                elif len(content) > 3000:
                    content = content[:3000] + "\n... (truncated)"
            ext = os.path.splitext(target_path)[1].lstrip(".") or ""
            msg = f"📄 *[{os.path.basename(target_path)}]*\n```{ext}\n{content}\n```"
            await self.chat.send_message(chat_id, msg)
        except Exception as e:
            await self.chat.send_message(chat_id, f"⚠️ *[File Read Error]*: {e}")

    @command("cwd")
    async def _cmd_cwd(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        cwd = entry.get("cwd") or "N/A"
        ws = entry.get("workspace") or "N/A"
        await self.chat.send_message(chat_id, f"📁 *[Workspace Directory]*\n• *Name:* {ws}\n• *Path:* `{cwd}`")

    @command("prune")
    async def _cmd_prune(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        hours = 72.0
        if args:
            try:
                hours = max(1.0, float(args[0]))
            except ValueError:
                pass
        pruned = self.registry.prune_stale_agents(max_offline_hours=hours)
        await self.chat.send_message(
            chat_id,
            f"🧹 *[Shephrd Prune]* Removed {pruned} stale offline agent session(s) (inactive > {hours:.1f}h)."
        )

    @command("metrics")
    async def _cmd_metrics(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        m = self.get_metrics()
        msg = (
            f"📈 *[Shephrd Metrics]*\n"
            f"• *Version:* {m['version']}\n"
            f"• *Status:* {m['status']}\n"
            f"• *Herdr:* {'connected' if m['herdr_connected'] else 'not responding'}\n"
            f"• *Uptime:* {m['uptime_human']}\n"
            f"• *Agents:* {m['online_agents']} online / {m['offline_agents']} offline ({m['total_registered_agents']} total)\n"
            f"• *Commands Executed:* {m['commands_executed']}\n"
            f"• *Messages Forwarded:* {m['messages_forwarded']}"
        )
        await self.chat.send_message(chat_id, msg)

    @command("logs", "log")
    async def _cmd_logs(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        limit = 20
        if args and args[0].isdigit():
            limit = max(5, min(int(args[0]), 100))

        log_lines = []
        if os.path.exists(LOG_FILE):
            try:
                with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
                    all_lines = f.readlines()
                    log_lines = [l.rstrip() for l in all_lines[-limit:]]
            except Exception as e:
                logger.error(f"Failed to read log file {LOG_FILE}: {e}")

        if not log_lines:
            try:
                proc = await asyncio.create_subprocess_exec(
                    "journalctl", "--user", "-u", "shephrd.service", "-n", str(limit), "--no-pager",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout, _ = await proc.communicate()
                out = stdout.decode("utf-8", errors="replace").strip()
                if out:
                    log_lines = out.splitlines()
            except Exception:
                pass

        if not log_lines:
            await self.chat.send_message(chat_id, "📜 *[Shephrd Logs]* No log entries available.")
        else:
            joined = "\n".join(log_lines)
            if len(joined) > 3500:
                joined = joined[-3500:]
            await self.chat.send_message(
                chat_id,
                f"📜 *[Shephrd Daemon Logs (last {len(log_lines)} lines)]*\n```\n{joined}\n```"
            )

    @command("ping")
    async def _cmd_ping(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        await self.chat.send_message(chat_id, "🏓 *[Shephrd]* Pong! Daemon & bridge connection alive.")

    @command("sh", "run", "exec")
    async def _cmd_sh(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        if not args:
            await self.chat.send_message(chat_id, "⚠️ *[Shephrd]* Usage: `/sh <command>` (e.g. `/sh pytest` or `/sh git log -n 3`)")
            return

        cmd_str = " ".join(args).strip()
        cwd = entry.get("cwd") or os.getcwd()
        if not os.path.exists(cwd):
            await self.chat.send_message(chat_id, f"⚠️ *[Shephrd]* Working directory `{cwd}` does not exist.")
            return

        logger.info(f"Executing remote shell command in {cwd}: {cmd_str}")
        try:
            proc = await asyncio.create_subprocess_shell(
                cmd_str,
                cwd=cwd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,  # own process group, so a timeout kills children too
            )
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=20.0)
            except asyncio.TimeoutError:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()
                await self.chat.send_message(chat_id, f"⏱️ *[Command Timed Out]* `/sh {cmd_str}` exceeded 20s timeout.")
                return

            out = stdout.decode("utf-8", errors="replace").strip()
            err = stderr.decode("utf-8", errors="replace").strip()
            code = proc.returncode

            result_lines = []
            if out:
                result_lines.append(out)
            if err:
                result_lines.append(f"[STDERR]\n{err}")
            if not result_lines:
                result_lines.append("_(Command completed with empty output)_")

            full_output = "\n".join(result_lines)
            if len(full_output) > 3200:
                full_output = full_output[:3200] + "\n... (truncated)"

            icon = "✅" if code == 0 else "❌"
            reply = f"{icon} *[Shell: `{cmd_str}` (exit {code})]*\n```bash\n{full_output}\n```"
            await self.chat.send_message(chat_id, reply)
        except Exception as e:
            await self.chat.send_message(chat_id, f"⚠️ *[Shell Error]*: {e}")

    @command("help")
    async def _cmd_help(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        msg = (
            "ℹ️ *[Shephrd Commands]*\n\n"
            "• `/stop` or `/quit`: interrupt the agent (Ctrl+C).\n"
            "• `/clear`: reset the typing state and waiting flags.\n"
            "• `/status`: agent state, pane, mode and session.\n"
            "• `/mute` or `/unmute`: silence or resume the agent's messages.\n"
            "• `/mode [compact|full]`: notification mode.\n"
            "• `/sh <command>`: run a shell command in the workspace, with a timeout.\n"
            "• `/history [N]`: the last N messages of the session.\n"
            "• `/git` or `/diff`: git status or diff of the workspace.\n"
            "• `/read <file>`: the first lines of a file in the workspace.\n"
            "• `/cwd`: the agent's workspace folder.\n"
            "• `/prune [hours]`: remove old inactive sessions from the registry.\n"
            "• `/metrics`: uptime and message counts.\n"
            "• `/logs [N]`: the last N lines of the daemon log.\n"
            "• `/keys <key>` or `/ctrl <letter>`: send keys to the terminal.\n"
            "• `/list`: every agent and pane in Herdr.\n"
            "• `/ping`: check that the daemon answers.\n"
            "• `/help`: this message.\n\n"
            "_(The prefixes `-` and `!` work too, as in `-git` or `!read`. Without a prefix only one-word "
            "messages are commands, like `status`, `git` or `clear`, plus `history 5` / `logs 50`.)_\n\n"
            "• `//command`: sends `/command` to the agent instead of Shephrd (e.g. `//clear` for Claude).\n\n"
            "🖼️ Images are grouped for a few seconds and attached to the agent in one message, together with "
            "the text or voice note you send next. `/stop` and `/clear` drop the pending ones.\n\n"
            "🎙️ Voice notes are transcribed and sent as a prompt (never as a command).\n\n"
            "🔐 When the agent asks for permission, asks a question or proposes a plan, it arrives here with "
            "numbered options. Reply with the number (`2`), several numbers in a multiple choice (`1 3`), "
            "`3 <text>` to add instructions, or just write your answer or what should change. `yes` / `no` "
            "and voice notes work too. `/keys esc` cancels the dialog.\n\n"
            "Any other message is sent to the agent as a prompt."
        )
        if off := disabled_names():
            msg += "\n\n🚫 Turned off on this machine: " + ", ".join(f"`/{n}`" for n in off)
        await self.chat.send_message(chat_id, msg)
