"""
Registry persistence layer for mapping Herdr agents to WhatsApp community groups.
"""

import json
import logging
import os
from shepherd.config import COMMUNITY_JID

logger = logging.getLogger("shepherd.registry")


class ShepherdRegistry:
    def __init__(self, filepath: str):
        self.filepath = filepath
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
        """Saves registry data atomically using a temporary file to avoid corruption."""
        tmp_file = f"{self.filepath}.tmp.{os.getpid()}"
        try:
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2, ensure_ascii=False)
            os.replace(tmp_file, self.filepath)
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
        for fp, entry in self.data.get("agents", {}).items():
            if entry.get("group_jid") == group_jid:
                return fp, entry
        return None, None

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
