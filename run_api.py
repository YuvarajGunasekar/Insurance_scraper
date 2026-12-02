"""Entry point for running the scraping API server."""

from __future__ import annotations

import logging
import os
import sys

import uvicorn

from config.settings import get_env_str, load_project_env


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _configure_root_console(level: int) -> None:
    """Add a stdout StreamHandler to the root logger if one is not already present.

    This ensures every module that uses logging.getLogger(__name__) also prints
    to the CMD window, not just the named 'scrape_api' logger.
    """
    root = logging.getLogger()
    if any(
        isinstance(h, logging.StreamHandler) and getattr(h, "stream", None) is sys.stdout
        for h in root.handlers
    ):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    handler.setLevel(level)
    root.addHandler(handler)
    root.setLevel(level)


def main() -> None:
    env_values = load_project_env()
    host = get_env_str("API_HOST", "127.0.0.1", env_file_values=env_values)
    port_raw = get_env_str("API_PORT", "8000", env_file_values=env_values)
    reload_flag = get_env_str("API_RELOAD", "false", env_file_values=env_values).lower() in {
        "1", "true", "yes", "on",
    }
    auth_token = os.getenv("API_AUTH_TOKEN", env_values.get("API_AUTH_TOKEN") or "").strip()
    log_level_name = get_env_str("LOG_LEVEL", "INFO", env_file_values=env_values).upper()
    log_level = getattr(logging, log_level_name, logging.INFO)

    # Route all Python logging to stdout so errors appear directly in CMD.
    _configure_root_console(log_level)

    try:
        port = int(port_raw)
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError as exc:
        raise ValueError(
            f"API_PORT must be an integer between 1 and 65535, got {port_raw!r}."
        ) from exc

    if host not in _LOOPBACK_HOSTS and not auth_token:
        sys.exit(
            "ERROR: Refusing to bind to a non-loopback host without API_AUTH_TOKEN set."
        )

    uvicorn.run(
        "api.main:app",
        host=host,
        port=port,
        reload=reload_flag,
        log_level=log_level_name.lower(),
    )


if __name__ == "__main__":
    main()
