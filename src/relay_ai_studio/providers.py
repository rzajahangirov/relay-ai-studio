"""Subscription-backed CLI adapters and the local routing table."""
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import time
import tomllib
import uuid

from relay_ai_studio.processes import OwnedProcess, WorkerError


TOKEN = re.compile(r"[a-z0-9][a-z0-9._-]{0,70}")
EFFORT_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent")
EFFORTS = frozenset(EFFORT_ORDER)
PROVIDERS = ("codex", "agy")


def account_fingerprint(account, home):
    identity = account.get("accountId") or account.get("email")
    if not isinstance(identity, str) or not identity.strip():
        return None
    folder = home / "runtime"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "account-salt"
    try:
        with path.open("xb") as stream:
            stream.write(os.urandom(32))
    except FileExistsError:
        pass
    key = path.read_bytes()
    if len(key) != 32:
        raise WorkerError("Local account fingerprint salt is unavailable.")
    identity = identity.strip().lower() + "|" + str(account.get("planType") or "")
    return hmac.new(key, identity.encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def codex_identity(reply):
    """Use only identity provided by account/read, never a credential cache."""
    account = dict(reply.get("account") or {})
    if isinstance(reply.get("userId"), str) and reply["userId"]:
        account["accountId"] = reply["userId"]
    return account
FULL_ACCESS_MODE = "full-access"
AGY_FULL_ACCESS_LIMIT = (
    "Antigravity Gemini/Claude cannot use Relay Full Access. "
    "Relay blocks terminal commands in the Antigravity worker policy. "
    "Select Codex or choose Workspace Access."
)
PRIVATE_GLOBS = ("**/.env", "**/.env.*", "**/*.pem", "**/*.key", "**/*.pfx", "**/*.p12",
                 "**/*.dcm", "**/credentials.json", "**/secrets.json", "**/patient-data/**",
                 "**/patient-records/**")
BUILD_GLOBS = ("**/node_modules/**", "**/target/**", "**/.venv/**")


@dataclass(frozen=True)
class Model:
    provider: str
    slug: str
    effort: str

    @property
    def group(self):
        if self.provider == "codex":
            return "codex"
        return "agy-claude" if self.slug.startswith("claude-") else "agy-gemini"

    @property
    def family(self):
        # Antigravity publishes separate slugs for each effort; Codex keeps one slug.
        return self.slug.removesuffix(f"-{self.effort}") if self.provider == "agy" else self.slug

    @property
    def pin(self):
        return f"{self.provider}:{self.slug}:{self.effort}"

    def supports_scope(self, scope):
        return scope in {"auto", self.provider, self.group}


def safe_env():
    env = os.environ.copy()
    blocked = re.compile(r"(^|_)(API_?KEY|TOKEN|SECRET|PASSWORD|CREDENTIALS?)($|_)")
    for name in list(env):
        if blocked.search(name.upper()) or name.upper() in {
            "OPENAI_BASE_URL", "CODEX_MODEL_PROVIDER", "ANTIGRAVITY_MODEL_PROVIDER",
            "BASH_ENV", "ENV", "PYTHONPATH", "PYTHONHOME",
        }:
            env.pop(name)
    env["RELAY_AI_CHILD"] = "1"
    env["RZA_AI_CHILD"] = "1"
    return env


def read_config(path):
    if not path.is_file():
        return {}
    try:
        if path.suffix == ".toml":
            return tomllib.loads(path.read_text(encoding="utf-8-sig"))
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(value, dict):
            return value
    except (OSError, ValueError):
        pass
    raise WorkerError("Cannot validate provider configuration.")


def agy_account_settings(cwd, deny_paths=()):
    home = Path.home()
    files = [home / ".gemini" / "antigravity-cli" / "settings.json",
             home / ".gemini" / "settings.json", home / ".gemini" / "config" / "config.json"]
    files.extend(directory / name for directory in (cwd, *cwd.parents) for name in (
        ".gemini/settings.json", ".antigravity/settings.json", ".agents/settings.json",
        ".agy/settings.json", ".gemini/antigravity-cli/settings.json",
    ) if directory != home)
    settings = [read_config(path) for path in files]
    if any(item.get("modelProvider") or
           (isinstance(item.get("userSettings"), dict) and item["userSettings"].get("modelProvider"))
           for item in settings):
        raise WorkerError("Antigravity provider override requires manual review.")
    # Preserve explicitly denied tools when setting tighter invocation-only rules.
    denied = ["mcp(*)", "read_url(*)", "command(*)"]
    for path in (home / ".ssh", home / ".aws", home / ".azure", home / ".codex",
                 home / ".gemini", home / "chat-secrets", *deny_paths):
        denied.extend((f"read_file({path})", f"write_file({path})"))
    for base in (cwd, *cwd.parents):
        if base == home or base == Path(base.anchor):
            break
        for name in (".env", ".env.local", ".env.production", ".git", "credentials.json", "secrets.json",
                     "patient-data", "patient-records", "node_modules", ".venv"):
            path = base / name
            denied.extend((f"read_file({path})", f"write_file({path})"))
        if (base / ".git").exists():
            break
    for item in settings:
        flags = item.get("permissions", {})
        if isinstance(flags, dict) and isinstance(flags.get("deny"), list):
            denied.extend(rule for rule in flags["deny"] if isinstance(rule, str))
    return {"useG1Credits": False, "agentMode": "", "permissions": {"deny": sorted(set(denied))}}


def percent(value):
    return value if type(value) in (int, float) and 0 <= value <= 100 else None


def agy_quota(payload):
    answer = {}
    if payload.get("status") != "SUCCESS":
        return answer
    data = payload.get("command", {}).get("data", {})
    for group in data.get("groups", []):
        label = group.get("name", "").lower()
        key = "agy-claude" if "claude" in label else "agy-gemini" if "gemini" in label else None
        if key is None:
            continue
        answer[key] = {}
        for bucket in group.get("buckets", []):
            window = bucket.get("window")
            fraction = bucket.get("remaining_fraction")
            remaining = percent(round(fraction * 100, 8)) if type(fraction) in (int, float) else None
            if isinstance(window, str) and re.fullmatch(r"[\w-]{1,32}", window) and remaining is not None:
                answer[key][window] = {"remaining": remaining, "reset": bucket.get("reset_time"),
                                       "label": " ".join(str(bucket.get("name") or window).split())[:100]}
    return answer


def codex_quota(payload):
    limits = payload.get("rateLimitsByLimitId") or {}
    snapshot = limits.get("codex") or payload.get("rateLimits") or {}
    data = {}
    sources = [(None, snapshot)] + [(key, value) for key, value in limits.items()
                                    if key != "codex" and value != snapshot and
                                    isinstance(key, str) and re.fullmatch(r"[\w-]{1,64}", key)]
    for meter, source in sources:
        if not isinstance(source, dict):
            continue
        for name in ("primary", "secondary"):
            window = source.get(name) or {}
            minutes = window.get("windowDurationMins")
            used = percent(window.get("usedPercent"))
            if used is None or type(minutes) is not int or minutes <= 0:
                continue
            label = {300: "5h", 10080: "weekly"}.get(minutes, f"{minutes}m")
            key = f"{meter}:{label}" if meter else label
            data[key] = {"remaining": 100 - used, "reset": window.get("resetsAt"),
                         "label": f"{meter} · {label}" if meter else None}
    return {"codex": data}


def usage_error(value):
    message = str(value).lower()
    if re.search(r"\b429\b|rate.limit|too many requests", message):
        return "rate_limited"
    if "timeout" in message or "timed out" in message:
        return "timeout"
    if re.search(r"\b401\b|not authenticated|login|authentication", message):
        return "authentication"
    return "usage_unavailable"


def agy_models(output):
    models = []
    for line in output.splitlines():
        slug, tab, label = line.partition("\t")
        match = re.search(r"\((None|Low|Medium|High|XHigh|Max)\)$", label, re.I)
        if tab and TOKEN.fullmatch(slug) and match and (slug.startswith(("gemini-", "claude-"))):
            models.append(Model("agy", slug, match[1].lower()))
    return models


def codex_settings(cwd):
    home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    paths = [home / "config.toml", *(d / ".codex/config.toml" for d in (cwd, *cwd.parents))]
    servers = set()
    plugins = set()
    existing_profile = None
    for path in dict.fromkeys(paths):
        settings = read_config(path)
        if settings.get("hooks") or (path.parent / "hooks.json").exists():
            raise WorkerError("Codex hooks require manual review before unattended execution.")
        if settings.get("model_provider") not in (None, "openai") or settings.get("openai_base_url"):
            raise WorkerError("Codex provider override requires manual review.")
        servers.update(settings.get("mcp_servers", {}))
        plugins.update(settings.get("plugins", {}))
        configured_profile = settings.get("default_permissions")
        if configured_profile not in (None, ":read-only", ":workspace"):
            raise WorkerError("Custom Codex permissions require manual review before unattended execution.")
        if configured_profile == ":read-only":
            existing_profile = ":read-only"
        if settings.get("permissions") or settings.get("sandbox_workspace_write"):
            raise WorkerError("Custom Codex permissions require manual review before unattended execution.")
        if settings.get("sandbox_mode") == "read-only" and existing_profile is None:
            existing_profile = ":read-only"
    overrides = []
    for section, keys in (("mcp_servers", servers), ("plugins", plugins)):
        for key in sorted(keys):
            if not re.fullmatch(r"[a-zA-Z0-9_@-]+", key):
                raise WorkerError("Codex component name needs manual policy review.")
            overrides += ["-c", f"{section}.{key}.enabled=false"]
    return overrides, existing_profile


def codex_permissions(read_only, existing, deny_paths=(), *, full_access=False):
    base = ":read-only" if read_only or existing == ":read-only" else ":workspace"
    denied = PRIVATE_GLOBS if full_access and base == ":workspace" else PRIVATE_GLOBS + BUILD_GLOBS
    rules = ", ".join(f'{json.dumps(glob)} = "deny"' for glob in denied)
    home = Path.home()
    absolute = (home / ".ssh", home / ".aws", home / ".azure", home / ".codex/auth.json",
                home / ".gemini/oauth_creds.json", home / "chat-secrets", *deny_paths)
    global_rules = ", ".join(f'{json.dumps(path.as_posix())} = "deny"' for path in absolute)
    profile = ('{extends=' + json.dumps(base) + ', network={enabled=false}, '
               'filesystem={":workspace_roots"={' + rules + '}, ' + global_rules + '}}')
    return ["-c", 'default_permissions="relay-orchestrator"', "-c", "permissions.relay-orchestrator=" + profile]


class Clients:
    def __init__(self, paths, home):
        self.paths = paths
        self.home = home
        self.usage_errors = {}
        self.deny_paths = ()
        self.accounts = {}

    def path(self, provider):
        value = Path(self.paths[provider])
        if not value.is_absolute() or value.suffix.lower() != ".exe" or not value.is_file():
            raise WorkerError("Configured provider executable is unavailable.")
        return str(value)

    def command(self, provider, args, cwd, seconds=20):
        with OwnedProcess([self.path(provider), *args], cwd, safe_env()) as p:
            return p.collect(seconds, lambda: False)

    def discover_codex(self, usage):
        with OwnedProcess([self.path("codex"), "app-server", "--forced-login-method", "chatgpt"],
                          self.home, safe_env()) as p:
            deadline = time.monotonic() + 22
            counter = 0

            def call(method, params):
                nonlocal counter
                counter += 1
                p.send(json.dumps({"method": method, "id": counter, "params": params}))
                while (line := p.receive(deadline, lambda: False)) is not None:
                    reply = json.loads(line)
                    if reply.get("id") == counter:
                        if "error" in reply:
                            raise WorkerError(usage_error(reply["error"]))
                        return reply.get("result", {})
                raise WorkerError("Codex discovery closed early.")

            call("initialize", {"clientInfo": {"name": "relay-ai-studio", "version": "1.0"}})
            p.send('{"method":"initialized","params":{}}')
            account = codex_identity(call("account/read", {"refreshToken": False}))
            if account.get("type") != "chatgpt":
                raise WorkerError("Codex ChatGPT login unavailable.")
            self.accounts["codex"] = {"fingerprint": account_fingerprint(account, self.home),
                                      "observation": uuid.uuid4().hex}
            models = []
            cursor = None
            for _ in range(4):
                params = {"limit": 100, "includeHidden": False}
                if cursor:
                    params["cursor"] = cursor
                result = call("model/list", params)
                for item in result.get("data", []):
                    slug = item.get("model", "")
                    if not TOKEN.fullmatch(slug) or item.get("hidden"):
                        continue
                    for effort_item in item.get("supportedReasoningEfforts", []):
                        effort = effort_item.get("reasoningEffort")
                        if effort in EFFORTS:
                            models.append(Model("codex", slug, effort))
                cursor = result.get("nextCursor")
                if not cursor:
                    break
            quotas = {}
            if usage:
                try:
                    quotas = codex_quota(call("account/rateLimits/read", {}))
                except (WorkerError, OSError, ValueError, TypeError, AttributeError) as exc:
                    self.usage_errors["codex"] = usage_error(exc)
            return models, quotas

    def discover_agy(self, usage):
        agy_account_settings(self.home)
        code, _, _ = self.command("agy", ["--no-server", "login", "--status"], self.home)
        if code:
            raise WorkerError("Antigravity Google login unavailable.")
        # The installed status command has no documented structured account identity.
        self.accounts["agy"] = {"fingerprint": None, "observation": uuid.uuid4().hex}
        code, output, _ = self.command("agy", ["--no-server", "models"], self.home)
        if code:
            raise WorkerError("Antigravity model catalog unavailable.")
        quotas = {}
        if usage:
            try:
                code, output_usage, stderr = self.command("agy", ["--no-server", "usage", "--json"], self.home)
                if code:
                    self.usage_errors["agy"] = usage_error(stderr + " " + output_usage)
                else:
                    payload = json.loads(output_usage)
                    quotas = agy_quota(payload)
                    if not quotas:
                        self.usage_errors["agy"] = usage_error(payload.get("error"))
            except (ValueError, OSError, WorkerError) as exc:
                self.usage_errors["agy"] = usage_error(exc)
        return agy_models(output), quotas

    def worker(self, model, cwd, read_only, schema, prompt):
        if model.provider == "codex":
            overrides, existing = codex_settings(cwd)
            args = [self.path("codex"), "-c", 'forced_login_method="chatgpt"',
                    "-c", 'model_provider="openai"', "-c", 'service_tier="default"',
                    "-c", "notify=[]", *overrides, *codex_permissions(read_only, existing, self.deny_paths),
                    "exec", "--ephemeral", "--json", "--color", "never",
                    "--skip-git-repo-check", "--no-subagents", "--disable", "multi_agent_v2",
                    "--disable", "apps", "--disable", "hooks", "--no-read-memories",
                    "--web-search", "disabled",
                    "--model", model.slug, "--effort", model.effort, "--output-schema", str(schema), "-"]
            return args, prompt
        settings = json.dumps(agy_account_settings(cwd, self.deny_paths), separators=(",", ":"))
        self.check_agy_agents(cwd)
        args = [self.path("agy"), "--no-server", "--sandbox", "--disable-slash-commands",
                "--settings", settings, "--model", model.slug, "--effort", model.effort,
                "--agent", "relay-observer" if read_only else "relay-editor",
                "--input-format", "stream-json", "--output-format", "stream-json"]
        if read_only:
            args.extend(("--mode", "plan"))
        return args, json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=True)

    def codex_live(self, cwd, read_only, *, full_access=False):
        overrides, existing = codex_settings(cwd)
        return [self.path("codex"), "-c", 'model_provider="openai"', "-c", "notify=[]",
                "-c", 'web_search="disabled"', "-c", "agents.enabled=false", *overrides,
                *codex_permissions(read_only, existing, self.deny_paths, full_access=full_access),
                "app-server", "--forced-login-method", "chatgpt",
                "--disable", "multi_agent", "--disable", "multi_agent_v2",
                "--disable", "apps", "--disable", "hooks", "--stdio"]

    def agy_handoff(self, model, cwd, readonly):
        args, _ = self.worker(model, cwd, readonly, None, "")
        start = args.index("--input-format")
        del args[start:start + 4]
        return args

    def check_agy_agents(self, cwd):
        global_config = Path.home() / ".gemini/config"
        for name in ("relay-observer", "relay-editor"):
            own = self.home / f"{name}.md"
            deployed = global_config / "agents" / f"{name}.md"
            if not deployed.is_file() or own.read_bytes() != deployed.read_bytes():
                raise WorkerError("Antigravity worker agent missing or modified. Reinstall before running.")
            for directory in (cwd, *cwd.parents):
                agents = directory / ".agents/agents"
                if (agents / f"{name}.md").exists() or (agents / name).exists():
                    raise WorkerError("Project overrides the reserved Antigravity agent name.")
        if any((d / ".agents/agents.json").is_file() for d in (cwd, *cwd.parents)):
            raise WorkerError("Antigravity agent discovery manifest needs review for this project.")
        hooks = [global_config / "hooks.json", *(d / ".agents/hooks.json" for d in (cwd, *cwd.parents))]
        for hook in hooks:
            if set(read_config(hook)) - {"agent-capture"}:
                raise WorkerError("Antigravity hooks require manual review before unattended execution.")


# Ordered by expected cost and suitability, not a published price list.
ROUTES = [
    ["agy:gemini-4-hydrogen-low:low", "codex:gpt-6-luna:low", "agy:gemini-helium-low:low",
     "codex:gpt-6.2-sol:low"],
    ["agy:gemini-helium-medium:medium", "codex:gpt-6.2-sol:medium",
     "agy:gemini-4-carbon-medium:medium", "codex:gpt-6-sol:medium"],
    ["agy:gemini-4-carbon-medium:medium", "codex:gpt-6.2-sol:high",
     "agy:gemini-4-carbon-high:high", "agy:gemini-4-neon-medium:medium"],
    ["codex:gpt-6.3-astra:high", "agy:gemini-4-neon-high:high", "codex:gpt-6.2-astra:high",
     "agy:claude-opus-5-5-high:high"],
]


def route(models, tier, quotas, reserve, blocked, providers, overrides, preference=None, larger=False,
          reserve_eligible=False, groups=None, effort=None, family=None):
    if family:
        models = [model for model in models if f"{model.provider}:{model.family}" == family]
    if effort:
        models = [model for model in models if model.effort == effort]
    order = overrides or ROUTES[tier]
    key = lambda model: model.pin
    by_key = {key(model): model for model in models}
    ranked = [by_key[name] for name in order if name in by_key]
    if not overrides or family or effort:
        efforts = ({"low", "none"}, {"medium", "low"}, {"medium", "high"}, {"high"})[tier]
        ranked += sorted(
            (m for m in models if m not in ranked and (effort or family or m.effort in efforts) and
             (family or not m.slug.startswith(("gemini-pro-orchestrator", "claude-opus")))),
            key=lambda m: (
                m.effort not in efforts,
                any(f in m.slug for f in ("astra", "neon", "opus")) != (tier == 3),
                next((i for i, family in enumerate(("hydrogen", "luna", "helium", "sol", "carbon",
                                                     "terra", "sonnet", "astra", "neon"))
                      if family in m.slug), 99),
                EFFORT_ORDER.index(m.effort),
            ),
        )
    usable = []
    for model in ranked:
        if model.provider not in providers or model.group in blocked or key(model) in blocked:
            continue
        if groups and model.group not in groups:
            continue
        windows = quotas.get(model.group, {})
        week = windows.get("weekly", {}).get("remaining")
        short = windows.get("5h", {}).get("remaining")
        if week == 0 or short == 0 or (tier < 3 and not reserve_eligible and week is not None and week <= reserve):
            continue
        risk = (short is not None and short <= (20 if larger else 7), week is not None and week <= 23)
        usable.append((risk, preference is not None and model.provider != preference, len(usable), model))
    return min(usable)[-1] if usable else None
