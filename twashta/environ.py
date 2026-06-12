"""Environment model — dev / staging / prod isolation in one AWS account.

Every cloud resource is namespaced `twashta-{env}-*` so the three environments
share an account without colliding. `TWASHTA_ENV` is the single switch; all
resource names derive from it, so nothing is isolated by accident or by hand.

The structure keeps a later split to per-account isolation mechanical: the
derivation is centralized here, and the CDK stack (infra/) takes the same env
as a parameter — point a deploy at a different account and the names are
already env-scoped.
"""

from __future__ import annotations

import os

ENVS = ("dev", "staging", "prod")
DEFAULT_ENV = "dev"


class EnvError(Exception):
    pass


def current_env() -> str:
    env = os.environ.get("TWASHTA_ENV", DEFAULT_ENV).strip().lower()
    if env not in ENVS:
        raise EnvError(f"TWASHTA_ENV={env!r} invalid — must be one of {ENVS}")
    return env


def resource_prefix(env: str | None = None) -> str:
    """The base every resource name builds on: twashta-dev / -staging / -prod."""
    return f"twashta-{env or current_env()}"


def dynamo_prefix(env: str | None = None) -> str:
    # An explicit DYNAMO_TABLE_PREFIX always wins — tests pin it to an isolated
    # value (twtest), and it's the seam for ad-hoc throwaway stacks.
    override = os.environ.get("DYNAMO_TABLE_PREFIX")
    return override if override else resource_prefix(env)


def pinecone_index(env: str | None = None) -> str:
    override = os.environ.get("PINECONE_INDEX_NAME")
    return override if override else resource_prefix(env)


def ecr_repo(env: str | None = None) -> str:
    return f"{resource_prefix(env)}-mcp"


def app_runner_service(env: str | None = None) -> str:
    return f"{resource_prefix(env)}-mcp"


def secret_name(key: str, env: str | None = None) -> str:
    """Secrets Manager id, e.g. twashta-prod/pinecone-api-key."""
    return f"{resource_prefix(env)}/{key}"
