"""
Finds the agents running in Herdr and gives each one its WhatsApp group.

Part of ShephrdCoordinator, which brings these mixins together.
"""

import asyncio
import logging
import os
import time

from shephrd.config import COMMUNITY_JID, IGNORED_CWDS, USER_PHONE, SESSION_WAIT_SECONDS

from shephrd.constants import SESSION_AGENT_KINDS

RENAME_RETRY_SECONDS = 300
ADMIN_PACE_SECONDS = 3      # between promotions: WhatsApp answers rate-overlimit to bursts

logger = logging.getLogger("shephrd.coordinator")


# Agent kinds Herdr detects, as shown in group names (others are capitalized)
AGENT_LABELS = {
    "opencode": "OpenCode", "omp": "OMP", "mastracode": "Mastra Code", "qodercli": "Qoder",
    "copilot": "Copilot", "kiro": "Kiro", "cline": "Cline", "devin": "Devin",
}


def generate_agent_group_title(
    ws_label: str,
    agent_kind: str,
    tab_id: str | None = None,
    tab_info: dict | None = None,
    multi_tab: bool = False,
    pane_id: str | None = None,
) -> str:
    """
    Generates a descriptive and unique WhatsApp group subject for an agent.

    Examples:
      - Single tab in demo-app:
          '📁 demo-app (Agy)'
      - Tab 2 in demo-app:
          '📁 demo-app · Tab 2 (Agy)'
      - Tab labeled 'analyze' in data-pipeline:
          '📁 data-pipeline · analyze (Agy)'
      - Tab labeled 'facebook' in data-pipeline:
          '📁 data-pipeline · facebook (Agy)'
      - Second agent in the same tab (pane_id given to disambiguate):
          '📁 HOLY WAR · Tab 4 · p4 (Claude)'
    """
    clean_ws = ws_label or "workspace"
    clean_kind = AGENT_LABELS.get(agent_kind) or (agent_kind or "agent").capitalize()

    tab_label = (tab_info or {}).get("label")
    tab_num = (tab_info or {}).get("number")

    # If tab_num is not in tab_info, extract from tab_id (e.g. 'wK:t2' -> 2)
    if tab_num is None and tab_id:
        tag = tab_id.split(":")[-1]
        num_part = tag.lstrip("t")
        if num_part.isdigit():
            tab_num = int(num_part)

    discriminator = None

    # Check if there is a custom user-defined label for the tab (not just a generic digit or ws name)
    if tab_label:
        tl_str = str(tab_label).strip()
        is_generic_num = tl_str.isdigit() or (tab_num is not None and tl_str == str(tab_num))
        is_same_as_ws = tl_str.lower() == clean_ws.lower()
        if not is_generic_num and not is_same_as_ws:
            discriminator = tl_str

    if not discriminator:
        # If tab index > 1, add Tab number discriminator
        if tab_num is not None and tab_num > 1:
            discriminator = f"Tab {tab_num}"
        elif tab_id and not (tab_id.endswith(":t1") or tab_id == "t1"):
            tag = tab_id.split(":")[-1]
            num_part = tag.lstrip("t")
            if num_part.isdigit() and int(num_part) > 1:
                discriminator = f"Tab {num_part}"
            elif not num_part.isdigit():
                discriminator = tag

    if pane_id:
        pane_tag = pane_id.split(":")[-1]
        discriminator = f"{discriminator} · {pane_tag}" if discriminator else pane_tag

    if discriminator:
        title = f"📁 {clean_ws} · {discriminator} ({clean_kind})"
    else:
        title = f"📁 {clean_ws} ({clean_kind})"

    # Safety clamp to avoid WhatsApp group subject limit (100 chars max)
    if len(title) > 85:
        title = title[:82] + "..."

    return title



def has_own_name(label: str | None, cwd: str) -> bool:
    """Whether a workspace was named by you, rather than after its folder."""
    label = (label or "").strip()
    return bool(label) and label not in ("~", os.path.basename(os.path.realpath(cwd)) if cwd else "")


def renamed_title(title: str, old_label: str, new_label: str) -> str | None:
    """The group title with the workspace renamed, keeping the tab, pane and agent parts."""
    prefix = "📁 "
    if title.startswith(prefix + old_label):
        return prefix + new_label + title[len(prefix + old_label):]
    return None


class GroupSync:
    def compute_fingerprint(self, agent_dict: dict, workspace_dict: dict = None) -> str:
        """Computes a stable fingerprint for an agent."""
        agent_kind = agent_dict.get("agent") or "unknown"
        agent_session = agent_dict.get("agent_session") or {}
        sess_val = agent_session.get("value")

        if sess_val:
            return f"{agent_kind}:{sess_val}"

        cwd = agent_dict.get("cwd") or (workspace_dict.get("label") if workspace_dict else "general")
        tab_id = agent_dict.get("tab_id") or "t1"
        return f"{agent_kind}:{cwd}:{tab_id}"

    generate_agent_group_title = staticmethod(generate_agent_group_title)

    async def ensure_human_admin(self) -> bool:
        """Makes the human an admin of the community and of every agent's group, once each,
        so they can change photos, names and settings themselves. Slowly, and it stops at
        the first failure (usually WhatsApp's rate limit). True when nothing is left to do."""
        if not USER_PHONE or self._admins_running:
            return not USER_PHONE
        self._admins_running = True
        try:
            done = set(self.registry.data.get("human_admin_of", []))
            agents = sorted(self.registry.data.get("agents", {}).values(),
                            key=lambda e: e.get("status") != "online")   # live agents' groups first
            groups = list(dict.fromkeys((e.get("group_jid"), False) for e in agents))
            # The community last: you are only in it once you are in one of its groups
            groups.append((COMMUNITY_JID, True))
            todo = [(jid, community) for jid, community in groups if jid and jid not in done]
            for i, (jid, community) in enumerate(todo):
                if i:
                    await asyncio.sleep(ADMIN_PACE_SECONDS)
                result = await self.chat.make_admin(jid, [USER_PHONE], community=community)
                if result == "later":
                    return False
                done.add(jid)   # "never" too: asking again would not help
                self.registry.data["human_admin_of"] = sorted(done)
                self.registry.save()
                what = "the community" if community else jid
                if result == "done":
                    logger.info(f"You are now an admin of {what}.")
                else:
                    logger.info(f"Could not make you an admin of {what}: the bot is no longer allowed to.")
            return True
        finally:
            self._admins_running = False

    async def _follow_workspace_name(self, entry: dict, ws_label: str):
        """Renames the agent's group when its Herdr workspace was renamed."""
        old_label = entry.get("workspace")
        if not old_label:
            entry["workspace"] = ws_label           # entries from before this was stored
            self.registry.save()
            return
        if old_label == ws_label:
            return
        jid = entry.get("group_jid")
        if not jid or time.time() < self._group_rename_retry_at.get(jid, 0):
            return
        title = renamed_title(entry.get("group_name") or "", old_label, ws_label)
        if not title or await self.chat.rename_group(jid, title):
            self._group_rename_retry_at.pop(jid, None)
            if title:
                logger.info(f"Workspace '{old_label}' is now '{ws_label}': renamed its group to '{title}'.")
                entry["group_name"] = title
            entry["workspace"] = ws_label
            self.registry.save()
        else:
            logger.warning(f"Could not rename group {jid} to '{title}'; trying again later.")
            self._group_rename_retry_at[jid] = time.time() + RENAME_RETRY_SECONDS

    def find_existing_agent_entry(
        self,
        agent_dict: dict,
        ws_dict: dict,
        fp: str,
        expected_title: str | None = None,
        live_pane_ids: set[str] | None = None,
    ) -> tuple[str | None, dict | None]:
        """Finds an existing registry entry across multiple identifiers to prevent duplicate groups."""
        agent_kind = agent_dict.get("agent") or "unknown"
        agent_session = agent_dict.get("agent_session") or {}
        sess_val = agent_session.get("value")
        cwd = agent_dict.get("cwd", "")
        ws_id = agent_dict.get("workspace_id")
        tab_id = agent_dict.get("tab_id")
        pane_id = agent_dict.get("pane_id")
        ws_label = ws_dict.get("label") or os.path.basename(cwd) or "workspace"

        if not expected_title:
            expected_title = generate_agent_group_title(
                ws_label=ws_label,
                agent_kind=agent_kind,
                tab_id=tab_id,
            )

        agents = self.registry.data.get("agents", {})

        def is_eligible(candidate: dict) -> bool:
            # 1. Do not match if candidate is actively tied to a different live pane
            other_pane = candidate.get("active_pane_id")
            if other_pane and other_pane != pane_id and live_pane_ids and other_pane in live_pane_ids:
                return False
            # 2. Agent kind must match
            cand_kind = candidate.get("agent_kind")
            if cand_kind and cand_kind != agent_kind:
                return False
            return True

        # 1. Direct fingerprint match
        entry = self.registry.get_by_fingerprint(fp)
        if entry and is_eligible(entry):
            return fp, entry

        # 2. Match by session ID if present
        if sess_val:
            for existing_fp, existing in agents.items():
                if existing.get("session_id") == sess_val and is_eligible(existing):
                    return existing_fp, existing

        # 3. Match by active_pane_id if this pane was already registered for this agent kind
        if pane_id:
            for existing_fp, existing in agents.items():
                if existing.get("active_pane_id") == pane_id and is_eligible(existing):
                    return existing_fp, existing

        # 4. Match by tab_id within the workspace
        if tab_id:
            for existing_fp, existing in agents.items():
                if (
                    existing.get("tab_id") == tab_id
                    and (
                        (ws_id and existing.get("workspace_id") == ws_id)
                        or (cwd and existing.get("cwd") == cwd)
                        or (ws_label and existing.get("workspace") == ws_label)
                    )
                    and is_eligible(existing)
                ):
                    return existing_fp, existing

        # 5. Match by exact group name if title matches
        if expected_title:
            for existing_fp, existing in agents.items():
                if existing.get("group_name") == expected_title and is_eligible(existing):
                    e_tab = existing.get("tab_id")
                    if not e_tab or not tab_id or e_tab == tab_id:
                        return existing_fp, existing

        # 6. Fallback match by exact cwd / workspace ONLY IF tab_id does not conflict
        for existing_fp, existing in agents.items():
            if not is_eligible(existing):
                continue
            e_tab = existing.get("tab_id")
            if e_tab and tab_id and e_tab != tab_id:
                continue
            if cwd and existing.get("cwd") == cwd:
                return existing_fp, existing
            if ws_id and existing.get("workspace_id") == ws_id:
                return existing_fp, existing
            if ws_label and existing.get("workspace") == ws_label:
                return existing_fp, existing

        return None, None

    def _is_waiting_for_session(self, pane_id: str, agent_kind: str, sess_val: str | None) -> bool:
        """True while an agent that just started may still report the session that identifies its chat."""
        key = (pane_id, agent_kind)
        if sess_val or agent_kind not in SESSION_AGENT_KINDS:
            self._sessionless_since.pop(key, None)
            return False
        first_seen = self._sessionless_since.setdefault(key, time.monotonic())
        return time.monotonic() - first_seen < SESSION_WAIT_SECONDS

    async def sync_agents(self):
        """Discovers running Herdr agents, registers them, and provisions WhatsApp groups without duplication."""
        if time.time() - self.last_bridge_check > 15:
            await self.check_bridge_health()

        agents = await self._list_agents()
        if agents is None:
            return
        snapshot = await self.herdr.get_snapshot()
        workspaces = {w["workspace_id"]: w for w in snapshot.get("workspaces", [])}
        tabs = {t["tab_id"]: t for t in snapshot.get("tabs", [])}
        live_pane_ids = {a.get("pane_id") for a in agents if a.get("pane_id")}
        # An agent that left its pane starts a new wait if it comes back
        live_agents = {(a.get("pane_id"), a.get("agent") or "agent") for a in agents}
        self._sessionless_since = {k: t for k, t in self._sessionless_since.items() if k in live_agents}

        # Count tabs and agents per workspace to detect multi-tab setups
        ws_tabs_count = {}
        for t in snapshot.get("tabs", []):
            w_id = t.get("workspace_id")
            ws_tabs_count[w_id] = ws_tabs_count.get(w_id, 0) + 1
        ws_agents_count = {}
        for a in agents:
            w_id = a.get("workspace_id")
            ws_agents_count[w_id] = ws_agents_count.get(w_id, 0) + 1

        # Agents sharing one tab (split panes) need a pane tag to get distinct group names
        tab_agent_count = {}
        for a in agents:
            if a.get("tab_id"):
                tab_agent_count[a["tab_id"]] = tab_agent_count.get(a["tab_id"], 0) + 1

        for agent in agents:
            pane_id = agent.get("pane_id")
            if not pane_id:
                continue
            entry = None

            cwd = agent.get("cwd", "")
            ws_id = agent.get("workspace_id")
            ws = workspaces.get(ws_id, {})
            ws_label = ws.get("label") or os.path.basename(cwd) or "workspace"
            agent_kind = agent.get("agent") or "agent"
            sess_val = (agent.get("agent_session") or {}).get("value")
            tab_id = agent.get("tab_id")

            fp = self.compute_fingerprint(agent, ws)

            # Ignore sessions started in ignored folders (home by default) or blacklisted fingerprints.
            # A workspace you named yourself counts as a project wherever its agent runs.
            ignored_fps = self.registry.data.get("ignored_fingerprints", [])
            if ws_label == "~":
                continue
            if cwd and os.path.realpath(cwd) in IGNORED_CWDS and not has_own_name(ws.get("label"), cwd):
                continue
            if (
                fp in ignored_fps
                or (sess_val and f"{agent_kind}:{sess_val}" in ignored_fps)
                or (sess_val and sess_val in ignored_fps)
            ):
                continue

            is_multi_tab = (ws_tabs_count.get(ws_id, 0) > 1) or (ws_agents_count.get(ws_id, 0) > 1)
            tab_info = tabs.get(tab_id)
            group_title = generate_agent_group_title(
                ws_label=ws_label,
                agent_kind=agent_kind,
                tab_id=tab_id,
                tab_info=tab_info,
                multi_tab=is_multi_tab,
            )

            existing_fp, existing = self.find_existing_agent_entry(
                agent_dict=agent,
                ws_dict=ws,
                fp=fp,
                expected_title=group_title,
                live_pane_ids=live_pane_ids,
            )

            if self._is_waiting_for_session(pane_id, agent_kind, sess_val):
                attached = (
                    existing
                    and existing.get("status") == "online"
                    and existing.get("active_pane_id") == pane_id
                )
                if not attached:
                    continue

            if existing:
                # If existing entry has a session_id and Herdr did not return one on this tick,
                # do not downgrade the fingerprint to the fallback cwd:tab_id key
                if not sess_val and existing.get("session_id"):
                    fp = existing_fp

                # Update fingerprint alias if session was discovered
                if existing_fp != fp:
                    if existing_fp in self.registry.data.get("agents", {}):
                        del self.registry.data["agents"][existing_fp]
                    existing["fingerprint"] = fp
                    self.registry.register_agent(fp, existing)

                if sess_val and existing.get("session_id") != sess_val:
                    existing["session_id"] = sess_val
                    # Pre-seed existing messages from the new session as known so they aren't replayed
                    await self.seed_known_history(existing)

                await self._follow_workspace_name(existing, ws_label)

                if existing.get("active_pane_id") != pane_id or existing.get("status") == "offline":
                    old_status = existing.get("status")
                    existing["active_pane_id"] = pane_id
                    existing["workspace_id"] = ws_id
                    existing["tab_id"] = tab_id
                    existing["cwd"] = cwd
                    existing["status"] = "online"
                    existing["last_active_at"] = time.time()
                    self.registry.save()

                    if old_status == "offline":
                        await self.chat.send_message(
                            existing["group_jid"],
                            f"🟢 *[Shephrd]* Agent reconnected in workspace *{ws_label}* (pane `{pane_id}`). Direct link active."
                        )
            else:
                if not snapshot:
                    # Without the snapshot, workspace and tab names are unknown and the group
                    # would get the wrong title. Try again on the next tick.
                    logger.warning(f"Herdr snapshot unavailable; postponing group creation for {fp}.")
                    continue
                failures, next_attempt = self._group_create_backoff.get(fp, (0, 0.0))
                if time.time() < next_attempt:
                    continue

                taken_titles = {
                    a.get("group_name") for a in self.registry.data.get("agents", {}).values()
                }
                if group_title in taken_titles or tab_agent_count.get(tab_id, 0) > 1:
                    group_title = generate_agent_group_title(
                        ws_label=ws_label,
                        agent_kind=agent_kind,
                        tab_id=tab_id,
                        tab_info=tab_info,
                        multi_tab=is_multi_tab,
                        pane_id=pane_id,
                    )

                # Safety check: see if an unassigned WhatsApp group with this exact title already exists on WhatsApp
                # (also catches a group whose creation succeeded but whose response was lost)
                claimed_jids = {
                    a.get("group_jid")
                    for a in self.registry.data.get("agents", {}).values()
                    if a.get("group_jid")
                }
                existing_wa_jid = None
                groups_res = await self.chat.get_groups()
                if groups_res.get("success"):
                    for g_jid, g_info in groups_res.get("groups", {}).items():
                        # Another Shephrd may use this WhatsApp account with its own community
                        if (
                            g_info.get("subject") == group_title
                            and g_info.get("linkedParent") == COMMUNITY_JID
                            and g_jid not in claimed_jids
                        ):
                            existing_wa_jid = g_jid
                            logger.info(f"Reusing existing unassigned WhatsApp group '{group_title}' ({g_jid}) instead of creating duplicate.")
                            break

                if existing_wa_jid:
                    group_jid = existing_wa_jid
                else:
                    logger.info(f"Provisioning new WhatsApp group '{group_title}' for fingerprint: {fp}")
                    res = await self.chat.create_community_group(
                        subject=group_title,
                        participants=[USER_PHONE],
                        community_jid=COMMUNITY_JID,
                    )
                    group = res.get("group")
                    group_jid = group.get("id") if group else None

                if group_jid:
                    entry = {
                        "group_jid": group_jid,
                        "group_name": group_title,
                        "workspace": ws_label,
                        "workspace_id": ws_id,
                        "cwd": cwd,
                        "tab_id": tab_id,
                        "active_pane_id": pane_id,
                        "agent_kind": agent_kind,
                        "session_id": sess_val,
                        "fingerprint": fp,
                        "status": "online",
                        "created_at": time.time(),
                        "last_active_at": time.time(),
                        "synced_msg_ids": [],
                        "dedup_v2": True,
                    }
                    self.registry.register_agent(fp, entry)
                    self._group_create_backoff.pop(fp, None)
                    if USER_PHONE and await self.chat.make_admin(group_jid, [USER_PHONE]) != "later":
                        done = self.registry.data.setdefault("human_admin_of", [])
                        done.append(group_jid)
                        self.registry.save()
                    # The community too, once you are in it through this group
                    self._admins_next_at = min(self._admins_next_at, time.time() + 5)

                    await self.chat.send_message(
                        group_jid,
                        f"🐑 *[Shephrd]* Direct line established with *{group_title}*.\n"
                        f"• Workspace: `{cwd}`\n"
                        f"• Pane: `{pane_id}`\n\n"
                        f"Messages sent here route directly to this agent. When you type on your computer, desktop prompts will appear with `[PROMPT]`."
                    )

                    await self.sync_missing_history(entry, limit=10)
                else:
                    failures += 1
                    delay = min(600.0, 15.0 * (2 ** (failures - 1)))
                    self._group_create_backoff[fp] = (failures, time.time() + delay)
                    logger.error(
                        f"Failed to create community group for {group_title} "
                        f"(attempt {failures}); retrying in {delay:.0f}s"
                    )

            # Ensure exclusive pane assignment: detach pane_id from any other agent entry
            target_entry = existing or entry
            if target_entry:
                for other_fp, other_entry in list(self.registry.data.get("agents", {}).items()):
                    if other_entry is not target_entry and other_entry.get("active_pane_id") == pane_id:
                        logger.info(
                            f"Pane '{pane_id}' reassigned from '{other_entry.get('group_name')}' ({other_fp}) "
                            f"to '{target_entry.get('group_name')}' ({fp}). Marking previous session offline."
                        )
                        other_entry["active_pane_id"] = None
                        other_entry["status"] = "offline"
                        other_entry["last_typing_sent"] = 0
                        other_entry["awaiting_turn_completion"] = False
                        other_entry["wa_in_flight"] = False
                        if other_entry.get("group_jid"):
                            self._spawn(self.chat.send_typing(other_entry["group_jid"], "paused"))
                self.registry.save()
        self.registry.deduplicate_by_group_jid()
