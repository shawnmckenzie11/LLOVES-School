"""Helpers shared by test modules: the Postgres test URL and browser probes.

MCK-659 moved the copies of the Postgres URL, Chrome lookup, node env and
playwright-core probes here. Each test module keeps its own Chrome candidate
list and file check, so which binary it picks is unchanged.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def pg_admin_url() -> str:
    """Postgres admin URL for the live-presence tests, or empty when unset."""
    return (os.environ.get("LIVE_PRESENCE_TEST_URL") or "").strip()


def chrome_binary(candidates: tuple[str, ...], *, regular_file: bool = True) -> str:
    """First Chrome binary that exists, honouring LLOVES_E2E_CHROME, or empty.

    Args:
        candidates: Paths tried after LLOVES_E2E_CHROME, in order.
        regular_file: Check is_file when True, exists when False.
    """
    for path in (os.environ.get("LLOVES_E2E_CHROME", ""), *candidates):
        if path and (Path(path).is_file() if regular_file else Path(path).exists()):
            return path
    return ""


def node_path() -> str:
    """Directory node uses to resolve playwright-core, or empty."""
    return os.environ.get("LLOVES_E2E_NODE_PATH", "").strip()


def node_env() -> dict[str, str]:
    """Copy of the process env, with NODE_PATH when LLOVES_E2E_NODE_PATH is set."""
    env = {**os.environ}
    path = node_path()
    if path:
        env["NODE_PATH"] = path
    return env


def playwright_resolves_require(chrome: str) -> bool:
    """True when node, Chrome and a CommonJS resolve of playwright-core all work."""
    if not (shutil.which("node") and chrome):
        return False
    node_dir = os.environ.get("LLOVES_E2E_NODE_PATH", "/tmp/pw/node_modules")
    probe = subprocess.run(
        ["node", "-e", "require.resolve('playwright-core')"],
        env={**os.environ, "NODE_PATH": node_dir},
        capture_output=True,
        check=False,
    )
    return probe.returncode == 0


def playwright_resolves_from(chrome: str, script: str) -> bool:
    """True when node, Chrome and playwright-core resolve from script (under lms/e2e)."""
    if not (shutil.which("node") and chrome):
        return False
    probe = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            (
                "import { createRequire } from 'node:module';"
                f"createRequire(process.cwd() + '/lms/e2e/{script}')"
                ".resolve('playwright-core');"
            ),
        ],
        cwd=str(REPO_ROOT),
        env=node_env(),
        capture_output=True,
        check=False,
    )
    return probe.returncode == 0
