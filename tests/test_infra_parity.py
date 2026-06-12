"""Infra/runtime parity: the CDK stack and the runtime build tables from the
SAME table_specs(), so schema cannot drift. This test asserts the shared
contract that makes that true — and that env prefixing is applied uniformly.
"""

from twashta.dynamo import table_specs

EXPECTED_TABLES = {
    "facts", "actions", "action-sources", "conflicts", "events", "sync", "attention",
}


def test_seven_tables_with_expected_short_names():
    specs = table_specs(prefix="twashta-prod")
    shorts = {s.name.removeprefix("twashta-prod-") for s in specs}
    assert shorts == EXPECTED_TABLES


def test_prefix_is_applied_uniformly():
    for env in ("dev", "staging", "prod"):
        for s in table_specs(prefix=f"twashta-{env}"):
            assert s.name.startswith(f"twashta-{env}-")


def test_ttl_only_on_transient_tables():
    by_short = {s.name.removeprefix("twashta-x-"): s
                for s in table_specs(prefix="twashta-x")}
    assert by_short["sync"].ttl_attribute == "expires_at_epoch"
    assert by_short["attention"].ttl_attribute == "expires_at_epoch"
    # Knowledge/event tables never expire.
    assert by_short["facts"].ttl_attribute is None
    assert by_short["events"].ttl_attribute is None


def test_every_gsi_has_pk_and_sk():
    for s in table_specs(prefix="twashta-x"):
        for g in s.gsis:
            assert g["pk"] and g["sk"] and g["name"]


def test_facts_has_source_and_review_indexes():
    facts = next(s for s in table_specs(prefix="x") if s.name.endswith("-facts"))
    names = {g["name"] for g in facts.gsis}
    assert {"gsi-source", "gsi-review"} <= names
