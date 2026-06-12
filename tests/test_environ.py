import pytest

from twashta import environ


def test_default_env_is_dev(monkeypatch):
    monkeypatch.delenv("TWASHTA_ENV", raising=False)
    assert environ.current_env() == "dev"


def test_env_drives_all_resource_names(monkeypatch):
    monkeypatch.delenv("DYNAMO_TABLE_PREFIX", raising=False)
    monkeypatch.delenv("PINECONE_INDEX_NAME", raising=False)
    for env in ("dev", "staging", "prod"):
        monkeypatch.setenv("TWASHTA_ENV", env)
        assert environ.resource_prefix() == f"twashta-{env}"
        assert environ.dynamo_prefix() == f"twashta-{env}"
        assert environ.pinecone_index() == f"twashta-{env}"
        assert environ.ecr_repo() == f"twashta-{env}-mcp"
        assert environ.secret_name("pinecone-api-key") == f"twashta-{env}/pinecone-api-key"


def test_invalid_env_rejected(monkeypatch):
    monkeypatch.setenv("TWASHTA_ENV", "production")  # not in the allow-list
    with pytest.raises(environ.EnvError):
        environ.current_env()


def test_explicit_overrides_win(monkeypatch):
    monkeypatch.setenv("TWASHTA_ENV", "prod")
    monkeypatch.setenv("DYNAMO_TABLE_PREFIX", "twtest")
    monkeypatch.setenv("PINECONE_INDEX_NAME", "throwaway")
    # Overrides exist so tests/throwaway stacks don't touch prod resources.
    assert environ.dynamo_prefix() == "twtest"
    assert environ.pinecone_index() == "throwaway"
    # ...but unparameterized names still follow env.
    assert environ.resource_prefix() == "twashta-prod"


def test_dynamo_prefix_isolation_protects_real_envs(monkeypatch):
    # The dynamo test suite pins DYNAMO_TABLE_PREFIX=twtest precisely so it can
    # never create twashta-prod-* tables by accident.
    monkeypatch.setenv("TWASHTA_ENV", "prod")
    monkeypatch.setenv("DYNAMO_TABLE_PREFIX", "twtest")
    assert environ.dynamo_prefix() == "twtest"
