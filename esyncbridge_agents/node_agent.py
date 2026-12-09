"""esyncbridge-node: run this on your own machine so the gateway (and the chat users NODE_ACL allows) can send prompts
to coding agents installed there: Claude Code, Codex CLI, Gemini CLI, or your own command.

Outbound HTTPS only: the node long-polls the gateway, so it needs no open port and no VPN. It joins with a pre-auth
key, gets its own node token (kept in NODE_STATE_FILE, mode 600), and an admin approves it (unless the gateway sets
NODE_AUTO_APPROVE). Revoke it from the gateway at any time.

Env:
  NODE_GATEWAY_URL   https://your-gateway (http://localhost / 127.0.0.1 allowed for development)
  NODE_PREAUTH_KEY   one of the gateway's NODE_AUTH_KEYS (needed to join; not passed to runners)
  NODE_NAME          default: this machine's hostname, lowercased
  NODE_RUNNERS       runners to enable, comma-separated: claude, codex, gemini, or names from NODE_RUNNERS_JSON.
                     Nothing runs unless listed here.
  NODE_RUNNERS_JSON  custom runners: {"name": ["/path/to/cmd", "--flag", "{prompt}"]}. "{prompt}" must be its own
                     argument; commands run without a shell, so the prompt is never parsed by one.
  NODE_WORKDIR       working directory for runs (default: the current directory)
  NODE_TASK_TIMEOUT  seconds per run (default 900)
  NODE_OUTPUT_LIMIT  characters of output sent back (default 20000)
  NODE_STATE_FILE    default ~/.config/esyncbridge-node/<name>.json

The built-in runners pass no permission-bypass flags: each CLI keeps its own non-interactive defaults (for example,
Claude Code in -p mode only uses tools you have allowed in its settings). Grant more in that CLI's own config.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

log = logging.getLogger("esyncbridge_agents.node")

BUILTIN_RUNNERS: dict[str, list[str]] = {
    "claude": ["claude", "-p", "{prompt}"],
    "codex": ["codex", "exec", "{prompt}"],
    "gemini": ["gemini", "-p", "{prompt}"],
}
PLACEHOLDER = "{prompt}"
POLL_WAIT = 25


def env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def load_runners() -> dict[str, list[str]]:
    """The runners this node enables: NODE_RUNNERS names, resolved against built-ins and NODE_RUNNERS_JSON."""
    known = dict(BUILTIN_RUNNERS)
    raw = env("NODE_RUNNERS_JSON")
    if raw:
        custom = json.loads(raw)
        if not isinstance(custom, dict):
            raise ValueError("NODE_RUNNERS_JSON must be a JSON object")
        for name, argv in custom.items():
            if not (isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv)
                    and argv.count(PLACEHOLDER) == 1):
                raise ValueError(f"Runner '{name}' must be a list of strings with exactly one \"{PLACEHOLDER}\"")
            if argv[0].lower().endswith((".cmd", ".bat")):  # Windows runs these through cmd.exe: not shell-free
                raise ValueError(f"Runner '{name}': .cmd/.bat commands are not allowed; point to an executable")
            known[str(name).lower()] = argv
    enabled = {}
    for name in (n.strip().lower() for n in (env("NODE_RUNNERS") or "").split(",") if n.strip()):
        if name not in known:
            raise ValueError(f"Unknown runner '{name}' (known: {', '.join(sorted(known))})")
        if not re.match(r"^[a-z][a-z0-9_-]{0,31}$", name):
            raise ValueError(f"Runner name '{name}' must match [a-z][a-z0-9_-]{{0,31}}")
        enabled[name] = known[name]
    return enabled


def build_argv(template: list[str], prompt: str) -> list[str]:
    return [prompt if part == PLACEHOLDER else part for part in template]


def child_env() -> dict[str, str]:
    """Runners never see this node's own credentials."""
    return {k: v for k, v in os.environ.items() if not k.startswith("NODE_")}


def run_task(task: dict, runners: dict[str, list[str]], workdir: str | None = None, timeout: float = 900,
             limit: int = 20_000) -> tuple[bool, str, int | None]:
    prompt = str(task.get("prompt") or "").strip()
    runner = str(task.get("runner") or "")
    if runner not in runners:
        return False, f"Runner '{runner}' is not enabled on this node", None
    if not prompt or prompt.startswith("-"):
        return False, "Refused: empty prompt or prompt starting with '-'", None
    posix = os.name == "posix"
    # Output goes to temp files (not memory), and the runner gets its own process group so a timeout can stop
    # everything it started, not just the direct child.
    with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
        try:
            proc = subprocess.Popen(  # noqa: S603 - fixed argv from local config; prompt is one argument; no shell
                build_argv(runners[runner], prompt), cwd=workdir or None, env=child_env(),
                stdin=subprocess.DEVNULL, stdout=out_f, stderr=err_f, start_new_session=posix)
        except FileNotFoundError:
            return False, f"Runner '{runner}' is not installed on this node ({runners[runner][0]} not found)", None
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill(proc, posix)
            return False, f"Timed out after {timeout:.0f}s", None
        stdout, stderr = _read(out_f, limit), _read(err_f, limit)
    output = stdout.strip()
    if code != 0 and stderr.strip():
        output = (output + "\n\n[stderr]\n" + stderr.strip()).strip()
    if len(output) > limit:
        output = output[:limit] + f"\n[output truncated at {limit} characters]"
    return code == 0, output or "(no output)", code


def _read(f: Any, limit: int) -> str:
    f.seek(0)
    return f.read(limit * 4 + 1).decode("utf-8", errors="replace")


def _kill(proc: subprocess.Popen, posix: bool) -> None:
    try:
        if posix:
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()


class NodeClient:
    def __init__(self, gateway: str, name: str, runners: dict[str, list[str]], state_file: Path,
                 preauth: str | None = None, session: Any = None, workdir: str | None = None,
                 timeout: float = 900, limit: int = 20_000, poll_wait: float = POLL_WAIT,
                 sleep=time.sleep):
        self.gateway = gateway.rstrip("/")
        self.name = name
        self.runners = runners
        self.state_file = state_file
        self.preauth = preauth
        self.http = session or requests.Session()
        self.workdir, self.timeout, self.limit, self.poll_wait = workdir, timeout, limit, poll_wait
        self.sleep = sleep
        self.token: str | None = self._load_token()
        self.backoff = 1.0

    def _load_token(self) -> str | None:
        try:
            return json.loads(self.state_file.read_text()).get("token")
        except (OSError, ValueError, AttributeError):
            return None

    def _save_token(self, token: str | None) -> None:
        if token is None:
            self.state_file.unlink(missing_ok=True)
            return
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.state_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)  # also tighten a file that already existed
        with os.fdopen(fd, "w") as f:
            json.dump({"name": self.name, "token": token}, f)

    def register(self) -> bool:
        if not self.preauth:
            log.error("Not registered and NODE_PREAUTH_KEY is not set")
            return False
        r = self.http.post(f"{self.gateway}/v1/node/register", timeout=30,
                           headers={"Authorization": f"Bearer {self.preauth}"},
                           json={"name": self.name, "runners": sorted(self.runners), "hostname": socket.gethostname()})
        if r.status_code != 200:
            log.error("Registration failed (%s): %s", r.status_code, _detail(r))
            return False
        body = r.json()
        self.token = body["token"]
        self._save_token(self.token)
        log.info("Registered as %s (%s)", body["name"], body["status"])
        return True

    def _register_or_back_off(self) -> bool:
        """register(), but an unreachable gateway backs off and keeps the node running instead of crashing it."""
        try:
            return self.register()
        except requests.RequestException as e:
            log.warning("Gateway unreachable while registering: %s (retrying in %.0fs)", e, self.backoff)
            self.sleep(self.backoff)
            self.backoff = min(self.backoff * 2, 60)
            return True

    def step(self) -> bool:
        """One poll. Returns False when the node should stop (revoked, or cannot authenticate)."""
        if self.token is None:
            if not self._register_or_back_off():
                return False
            if self.token is None:  # gateway unreachable; backed off, try again next step
                return True
        try:
            r = self.http.get(f"{self.gateway}/v1/node/poll", params={"wait": self.poll_wait},
                              headers={"Authorization": f"Bearer {self.token}"}, timeout=self.poll_wait + 15)
        except requests.RequestException as e:
            log.warning("Gateway unreachable: %s (retrying in %.0fs)", e, self.backoff)
            self.sleep(self.backoff)
            self.backoff = min(self.backoff * 2, 60)
            return True
        if r.status_code == 204:
            self.backoff = 1.0
            return True
        if r.status_code == 200:
            self.backoff = 1.0
            self.handle(r.json())
            return True
        if r.status_code == 409:
            log.info("Waiting for an admin to approve node '%s'", self.name)
            self.sleep(10)
            return True
        if r.status_code == 403:
            log.error("This node was revoked by the gateway admin; stopping")
            return False
        if r.status_code == 401:
            log.warning("Gateway does not know this node's token; registering again")
            self.token = None
            self._save_token(None)
            return self._register_or_back_off()
        log.warning("Unexpected poll response %s: %s", r.status_code, _detail(r))
        self.sleep(self.backoff)
        self.backoff = min(self.backoff * 2, 60)
        return True

    def handle(self, task: dict) -> None:
        log.info("Running task %s with %s", task.get("id"), task.get("runner"))
        ok, output, code = run_task(task, self.runners, self.workdir, self.timeout, self.limit)
        for attempt in range(5):
            try:
                r = self.http.post(f"{self.gateway}/v1/node/tasks/{task['id']}/result", timeout=30,
                                   headers={"Authorization": f"Bearer {self.token}"},
                                   json={"ok": ok, "output": output, "exit_code": code})
                if r.status_code < 500:
                    if r.status_code != 200:
                        log.warning("Result for %s rejected (%s): %s", task.get("id"), r.status_code, _detail(r))
                    return
            except requests.RequestException as e:
                log.warning("Could not report result for %s: %s", task.get("id"), e)
            self.sleep(min(2 ** attempt, 30))
        log.error("Gave up reporting result for %s", task.get("id"))

    def run_forever(self) -> int:
        while self.step():
            pass
        return 1


def _detail(r: Any) -> str:
    try:
        return str(r.json().get("detail"))
    except (ValueError, AttributeError):
        return str(getattr(r, "text", ""))[:200]


def _check_url(url: str) -> bool:
    parsed = urlparse(url)
    local = parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1")
    return bool(parsed.scheme == "https" and parsed.hostname) or local


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="esyncbridge-node", description=__doc__.split("\n\n")[0])
    parser.add_argument("--once", action="store_true", help="poll once and exit (for testing)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=env("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")

    gateway = env("NODE_GATEWAY_URL")
    if not gateway or not _check_url(gateway):
        log.error("NODE_GATEWAY_URL must be https:// (or http://localhost for development)")
        return 2
    try:
        runners = load_runners()
    except ValueError as e:
        log.error("%s", e)
        return 2
    if not runners:
        log.error("NODE_RUNNERS is empty: enable at least one runner, e.g. NODE_RUNNERS=claude")
        return 2
    try:
        timeout = float(env("NODE_TASK_TIMEOUT", "900") or 900)
        limit = int(env("NODE_OUTPUT_LIMIT", "20000") or 20000)
    except ValueError:
        log.error("NODE_TASK_TIMEOUT must be a number of seconds and NODE_OUTPUT_LIMIT a whole number of characters")
        return 2
    if timeout <= 0 or limit <= 0:
        log.error("NODE_TASK_TIMEOUT and NODE_OUTPUT_LIMIT must be greater than zero")
        return 2
    name = (env("NODE_NAME") or socket.gethostname().split(".")[0]).lower()
    state_file = env("NODE_STATE_FILE")
    default_state = Path.home() / ".config" / "esyncbridge-node" / f"{name}.json"
    state = Path(state_file).expanduser() if state_file else default_state
    workdir = Path(env("NODE_WORKDIR") or os.getcwd()).resolve()
    if state.resolve().is_relative_to(workdir):
        log.warning("NODE_STATE_FILE is inside the runners' working directory; runners could read the node token")
    client = NodeClient(gateway, name, runners, state, preauth=env("NODE_PREAUTH_KEY"),
                        workdir=env("NODE_WORKDIR"), timeout=timeout, limit=limit)
    if args.once:
        return 0 if client.step() else 1
    try:
        return client.run_forever()
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
