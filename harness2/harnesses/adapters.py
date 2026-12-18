# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""One adapter per harness: it knows that harness's config shape and nothing else.

Every adapter reads and writes a *single* file and never touches another
harness's. That is what keeps the harnesses peers rather than a nesting: there
is no shared state except the gateway they all point at, and no adapter
imports another.

Writes are always merge-with-backup. A harness config is the user's own file
(`~/.pi/agent/models.json`, `~/.claude/settings.json`), often carrying settings
this package knows nothing about; replacing it wholesale would destroy them.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .. import config, ninerouter
from .registry import HarnessSpec, match_models

# Nine-router is reached under this id inside every harness's own config.
GATEWAY_ID = config.NINEROUTER_PROVIDER_ID


@dataclass
class Result:
    """What an apply or a run produced."""

    ok: bool
    detail: str
    path: Path | None = None
    backup: Path | None = None
    stdout: str = ""


class ConfigError(config.ConfigError):
    """A harness config could not be read or written in the shape its adapter expects."""


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"{path} is not readable JSON: {exc}") from exc
    return data if isinstance(data, dict) else {}


def _backup(path: Path) -> Path | None:
    """Copy `path` aside before a write; None when there was nothing to back up."""
    if not path.is_file():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = path.with_suffix(path.suffix + f".bak-{stamp}")
    shutil.copy2(path, dest)
    return dest


def _write_json(path: Path, data: dict) -> Path | None:
    backup = _backup(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return backup


def _read_env(path: Path) -> dict[str, str]:
    """Parse a dotenv file into a dict; a missing file yields {}."""
    if not path.is_file():
        return {}
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            out[key] = value
    return out


def _write_env(path: Path, updates: dict[str, str], *, defaults: dict[str, str]) -> Path | None:
    """Merge `updates` into a dotenv file, preserving comments and line order.

    `updates` are written unconditionally — they are what `apply` exists to set.
    `defaults` are filled in only where the key is absent, so a value the user
    set by hand survives: the same merge-don't-clobber rule the other adapters
    follow for a harness config that is the user's own file. Written 0600,
    because this one carries a gateway key.
    """
    backup = _backup(path)
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    present: set[str] = set()
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            present.add(stripped.partition("=")[0].strip())
    merged = {**{k: v for k, v in defaults.items() if k not in present}, **updates}
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.partition("=")[0].strip()
            if key in merged:
                out.append(f"{key}={merged[key]}")
                seen.add(key)
                continue
        out.append(line)
    out.extend(f"{key}={value}" for key, value in merged.items() if key not in seen)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out).rstrip("\n") + "\n", encoding="utf-8")
    path.chmod(0o600)
    return backup


class Adapter:
    """Base adapter: read/write one config, describe one harness."""

    def __init__(self, spec: HarnessSpec):
        self.spec = spec

    # -- reading ---------------------------------------------------------

    def current(self) -> dict:
        raise NotImplementedError

    def configured_models(self) -> list[str]:
        """Model ids this harness currently lists for the gateway."""
        raw = self.current().get(GATEWAY_ID) or {}
        models = raw.get("models") or []
        out = []
        for entry in models:
            out.append(entry if isinstance(entry, str) else str(entry.get("id", "")))
        return [m for m in out if m]

    # -- writing ---------------------------------------------------------

    def apply(self, *, allow: list[str] | None = None) -> Result:
        raise NotImplementedError

    # -- running ---------------------------------------------------------

    def _refuse_run_detail(self) -> str:
        """Why `run` refuses a harness with can_run = false.

        Not "no non-interactive mode" for every harness: claude-desktop genuinely
        has none, but others are declared unrunnable for a different reason and
        the message must say which, or the refusal misdiagnoses itself.
        """
        return f"{self.spec.label} has no non-interactive mode"

    def run(self, prompt: str, *, model: str, cwd: Path, timeout: int = 600) -> Result:
        if not self.spec.can_run:
            return Result(False, self._refuse_run_detail())
        if not self.spec.binary or shutil.which(self.spec.binary) is None:
            return Result(False, f"{self.spec.binary or 'binary'} not on PATH")
        argv = [self.spec.binary]
        for part in self.spec.headless:
            argv.append(prompt if part == "{prompt}" else part)
        if model and self.spec.model_flag:
            argv += [self.spec.model_flag, model]
        env = {**os.environ, **self.spec.env}
        for leak in self.run_env_drop():
            env.pop(leak, None)
        env.update(self.run_env_set())
        try:
            proc = subprocess.run(
                argv, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return Result(False, f"{type(exc).__name__}: {exc}")
        out = (proc.stdout or "").strip()
        return Result(proc.returncode == 0, f"exit {proc.returncode}", stdout=out)

    def run_env_set(self, *, workspace: Path | None = None) -> dict[str, str]:
        """Env a harness needs to reach the gateway; empty when its config suffices.

        `workspace` is the directory the run will work in, for the harnesses that
        fence their own filesystem access around it.
        """
        return {}

    def run_env_drop(self) -> tuple[str, ...]:
        """Ambient vars that would override the harness's own config."""
        return ()

    # -- reporting -------------------------------------------------------

    def describe(self) -> dict:
        return {
            "id": self.spec.id,
            "label": self.spec.label,
            "installed": self.spec.installed(),
            "config": str(self.spec.config_path),
            "format": self.spec.config_format,
            "can_run": self.spec.can_run,
            "configured": self.configured_models() if self.spec.installed() else [],
        }


class PiAdapter(Adapter):
    """pi: {"providers": {"9router": {baseUrl, api, apiKey, models: [{id}]}}}."""

    def current(self) -> dict:
        data = _read_json(self.spec.config_path)
        return {"providers": data.get("providers") or {}}

    def configured_models(self) -> list[str]:
        prov = (self.current()["providers"] or {}).get(GATEWAY_ID) or {}
        return [str(m.get("id")) for m in (prov.get("models") or []) if m.get("id")]

    def apply(self, *, allow: list[str] | None = None) -> Result:
        data = _read_json(self.spec.config_path)
        providers = data.get("providers")
        if not isinstance(providers, dict):
            providers = {}
        existing = providers.get(GATEWAY_ID) or {}
        models = allow or list(existing_models(existing))
        providers[GATEWAY_ID] = {
            **existing,
            "baseUrl": config.NINEROUTER_BASE_URL,
            "api": existing.get("api", "openai-completions"),
            "apiKey": config.NINEROUTER_API_KEY,
            "models": [{"id": mid} for mid in models],
        }
        data["providers"] = providers
        backup = _write_json(self.spec.config_path, data)
        return Result(True, f"{len(models)} models", self.spec.config_path, backup)


def existing_models(provider: dict) -> list[str]:
    return [str(m.get("id")) for m in (provider.get("models") or []) if m.get("id")]


class OpencodeAdapter(Adapter):
    """opencode: {"provider": {"9router": {npm, options:{baseURL,apiKey}, models}}}.

    `provider` is singular on purpose — v1.14.18 rejects `providers`, which is
    the key the newer desktop config uses.
    """

    def current(self) -> dict:
        data = _read_json(self.spec.config_path)
        return {"provider": data.get("provider") or {}}

    def configured_models(self) -> list[str]:
        prov = (self.current()["provider"] or {}).get(GATEWAY_ID) or {}
        return [str(k) for k in (prov.get("models") or {})]

    def run_env_set(self, *, workspace: Path | None = None) -> dict[str, str]:
        """Point the run at Harness2's own config home, and fence its file access.

        v1.14.18 aborts on a global config written for a newer schema -- the
        user's `~/.config/opencode/opencode.json` carries the desktop `providers`
        key and is rejected outright -- so a run that reads it dies before the
        first model call. The benchmark runners set this themselves; the
        manifest-driven path reaches it through here.

        Without OPENCODE_PERMISSION the session auto-rejects reads of its own
        working tree, so the agent stops after its first tool call.
        """
        env = {"XDG_CONFIG_HOME": str(ninerouter.config_home())}
        if workspace is not None:
            allow = {"*": "deny", str(workspace): "allow", f"{workspace}/**": "allow"}
            env["OPENCODE_PERMISSION"] = json.dumps({"external_directory": allow})
        return env

    def apply(self, *, allow: list[str] | None = None) -> Result:
        data = _read_json(self.spec.config_path)
        providers = data.get("provider")
        if not isinstance(providers, dict):
            providers = {}
        existing = providers.get(GATEWAY_ID) or {}
        models = allow if allow is not None else list(existing.get("models") or {})
        providers[GATEWAY_ID] = {
            "npm": existing.get("npm", "@ai-sdk/openai-compatible"),
            "name": existing.get("name", "9router"),
            "options": {
                **(existing.get("options") or {}),
                "baseURL": config.NINEROUTER_BASE_URL,
                "apiKey": config.NINEROUTER_API_KEY,
            },
            "models": {mid: {"name": mid, "tool_call": True} for mid in models},
        }
        data["provider"] = providers
        backup = _write_json(self.spec.config_path, data)
        return Result(True, f"{len(models)} models", self.spec.config_path, backup)


class DeepseekAdapter(Adapter):
    """dsh: a YAML patch array; the gateway entry id is `llm-pi-ai`.

    Credentials here are a CredentialRef (`apiKeyEnv` names an env var), so this
    adapter never writes a secret — it writes the var *name* and the base URL.
    """

    def current(self) -> dict:
        try:
            import yaml  # noqa: PLC0415 - optional, only this adapter needs it
        except ImportError:
            return {"_note": "pyyaml not installed; install it to read the dsh patch"}
        if not self.spec.config_path.is_file():
            return {}
        data = yaml.safe_load(self.spec.config_path.read_text(encoding="utf-8")) or []
        for entry in data if isinstance(data, list) else []:
            if entry.get("id") == "llm-pi-ai":
                return {"llm-pi-ai": entry.get("config") or {}}
        return {}

    def configured_models(self) -> list[str]:
        cfg = self.current().get("llm-pi-ai") or {}
        prov = (cfg.get("providers") or {}).get(GATEWAY_ID) or {}
        return [str(m.get("id")) for m in (prov.get("models") or []) if m.get("id")]

    def apply(self, *, allow: list[str] | None = None) -> Result:
        try:
            import yaml  # noqa: PLC0415
        except ImportError as exc:
            raise ConfigError(
                "the deepseek adapter needs pyyaml: uv pip install pyyaml"
            ) from exc
        data = []
        if self.spec.config_path.is_file():
            data = yaml.safe_load(self.spec.config_path.read_text(encoding="utf-8")) or []
        if not isinstance(data, list):
            raise ConfigError(f"{self.spec.config_path} is not a YAML patch array")
        models = allow if allow is not None else self.configured_models()
        entry = next((e for e in data if e.get("id") == "llm-pi-ai"), None)
        if entry is None:
            entry = {"id": "llm-pi-ai", "name": "@deepseek-ai/dsh-llm-pi-ai", "config": {}}
            data.append(entry)
        cfg = entry.setdefault("config", {})
        providers = cfg.setdefault("providers", {})
        existing = providers.get(GATEWAY_ID) or {}
        providers[GATEWAY_ID] = {
            **existing,
            "apiKeyEnv": "NINEROUTER_API_KEY",
            "api": existing.get("api", "openai-completions"),
            "baseURL": config.NINEROUTER_BASE_URL,
            "models": [{"id": mid} for mid in models],
        }
        # dsh takes no --model flag: the headless profile reads its model from the
        # `agent-default-model` plugin, so a provider entry alone leaves the run
        # with no model selected.
        #
        # The manifest's `default_model` picks it, not the first entry of the
        # group: the group is sorted by nothing in particular, so taking `models[0]`
        # chose whichever id happened to come first and silently ignored the one
        # the manifest named. It must also be IN the group, or the profile would
        # name a model its own provider list does not offer -- dsh then fails with
        # `has no configured model`, which reads as a broken harness.
        if models:
            default = next((e for e in data if e.get("id") == "agent-default-model"), None)
            if default is None:
                default = {
                    "id": "agent-default-model",
                    "name": "@deepseek-ai/dsh-agent-default-model",
                    "config": {},
                }
                data.append(default)
            preferred = self.spec.default_model if self.spec.default_model in models else ""
            default.setdefault("config", {})["provider"] = GATEWAY_ID
            default["config"]["model"] = preferred or models[0]
        backup = _backup(self.spec.config_path)
        self.spec.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.spec.config_path.write_text(
            yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8"
        )
        return Result(True, f"{len(models)} models", self.spec.config_path, backup)

    def run_env_set(self, *, workspace: Path | None = None) -> dict[str, str]:
        return {"NINEROUTER_API_KEY": config.NINEROUTER_API_KEY}


class ClaudeCodeAdapter(Adapter):
    """claude code: `~/.claude/settings.json`, pointed at the gateway via `env`.

    The CLI reads ANTHROPIC_BASE_URL / ANTHROPIC_AUTH_TOKEN, and 9router serves
    the Anthropic Messages protocol, so no proxy is needed. Only the `env` block
    is touched; hooks, plugins and marketplaces survive untouched.
    """

    def current(self) -> dict:
        data = _read_json(self.spec.config_path)
        return {"env": data.get("env") or {}}

    def configured_models(self) -> list[str]:
        env = self.current().get("env") or {}
        return [v for k, v in env.items() if k.startswith("ANTHROPIC_DEFAULT_") and v]

    def apply(self, *, allow: list[str] | None = None) -> Result:
        data = _read_json(self.spec.config_path)
        env = data.get("env")
        if not isinstance(env, dict):
            env = {}
        models = allow if allow is not None else self.configured_models()
        env.update(
            {
                "ANTHROPIC_BASE_URL": config.NINEROUTER_BASE_URL.removesuffix("/v1"),
                # A gateway key is a bearer token, not an upstream Anthropic key.
                # Setting ANTHROPIC_API_KEY as well makes the CLI choose between
                # two credentials and hang; the token alone authenticates.
                "ANTHROPIC_AUTH_TOKEN": config.NINEROUTER_API_KEY,
            }
        )
        env.pop("ANTHROPIC_API_KEY", None)
        # The three aliases must keep their meanings: SONNET is the workhorse,
        # OPUS the hardest tasks, HAIKU the cheap background model. Assigning by
        # list position would give them whatever the glob sort produced, so each
        # alias is matched to an id that actually carries its tier name.
        for alias, *needles in (
            ("ANTHROPIC_DEFAULT_SONNET_MODEL", "sonnet"),
            ("ANTHROPIC_DEFAULT_OPUS_MODEL", "opus"),
            ("ANTHROPIC_DEFAULT_HAIKU_MODEL", "haiku"),
        ):
            match = next((m for m in models if any(n in m for n in needles)), None)
            if match:
                env[alias] = match
            else:
                env.pop(alias, None)
        data["env"] = env
        backup = _write_json(self.spec.config_path, data)
        return Result(True, f"{len(models)} models", self.spec.config_path, backup)

    def run_env_set(self, *, workspace: Path | None = None) -> dict[str, str]:
        """Environment that keeps the CLI on the gateway."""
        env = {"ANTHROPIC_AUTH_TOKEN": config.NINEROUTER_API_KEY}
        if config.NINEROUTER_BASE_URL:
            env["ANTHROPIC_BASE_URL"] = config.NINEROUTER_BASE_URL.removesuffix("/v1")
        return env

    def run_env_drop(self) -> tuple[str, ...]:
        """Vars the ambient environment may carry that would override the config.

        A Claude Code session exports its own ANTHROPIC_* aliases (the session
        this was written in had `claude-opus-5[1m]`, which the gateway does not
        serve). Inherited, they beat settings.json and the run dies on a model
        that does not exist, so they are removed and the CLI re-reads them.
        ANTHROPIC_API_KEY goes too: two credentials make the CLI hang.
        """
        return (
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_MODEL",
            "ANTHROPIC_DEFAULT_OPUS_MODEL",
            "ANTHROPIC_DEFAULT_SONNET_MODEL",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL",
        )


class ClaudeDesktopAdapter(Adapter):
    """claude desktop: no endpoint of its own, so it is inventory-only.

    Its config holds UI preferences and MCP servers. The model surface it uses
    belongs to the `claude` CLI (see claude-code.toml), so this adapter reports
    rather than writes.
    """

    def current(self) -> dict:
        return _read_json(self.spec.config_path)

    def configured_models(self) -> list[str]:
        return []

    def apply(self, *, allow: list[str] | None = None) -> Result:
        return Result(
            False,
            "claude desktop has no model endpoint of its own; it runs Code sessions "
            "through the claude CLI — configure the claude-code harness instead",
            self.spec.config_path,
        )


class T3CodeAdapter(Adapter):
    """t3 code: a dotenv, because t3 keeps its state in a database.

    Every other peer here has a config file naming its models, so `apply` can
    rewrite the model group into it. t3 has no such file: provider instances and
    model selections live in a SQLite database under its home, so `allow` has
    nowhere to go and this adapter says so rather than inventing a model list.

    What it *can* write is the one file surface t3 does read — `service.env`,
    which the server inherits at startup. That is how t3's own docs point its
    claude provider at a gateway, so it is also how this peer joins 9router.
    """

    def _env_path(self) -> Path:
        return self.spec.config_path / "service.env"

    def _refuse_run_detail(self) -> str:
        return (
            f"{self.spec.label} has a headless mode, but its container holds only "
            f"t3 and no agent for it to drive; add one and set can_run = true in "
            f"its manifest. Its own UI is at http://127.0.0.1:5733"
        )

    def current(self) -> dict:
        return {"service_env": _read_env(self._env_path())}

    def configured_models(self) -> list[str]:
        # t3 names no models in a file to read. Returning [] is the honest
        # answer, and the same one claude-desktop gives for the same reason.
        return []

    def apply(self, *, allow: list[str] | None = None) -> Result:
        path = self._env_path()
        if not config.NINEROUTER_API_KEY:
            return Result(
                False,
                "HARNESS2_9ROUTER_API_KEY is not set, so there is no gateway key to "
                "hand t3; set it in .env and re-run",
                path,
            )
        updates = {}
        if config.NINEROUTER_BASE_URL:
            updates["ANTHROPIC_BASE_URL"] = config.NINEROUTER_BASE_URL.removesuffix("/v1")
        updates["ANTHROPIC_AUTH_TOKEN"] = config.NINEROUTER_API_KEY
        # Explicitly empty, not absent: a gateway key is a bearer token, and two
        # credentials make the CLI choose between them and hang (the same
        # hazard claude-code.toml records).
        updates["ANTHROPIC_API_KEY"] = ""
        # Defaults only: if you set a port by hand, `apply` must not move it.
        backup = _write_env(
            path,
            updates,
            defaults={"T3CODE_HOST": "127.0.0.1", "T3CODE_PORT": "5733"},
        )
        return Result(
            True,
            "gateway wired into service.env (models are chosen in T3 Code itself, "
            "so no model list is written); restart the container to apply",
            path,
            backup,
        )


class KiroCliAdapter(Adapter):
    """kiro-cli: `~/.kiro/settings/cli.json`, a flat map of dotted settings keys.

    Kiro authenticates to its own service and its model list is the account's
    entitlement (`kiro-cli chat --list-models`), not a gateway group. There is
    no base-URL setting in the binary to point at 9router, so `apply` cannot do
    what it does for every other peer; what it CAN write is the default model
    (`chat.defaultModel`), which is the manifest's `default_model` and not the
    caller's gateway-matched `allow` list -- writing a 9router id there would
    name a model Kiro does not serve.
    """

    def _settings_path(self) -> Path:
        return self.spec.config_path / "settings" / "cli.json"

    def current(self) -> dict:
        return {"settings": _read_json(self._settings_path())}

    def configured_models(self) -> list[str]:
        model = (self.current()["settings"] or {}).get("chat.defaultModel")
        return [str(model)] if model else []

    def apply(self, *, allow: list[str] | None = None) -> Result:
        path = self._settings_path()
        data = _read_json(path)
        # `allow` is the gateway's catalog; kiro serves its own ids, so it is
        # ignored on purpose rather than written.
        if self.spec.default_model:
            data["chat.defaultModel"] = self.spec.default_model
        backup = _write_json(path, data)
        chosen = data.get("chat.defaultModel") or "(unset)"
        return Result(
            True,
            f"chat.defaultModel={chosen} (Kiro serves its own account's models, so "
            f"no gateway model list is written and no gateway key is used)",
            path,
            backup,
        )


class OriAdapter(Adapter):
    """ori: `~/.ori`, OpenRouter's launcher — account-based, no gateway surface.

    Ori signs in to OpenRouter's own account (`ori login`, or
    `OPENROUTER_API_KEY`) and launches agents against OpenRouter's catalog, so
    there is no base-URL or key setting pointing at 9router and `apply` has
    nothing to write — a model list would name ids OpenRouter does not serve and
    a credential is the one thing an adapter must never touch. `configured_models`
    reads the one benign, readable knob: the last model a launch used.
    """

    def current(self) -> dict:
        data = _read_json(self.spec.config_path / "config.json")
        return {"permissions": data}

    def configured_models(self) -> list[str]:
        model = (self.current()["permissions"] or {}).get("model")
        return [str(model)] if model else []

    def apply(self, *, allow: list[str] | None = None) -> Result:
        return Result(
            True,
            "ori signs in to OpenRouter itself (`ori login`) and serves that "
            "account's catalog, so there is no gateway model list or key to "
            "write here",
            self.spec.config_path,
        )


class PerchAdapter(OriAdapter):
    """perch: `~/.perch`, Perch AI's terminal agent — account-based.

    Like ori and codebuddy, perch signs in to Perch's own service (`perch
    login`, Google/GitHub) and serves that account's models, so `apply` writes
    nothing: no gateway model group and no credential.
    """

    def apply(self, *, allow: list[str] | None = None) -> Result:
        return Result(
            True,
            "perch signs in to Perch AI itself (`perch login`) and serves that "
            "account's models, so there is no gateway model list or key to "
            "write here",
            self.spec.config_path,
        )

class CodebuddyAdapter(OriAdapter):
    """codebuddy: `~/.codebuddy`, Tencent's CodeBuddy Code — account-based.

    Like ori, codebuddy signs in to Tencent's own service (`/login`, or
    CODEBUDDY_API_KEY / CODEBUDDY_AUTH_TOKEN) and serves that account's model
    entitlement, so `apply` writes no gateway config or key. The one readable
    knob is the chosen model in `settings.json`.
    """

    def _settings_path(self) -> Path:
        return self.spec.config_path / "settings.json"

    def current(self) -> dict:
        return {"settings": _read_json(self._settings_path())}

    def configured_models(self) -> list[str]:
        model = (self.current()["settings"] or {}).get("model")
        return [str(model)] if model else []

    def apply(self, *, allow: list[str] | None = None) -> Result:
        return Result(
            True,
            "codebuddy signs in to Tencent itself (`codebuddy`, then /login) and "
            "serves that account's models, so there is no gateway model list or "
            "key to write here",
            self.spec.config_path,
        )

class FreePiAdapter(OriAdapter):
    """free-pi: `~/.free-pi`, Freepi's ad-funded coding agent — account-based.

    Like ori and perch, free-pi signs in to Freepi's own service (GitHub
    device flow or a guest trial) and serves the signed-in account's free
    catalog, so `apply` writes nothing: no gateway model group and no
    credential. Inventory-only entry: the CLI is a TUI with no headless mode
    (its CLI-args tests lock `-p`/`--print` and positional prompts as unknown
    args), so `run` refuses via can_run = false.
    """

    def apply(self, *, allow: list[str] | None = None) -> Result:
        return Result(
            True,
            "free-pi signs in to Freepi itself (GitHub device flow / guest "
            "trial) and serves that account's free catalog, so there is no "
            "gateway model list or key to write here",
            self.spec.config_path,
        )

class FreehandAdapter(Adapter):
    """freehand: `~/.freehand/config.json`, one flat model key + a CredentialRef.

    freehand's config is a single model selection, not a list, so the manifest
    group cannot be rewritten in full the way pi's `models` array can. What
    `apply` does instead is write the group's *default* model into `model` —
    the id the manifest says this harness should run — and wire the gateway's
    base URL and key-ref. The key is a name (`api_key_env`), not a literal, so
    no secret is written; the var is supplied at run time by `run_env_set`.
    """

    def current(self) -> dict:
        return _read_json(self.spec.config_path)

    def configured_models(self) -> list[str]:
        model = self.current().get("model")
        return [str(model)] if model else []

    def apply(self, *, allow: list[str] | None = None) -> Result:
        data = _read_json(self.spec.config_path)
        # The model is the id a run actually sends. Prefer the manifest's default
        # when it is in the allowed group, else the first allowed id, else keep
        # whatever it had (an explicit --model on the command line still works).
        chosen = data.get("model") or ""
        if not chosen or (allow and chosen not in allow):
            preferred = self.spec.default_model if self.spec.default_model in (allow or ()) else ""
            chosen = preferred or ((allow or [])[0] if allow else chosen)
        data.update(
            {
                "provider": "openai-chat",
                "model": chosen,
                "api_base": config.NINEROUTER_BASE_URL,
                "api_key_env": "NINEROUTER_API_KEY",
            }
        )
        backup = _write_json(self.spec.config_path, data)
        return Result(True, f"model={chosen}", self.spec.config_path, backup)

    def run_env_set(self, *, workspace: Path | None = None) -> dict[str, str]:
        return {"NINEROUTER_API_KEY": config.NINEROUTER_API_KEY}


ADAPTERS: dict[str, type[Adapter]] = {
    "pi": PiAdapter,
    "kiro-cli": KiroCliAdapter,
    "opencode": OpencodeAdapter,
    "deepseek": DeepseekAdapter,
    "claude-code": ClaudeCodeAdapter,
    "claude-desktop": ClaudeDesktopAdapter,
    "t3code": T3CodeAdapter,
    "freehand": FreehandAdapter,
    "ori": OriAdapter,
    "perch": PerchAdapter,
    "free-pi": FreePiAdapter,
    "codebuddy": CodebuddyAdapter,
}


def get_adapter(spec: HarnessSpec) -> Adapter:
    """The adapter named by the manifest, defaulting to the config format's."""
    key = spec.adapter or spec.config_format
    cls = ADAPTERS.get(key)
    if cls is None:
        cls = ADAPTERS.get(spec.config_format)
    if cls is None:
        raise ConfigError(
            f"no adapter for harness {spec.id!r} (adapter={key!r}); "
            f"known: {', '.join(sorted(ADAPTERS))}"
        )
    return cls(spec)


__all__ = ["ADAPTERS", "Adapter", "ConfigError", "Result", "get_adapter", "match_models"]
