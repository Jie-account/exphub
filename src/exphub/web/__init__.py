"""Lightweight local Web dashboard package for ExpHub."""

from exphub.web.app import create_web_app
from exphub.web.service import DashboardService

__all__ = ["DashboardService", "create_web_app"]
