"""System health and configuration reference contracts."""

from __future__ import annotations

from ..expect import as_dict, require
from ..harness import Scenario, scenario

TOOLS = ["check_server_status", "get_projects_config"]


@scenario("system", "health_and_config", tools=TOOLS)
def health_and_config(sc: Scenario) -> None:
    health = as_dict(sc.call("check server status", "check_server_status", {}))
    require(health.get("status") == "healthy",
            f"check_server_status not healthy: {health}")
    config = as_dict(sc.call("get projects config reference", "get_projects_config", {}))
    require(int(config.get("instructions_max_bytes", 0)) > 0,
            f"get_projects_config missing instructions_max_bytes: {config}")
    require(int(config.get("trash_retention_days", 0)) > 0,
            f"get_projects_config missing trash_retention_days: {config}")
