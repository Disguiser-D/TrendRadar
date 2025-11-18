"""
Shared tool context.

This module initializes and caches all TrendRadar tool instances so that both
the MCP server and external HTTP API can reuse the same business logic.
"""

from __future__ import annotations

from pathlib import Path
from threading import Lock
from typing import Dict, Optional

from .tools.analytics import AnalyticsTools
from .tools.config_mgmt import ConfigManagementTools
from .tools.data_query import DataQueryTools
from .tools.search_tools import SearchTools
from .tools.system import SystemManagementTools

_tools_instances: Dict[str, object] = {}
_project_root: Optional[Path] = None
_lock = Lock()


def _resolve_project_root(project_root: Optional[str]) -> Optional[Path]:
    """Resolve the project root path."""
    if not project_root:
        return None
    return Path(project_root).expanduser().resolve()


def get_toolkit(project_root: Optional[str] = None) -> Dict[str, object]:
    """
    Return initialized tool instances; create them on first call.

    Args:
        project_root: Optional project root. If provided at first call, all
                      tools share this path; later different paths are ignored.

    Returns:
        A dictionary of initialized tool instances.
    """
    global _tools_instances, _project_root

    with _lock:
        # Return immediately if already initialized
        if _tools_instances:
            # Record root on first initialization; ignore later mismatched args
            if project_root and _project_root is None:
                _project_root = _resolve_project_root(project_root)
            return _tools_instances

        resolved_root = _resolve_project_root(project_root)
        _project_root = resolved_root
        root_str = str(resolved_root) if resolved_root else None

        _tools_instances = {
            "data": DataQueryTools(root_str),
            "analytics": AnalyticsTools(root_str),
            "search": SearchTools(root_str),
            "config": ConfigManagementTools(root_str),
            "system": SystemManagementTools(root_str),
        }
        return _tools_instances


def get_configured_root() -> Optional[Path]:
    """返回当前缓存的项目根目录，供需要暴露该信息的模块使用。"""
    return _project_root
