#!/usr/bin/env python3
"""Check local web health and recover only the PTPBox web agent."""

from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable


AGENT_UNIT = "ptpbox-agent.service"
SYSTEMCTL = "/usr/bin/systemctl"
STATE_FILE = Path("/run/ptpbox-web-watchdog/state.json")
FAILURE_LIMIT = 3
COOLDOWN_SECONDS = 900
RESPONSE_LIMIT = 1024 * 1024


@dataclass(frozen=True)
class Health:
    failed: bool
    detail: str


@dataclass(frozen=True)
class State:
    failures: int = 0
    attempted: bool = False
    next_restart: float = 0.0


def get(route: str) -> tuple[int, bytes]:
    # Use the local service directly. Do not follow redirects or proxy settings.
    connection = http.client.HTTPConnection("127.0.0.1", 8090, timeout=2)
    try:
        connection.request("GET", route, headers={"Connection": "close"})
        response = connection.getresponse()
        if route == "/" and response.status == 200:
            return response.status, response.read(1)
        return response.status, response.read(RESPONSE_LIMIT + 1)
    finally:
        connection.close()


def object_body(body: bytes) -> dict:
    if len(body) > RESPONSE_LIMIT:
        return {}
    try:
        value = json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def check_web(fetch: Callable[[str], tuple[int, bytes]] = get) -> Health:
    limited_checks = []
    try:
        code, body = fetch("/healthz")
        if code != 200 or object_body(body).get("ok") is not True:
            return Health(True, f"/healthz returned HTTP {code} or an invalid health response")

        code, body = fetch("/")
        if code != 200 or not body:
            if code in (401, 403):
                limited_checks.append("dashboard requires authentication")
            elif code != 200 and object_body(body).get("error") == "web application is not installed":
                limited_checks.append("dashboard bundle is not installed; reinstall the static files")
            else:
                return Health(True, f"dashboard returned HTTP {code} or an empty page")

        code, body = fetch("/api/status")
        if code in (401, 403):
            limited_checks.append("status API requires authentication")
        else:
            status = object_body(body)
            if code != 200 or not status.get("hostname") or status.get("error"):
                return Health(True, f"/api/status returned HTTP {code} or an invalid status response")
    except (OSError, http.client.HTTPException) as exc:
        return Health(True, f"local HTTP probe failed ({type(exc).__name__})")
    return Health(False, "; ".join(limited_checks) or "local web checks passed")


def step(state: State, health: Health, now: float) -> tuple[State, bool]:
    if not health.failed:
        return State(next_restart=state.next_restart), False
    failures = min(state.failures + 1, FAILURE_LIMIT)
    if failures == FAILURE_LIMIT and not state.attempted and now >= state.next_restart:
        return State(failures, True, now + COOLDOWN_SECONDS), True
    return State(failures, state.attempted, state.next_restart), False


def read_state(path: Path) -> State:
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return State()
    result = State(**values)
    if (type(result.failures) is not int or not 0 <= result.failures <= FAILURE_LIMIT
            or type(result.attempted) is not bool
            or type(result.next_restart) not in {int, float}
            or not math.isfinite(result.next_restart) or result.next_restart < 0):
        raise ValueError("invalid watchdog state; refusing automatic recovery")
    return result


def save_state(path: Path, state: State) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False, encoding="utf-8") as handle:
        pending = Path(handle.name)
        try:
            json.dump(asdict(state), handle)
            handle.close()
            os.replace(pending, path)
        finally:
            pending.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-only", action="store_true", help="probe without changing any services or state")
    args = parser.parse_args()
    if args.check_only:
        health = check_web()
        print(health.detail, flush=True)
        return int(health.failed)

    state = read_state(STATE_FILE)
    status = subprocess.run([SYSTEMCTL, "is-active", "--quiet", AGENT_UNIT], timeout=4, check=False)
    if status.returncode != 0:
        if state.failures or state.attempted:
            save_state(STATE_FILE, State(next_restart=state.next_restart))
        return 0

    health = check_web()
    next_state, restart = step(state, health, time.monotonic())
    if state != next_state:
        save_state(STATE_FILE, next_state)
    if health.failed and state.failures < FAILURE_LIMIT:
        print(f"Web failure {next_state.failures}/{FAILURE_LIMIT}: {health.detail}", flush=True)
    elif not health.failed and (state.failures or health.detail != "local web checks passed"):
        print(health.detail, flush=True)
    if restart:
        print(f"Requesting one web-agent restart: {health.detail}", flush=True)
        return subprocess.run([SYSTEMCTL, "--no-block", "try-restart", AGENT_UNIT], timeout=4, check=False).returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
