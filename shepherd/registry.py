"""
Registry persistence layer for mapping Herdr agents to WhatsApp community groups.
"""

import json
import logging
import os
from shepherd.config import COMMUNITY_JID
from shepherd.utils import append_synced_ids

logger = logging.getLogger("shepherd.registry")


class ShepherdRegistry:
    def __init__(self, filepath: str):
        self.filepath = filepath
        self._last_saved: str | None = None
        self.data = self._load()

    def _load(self) -> dict:
        if os.path.exists(self.filepath):
            try:
                with open(self.filepath, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                logger.error(f"Failed to load registry: {e}")
        return {"agents": {}, "community_jid": COMMUNITY_JID}

    def save(self):
        """Saves registry data atomically using a temporary file to avoid corruption.

        The poll loop calls this many times per tick, so unchanged data is not rewritten.
        """
        try:
            serialized = json.dumps(self.data, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.error(f"Failed to serialize registry: {e}")
            return
        if serialized == self._last_saved and os.path.exists(self.filepath):
            return
        tmp_file = f"{self.filepath}.tmp.{os.getpid()}"
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.filepath)), mode=0o700, exist_ok=True)
            # It holds prompts and replies: private to this user
            with open(tmp_file, "w", encoding="utf-8", opener=lambda p, fl: os.open(p, fl, 0o600)) as f:
                f.write(serialized)
            os.replace(tmp_file, self.filepath)
            self._last_saved = serialized
        except Exception as e:
            logger.error(f"Failed to save registry: {e}")
            if os.path.exists(tmp_file):
                try:
                    os.remove(tmp_file)
                except Exception:
                    pass

    def get_by_fingerprint(self, fp: str) -> dict | None:
        return self.data.get("agents", {}).get(fp)

    def get_by_group_jid(self, group_jid: str) -> tuple[str, dict] | tuple[None, None]:
        best_fp = None
        best_entry = None
        for fp, entry in self.data.get("agents", {}).items():
            if entry.get("group_jid") == group_jid:
                # Prioritize active/online entries over stale/offline ones
                if entry.get("status") == "online" and entry.get("active_pane_id"):
                    return fp, entry
                if best_entry is None:
                    best_fp = fp
                    best_entry = entry
                elif entry.get("status") == "online":
                    best_fp = fp
                    best_entry = entry
                elif entry.get("last_active_at", 0) > best_entry.get("last_active_at", 0):
                    best_fp = fp
                    best_entry = entry
        return best_fp, best_entry

    def deduplicate_by_group_jid(self) -> int:
        """Deduplicates multiple registry entries sharing the same group_jid, keeping the active/latest one."""
        agents = self.data.get("agents", {})
        from collections import defaultdict
        by_jid = defaultdict(list)
        for fp, entry in agents.items():
            jid = entry.get("group_jid")
            if jid:
                by_jid[jid].append((fp, entry))

        removed_count = 0
        for jid, entries in by_jid.items():
            if len(entries) <= 1:
                continue

            def sort_key(item):
                fp, e = item
                is_live = 1 if (e.get("status") == "online" and e.get("active_pane_id")) else 0
                is_online = 1 if e.get("status") == "online" else 0
                return (is_live, is_online, e.get("last_active_at", 0))

            sorted_entries = sorted(entries, key=sort_key, reverse=True)
            canonical_fp, canonical_entry = sorted_entries[0]

            merged_list = list(canonical_entry.get("synced_msg_ids", []))
            for fp, discarded in sorted_entries[1:]:
                merged_list = append_synced_ids(merged_list, discarded.get("synced_msg_ids", []), max_bound=1000)
                del agents[fp]
                removed_count += 1
                logger.info(f"Deduplicated duplicate registry key '{fp}' for group '{canonical_entry.get('group_name')}'.")

            canonical_entry["synced_msg_ids"] = merged_list

        if removed_count > 0:
            self.save()
        return removed_count

    def register_agent(self, fp: str, entry: dict):
        if "agents" not in self.data:
            self.data["agents"] = {}
        self.data["agents"][fp] = entry
        self.save()

    def prune_stale_agents(self, max_offline_hours: float = 72.0) -> int:
        """Removes offline agents older than max_offline_hours from the registry."""
        import time
        now = time.time()
        max_age_seconds = max_offline_hours * 3600
        agents = self.data.get("agents", {})
        stale_keys = []

        for fp, entry in agents.items():
            status = entry.get("status")
            last_active = entry.get("last_active_at", 0)
            if status == "offline" and (now - last_active) > max_age_seconds:
                stale_keys.append(fp)

        for fp in stale_keys:
            del agents[fp]

        if stale_keys:
            self.save()
            logger.info(f"Pruned {len(stale_keys)} stale offline agent(s) from registry.")

        return len(stale_keys)
