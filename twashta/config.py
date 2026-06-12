"""Workspace configuration.

twashta.yaml is the single authoritative project registry (private, gitignored,
Drive-synced). ~/.twashta/state.json holds only per-machine state: the active
project pointer and a disposable folder-ID cache. .env holds secrets.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

STATE_DIR = Path(os.environ.get("TWASHTA_STATE_DIR", "~/.twashta")).expanduser()
STATE_FILE = STATE_DIR / "state.json"


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Project:
    name: str
    display: str
    parent: str | None
    client: bool
    drive_folder_id: str


@dataclass
class Config:
    workspace: str
    workspace_description: str
    projects: dict[str, Project]
    kb_root_folder_id: str
    graphify_enabled: str
    sync: dict[str, Any]
    context_budgets: dict[str, int]
    priority_weights: dict[str, float]
    followup_templates: dict[str, str]
    env: dict[str, str] = field(default_factory=dict)

    @property
    def default_project(self) -> str:
        roots = [p.name for p in self.projects.values() if p.parent is None]
        if not roots:
            raise ConfigError("twashta.yaml defines no root project")
        return roots[0]

    def project(self, name: str) -> Project:
        try:
            return self.projects[name]
        except KeyError:
            raise ConfigError(
                f"unknown project {name!r} — defined projects: {sorted(self.projects)}"
            ) from None

    def parent_chain(self, name: str) -> list[str]:
        """The project plus its ancestors, nearest first. One-way inheritance:
        a sub-project reads its parents; parents never read children."""
        chain, cur = [], name
        while cur is not None:
            if cur in chain:
                raise ConfigError(f"project parent cycle at {cur!r}")
            chain.append(cur)
            cur = self.project(cur).parent
        return chain

    def budget(self, surface: str) -> int:
        return self.context_budgets.get(surface, self.context_budgets.get("default", 60000))

    def provider(self, mode: str) -> str:
        """mode: interactive | batch | scheduled (the presence-based rule)."""
        key = f"LLM_PROVIDER_{mode.upper()}"
        default = "anthropic_api" if mode == "scheduled" else "claude_cli"
        return self.env.get(key, os.environ.get(key, default))


def _find_yaml(explicit: str | None) -> Path:
    if explicit:
        p = Path(explicit).expanduser()
        if not p.exists():
            raise ConfigError(f"config file not found: {p}")
        return p
    for candidate in (Path.cwd() / "twashta.yaml", STATE_DIR / "twashta.yaml"):
        if candidate.exists():
            return candidate
    raise ConfigError(
        "twashta.yaml not found — copy twashta.example.yaml to twashta.yaml "
        "(cwd or ~/.twashta/) and fill in your workspace"
    )


def load(path: str | None = None) -> Config:
    load_dotenv()  # .env in cwd, if present
    raw = yaml.safe_load(_find_yaml(path).read_text())

    projects: dict[str, Project] = {}
    for entry in raw.get("projects", []):
        p = Project(
            name=entry["name"],
            display=entry.get("display", entry["name"]),
            parent=entry.get("parent"),
            client=bool(entry.get("client", False)),
            drive_folder_id=str(entry.get("drive_folder_id", "")),
        )
        if p.name in projects:
            raise ConfigError(f"duplicate project name {p.name!r}")
        projects[p.name] = p
    for p in projects.values():
        if p.parent is not None and p.parent not in projects:
            raise ConfigError(f"project {p.name!r} references unknown parent {p.parent!r}")

    cfg = Config(
        workspace=raw.get("workspace", "twashta"),
        workspace_description=str(raw.get("workspace_description", "")).strip(),
        projects=projects,
        kb_root_folder_id=str(raw.get("kb_store", {}).get("drive_root_folder_id", "")),
        graphify_enabled=str(raw.get("graphify", {}).get("enabled", "auto")),
        sync=raw.get("sync", {}),
        context_budgets={k: int(v) for k, v in raw.get("context_budgets", {}).items()},
        priority_weights={k: float(v) for k, v in raw.get("priority_weights", {}).items()},
        followup_templates=raw.get("followup_templates", {}),
        env={k: v for k, v in os.environ.items() if k.startswith(("LLM_", "TWASHTA_"))},
    )
    # validate parent chains terminate
    for name in projects:
        cfg.parent_chain(name)
    return cfg


def _read_state() -> dict[str, Any]:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {}


def _write_state(state: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True))


def active_project(cfg: Config) -> str:
    """Per-machine active project pointer; resets harmlessly if state is lost."""
    name = _read_state().get("active_project")
    if name and name in cfg.projects:
        return name
    return cfg.default_project


def set_active_project(cfg: Config, name: str) -> None:
    cfg.project(name)  # validate
    state = _read_state()
    state["active_project"] = name
    _write_state(state)
