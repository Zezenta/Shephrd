"""
WhatsApp command handlers (/status, /git, /sh...) mixed into ShepherdCoordinator.

To add a command, write a method decorated with @command("name", "alias").
"""

import asyncio
import logging
import os
import signal

from shepherd.config import LOG_FILE
from shepherd.parsers.history import fetch_recent_history, has_transcript
from shepherd.wa_format import markdown_to_whatsapp
from shepherd.parsers.terminal import extract_latest_response

logger = logging.getLogger("shepherd.commands")

# Command name -> name of the CommandHandlers method that runs it
COMMAND_METHODS: dict[str, str] = {}


def command(*names: str):
    """Registers a method as the handler of one or more command names."""
    def register(method):
        for name in names:
            COMMAND_METHODS[name] = method.__name__
        return method
    return register


class CommandHandlers:
    """Handlers for every command Shepherd runs itself.

    Expects the host class to provide `herdr`, `whatsapp`, `registry`, `_spawn`,
    `_reply` and `get_metrics`.
    """

    async def run_command(self, cmd: str, chat_id: str, entry: dict, args: list[str]) -> None:
        await getattr(self, COMMAND_METHODS[cmd])(chat_id, entry, cmd, args)

    @command("stop", "cancel", "interrupt", "quit", "exit")
    async def _cmd_stop(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        target_pane = entry.get("active_pane_id")
        logger.info(f"Received stop/interrupt command '{cmd}' for pane {target_pane}")
        sent = bool(target_pane) and await self.herdr.send_keys_agent(target_pane, "C-c")
        entry["wa_in_flight"] = False
        entry["awaiting_turn_completion"] = False
        entry["last_typing_sent"] = 0
        self.registry.save()
        self._spawn(self.whatsapp.send_typing(chat_id, "paused"))
        if sent:
            reply = f"🛑 *[Shepherd]* Interrupt signal (`Ctrl+C`) sent to agent pane `{target_pane}`."
        elif target_pane:
            reply = f"❌ *[Shepherd]* Could not send `Ctrl+C` to agent pane `{target_pane}`."
        else:
            reply = "⚠️ *[Shepherd]* This agent is offline; there is nothing to interrupt."
        await self.whatsapp.send_message(chat_id, reply)

    @command("clear", "reset")
    async def _cmd_clear(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        target_pane = entry.get("active_pane_id")
        logger.info(f"Received clear/reset command for pane {target_pane}")
        entry["wa_in_flight"] = False
        entry["awaiting_turn_completion"] = False
        entry["last_typing_sent"] = 0
        self.registry.save()
        self._spawn(self.whatsapp.send_typing(chat_id, "paused"))
        await self.whatsapp.send_message(
            chat_id,
            f"🧹 *[Shepherd]* State reset for pane `{target_pane}`. In-flight flags and typing status cleared."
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
                "📜 *[Shepherd]* This agent's history cannot be read, only its screen."
                + (f"\n\n🤖 *Last answer*:\n{last[:1500]}" if last else ""),
            )
            return
        history = await fetch_recent_history(
            self.herdr, agent_kind, session_id, target_pane, extract_latest_response, limit=limit
        )
        if not history:
            await self.whatsapp.send_message(chat_id, "📜 *[Shepherd]* No recent history found for this session.")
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
            await self.whatsapp.send_message(chat_id, "⚠️ *[Shepherd]* Usage: `/keys <key>` (e.g. `/keys C-c` or `/ctrl c`)")
            return
        if not target_pane:
            await self.whatsapp.send_message(chat_id, "⚠️ *[Shepherd]* This agent is offline; keys were not sent.")
            return
        keys = [f"C-{args[0]}"] if cmd == "ctrl" and len(args) == 1 and len(args[0]) == 1 else args
        shown = " ".join(keys)
        if await self.herdr.send_keys_agent(target_pane, *keys):
            reply = f"⌨️ *[Shepherd]* Sent key(s) `{shown}` to agent pane `{target_pane}`."
        else:
            reply = f"❌ *[Shepherd]* Could not send key(s) `{shown}` to agent pane `{target_pane}`."
        await self.whatsapp.send_message(chat_id, reply)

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
            f"📊 *[Shepherd Status]*\n"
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
        await self.whatsapp.send_message(chat_id, msg)

    @command("mute")
    async def _cmd_mute(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        entry["muted"] = True
        self.registry.save()
        await self.whatsapp.send_message(
            chat_id,
            "🔕 *[Shepherd]* Agent muted. Turn broadcasts paused. You will still receive [Approval Needed] prompts."
        )

    @command("unmute")
    async def _cmd_unmute(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        entry["muted"] = False
        self.registry.save()
        await self.whatsapp.send_message(
            chat_id,
            "🔔 *[Shepherd]* Agent unmuted. Normal message broadcasts resumed."
        )

    @command("mode")
    async def _cmd_mode(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        current_mode = entry.get("notification_mode", "full")
        if args and args[0].lower() in ("compact", "full"):
            new_mode = args[0].lower()
            entry["notification_mode"] = new_mode
            self.registry.save()
            if new_mode == "compact":
                await self.whatsapp.send_message(
                    chat_id,
                    "🎛️ *[Shepherd Mode]* Notification mode set to *compact* (desktop prompt echoes disabled; only final turn completions will be sent)."
                )
            else:
                await self.whatsapp.send_message(
                    chat_id,
                    "🎛️ *[Shepherd Mode]* Notification mode set to *full* (all desktop prompts and turn completions will be sent)."
                )
        else:
            await self.whatsapp.send_message(
                chat_id,
                f"🎛️ *[Shepherd Mode]* Current mode: *{current_mode}*. Usage: `/mode compact` or `/mode full`."
            )

    @command("list", "agents")
    async def _cmd_list(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        agents = await self.herdr.list_agents()
        if agents is None:
            await self.whatsapp.send_message(chat_id, "⚠️ *[Shepherd]* Herdr is not responding.")
        elif not agents:
            await self.whatsapp.send_message(chat_id, "📋 *[Shepherd]* No active Herdr agents detected.")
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
            await self.whatsapp.send_message(chat_id, f"⚠️ *[Shepherd]* Working directory `{cwd}` does not exist.")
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
                await self.whatsapp.send_message(chat_id, f"⚠️ *[Git Error]*\n`{err or 'Failed to run git'}`")
            elif not out:
                await self.whatsapp.send_message(chat_id, f"🌿 *[Git]* Working tree is clean (no uncommitted changes).")
            else:
                title = "📊 *[Git Diff Summary]*" if "diff" in subcmd else "🌿 *[Git Status]*"
                await self.whatsapp.send_message(chat_id, f"{title}\n```\n{out[:2500]}\n```")
        except Exception as e:
            await self.whatsapp.send_message(chat_id, f"⚠️ *[Git Error]*: {e}")

    @command("read", "cat")
    async def _cmd_read(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        if not args:
            await self.whatsapp.send_message(chat_id, "⚠️ *[Shepherd]* Usage: `/read <filename>` (e.g. `/read README.md`)")
            return

        cwd = entry.get("cwd")
        if not cwd or not os.path.isdir(cwd):
            await self.whatsapp.send_message(chat_id, f"⚠️ *[Shepherd]* Working directory `{cwd}` does not exist.")
            return
        rel_path = " ".join(args).strip()
        root = os.path.realpath(cwd)
        target_path = os.path.realpath(os.path.join(root, os.path.expanduser(rel_path)))
        # Only files inside the agent's workspace (symlinks resolved) can be read
        if os.path.commonpath([root, target_path]) != root:
            await self.whatsapp.send_message(
                chat_id, f"⛔ *[Shepherd]* `{rel_path}` is outside the workspace `{cwd}`."
            )
            return

        if not os.path.exists(target_path):
            await self.whatsapp.send_message(chat_id, f"❌ *[Shepherd]* File not found: `{rel_path}`")
            return

        if os.path.isdir(target_path):
            entries = os.listdir(target_path)[:30]
            dir_list = "\n".join(f"• {e}/" if os.path.isdir(os.path.join(target_path, e)) else f"• {e}" for e in entries)
            await self.whatsapp.send_message(chat_id, f"📁 *[Directory Contents ({rel_path})]*\n{dir_list}")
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
            await self.whatsapp.send_message(chat_id, msg)
        except Exception as e:
            await self.whatsapp.send_message(chat_id, f"⚠️ *[File Read Error]*: {e}")

    @command("cwd")
    async def _cmd_cwd(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        cwd = entry.get("cwd") or "N/A"
        ws = entry.get("workspace") or "N/A"
        await self.whatsapp.send_message(chat_id, f"📁 *[Workspace Directory]*\n• *Name:* {ws}\n• *Path:* `{cwd}`")

    @command("prune")
    async def _cmd_prune(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        hours = 72.0
        if args:
            try:
                hours = max(1.0, float(args[0]))
            except ValueError:
                pass
        pruned = self.registry.prune_stale_agents(max_offline_hours=hours)
        await self.whatsapp.send_message(
            chat_id,
            f"🧹 *[Shepherd Prune]* Removed {pruned} stale offline agent session(s) (inactive > {hours:.1f}h)."
        )

    @command("metrics")
    async def _cmd_metrics(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        m = self.get_metrics()
        msg = (
            f"📈 *[Shepherd Metrics]*\n"
            f"• *Status:* {m['status']}\n"
            f"• *Herdr:* {'connected' if m['herdr_connected'] else 'not responding'}\n"
            f"• *Uptime:* {m['uptime_human']}\n"
            f"• *Agents:* {m['online_agents']} online / {m['offline_agents']} offline ({m['total_registered_agents']} total)\n"
            f"• *Commands Executed:* {m['commands_executed']}\n"
            f"• *Messages Forwarded:* {m['messages_forwarded']}"
        )
        await self.whatsapp.send_message(chat_id, msg)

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
                    "journalctl", "--user", "-u", "shepherd.service", "-n", str(limit), "--no-pager",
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
            await self.whatsapp.send_message(chat_id, "📜 *[Shepherd Logs]* No log entries available.")
        else:
            joined = "\n".join(log_lines)
            if len(joined) > 3500:
                joined = joined[-3500:]
            await self.whatsapp.send_message(
                chat_id,
                f"📜 *[Shepherd Daemon Logs (last {len(log_lines)} lines)]*\n```\n{joined}\n```"
            )

    @command("ping")
    async def _cmd_ping(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        await self.whatsapp.send_message(chat_id, "🏓 *[Shepherd]* Pong! Daemon & bridge connection alive.")

    @command("sh", "run", "exec")
    async def _cmd_sh(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        if not args:
            await self.whatsapp.send_message(chat_id, "⚠️ *[Shepherd]* Usage: `/sh <command>` (e.g. `/sh pytest` or `/sh git log -n 3`)")
            return

        cmd_str = " ".join(args).strip()
        cwd = entry.get("cwd") or os.getcwd()
        if not os.path.exists(cwd):
            await self.whatsapp.send_message(chat_id, f"⚠️ *[Shepherd]* Working directory `{cwd}` does not exist.")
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
                await self.whatsapp.send_message(chat_id, f"⏱️ *[Command Timed Out]* `/sh {cmd_str}` exceeded 20s timeout.")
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
            await self.whatsapp.send_message(chat_id, reply)
        except Exception as e:
            await self.whatsapp.send_message(chat_id, f"⚠️ *[Shell Error]*: {e}")

    @command("help")
    async def _cmd_help(self, chat_id: str, entry: dict, cmd: str, args: list[str]) -> None:
        msg = (
            f"ℹ️ *[Shepherd Commands]*\n\n"
            f"• `/stop` o `/quit`: Interrumpe la acción actual del agente (Ctrl+C).\n"
            f"• `/clear`: Limpia el estado de escritura y banderas en espera.\n"
            f"• `/status`: Muestra el estado del agente, pane, modo y sesión.\n"
            f"• `/mute` o `/unmute`: Silencia o activa las alertas automáticas del agente.\n"
            f"• `/mode [compact|full]`: Configura el modo de notificaciones.\n"
            f"• `/sh <comando>`: Ejecuta un comando de shell en el workspace con timeout.\n"
            f"• `/history [N]`: Muestra los últimos N mensajes de la sesión.\n"
            f"• `/git` o `/diff`: Muestra el status o diff de git en el workspace.\n"
            f"• `/read <archivo>`: Lee las primeras líneas de un archivo del workspace.\n"
            f"• `/cwd`: Muestra la ruta actual del workspace del agente.\n"
            f"• `/prune [horas]`: Limpia sesiones inactivas antiguas del registro.\n"
            f"• `/metrics`: Muestra estadísticas de uptime y mensajes.\n"
            f"• `/logs [N]`: Muestra las últimas N líneas del log del daemon.\n"
            f"• `/keys <tecla>` o `/ctrl <letra>`: Envía teclas de control al terminal.\n"
            f"• `/list`: Lista todos los agentes y panes activos en Herdr.\n"
            f"• `/ping`: Verifica conectividad con el daemon.\n"
            f"• `/help`: Muestra este mensaje de ayuda.\n\n"
            f"_(También sirven los prefijos `-` y `!`, como `-git` o `!read`. Sin prefijo solo se reconocen "
            f"mensajes de una palabra, como `status`, `git` o `clear`, y `history 5` / `logs 50`.)_\n\n"
            f"• `//comando`: envía `/comando` al agente sin que Shepherd lo intercepte (ej. `//clear` en Claude).\n\n"
            f"🖼️ Las imágenes se agrupan unos segundos y se adjuntan al agente en un solo mensaje, junto con el texto o audio que envíes después. `/stop` y `/clear` descartan las pendientes.\n\n"
            f"🎙️ Las notas de voz se transcriben y se envían como prompt (nunca como comando).\n\n"
            f"🔐 Cuando el agente pide permiso, hace una pregunta o propone un plan, llega aquí con sus opciones numeradas. "
            f"Responde con el número (`2`), con varios en selección múltiple (`1 3`), con `3 <texto>` para añadir instrucciones, "
            f"o escribe directamente tu respuesta o lo que debe cambiar. También vale `sí` / `no` y por nota de voz. "
            f"`/keys esc` cancela el diálogo.\n\n"
            f"Cualquier otro mensaje se enviará directamente como prompt al agente."
        )
        await self.whatsapp.send_message(chat_id, msg)
