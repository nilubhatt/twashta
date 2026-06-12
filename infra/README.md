# Twashta infrastructure (AWS CDK, Python)

One CDK stack, parameterized by environment, deployed into a **single AWS
account** with `twashta-{env}-*` resource names (dev / staging / prod).

```
infra/
  app.py            # CDK app entry — one TwashtaStack per env from -c env=…
  twashta_infra/
    stack.py        # the stack: DynamoDB, ECR, Secrets, IAM, (App Runner)
  cdk.json          # CDK config
  requirements.txt  # CDK deps (kept out of the runtime package)
```

## What it provisions

| Resource | Name | Notes |
|---|---|---|
| 7 DynamoDB tables | `twashta-{env}-{facts,actions,action-sources,conflicts,events,sync,attention}` | GSIs + TTL mirror `twashta.dynamo.table_specs()` exactly (see drift test) |
| ECR repository | `twashta-{env}-mcp` | holds the MCP server image (Phase 4) |
| Secrets Manager | `twashta-{env}/{pinecone,voyage,anthropic,drive-sa,mcp-token}` | empty placeholders; values set out of band |
| App Runner service | `twashta-{env}-mcp` | **gated** behind `-c deploy_app_runner=true` — the MCP server is Phase 4; until its image exists the service is not synthesized |
| IAM role (App Runner) | least-privilege: RW on the 7 tables only, Secrets read, CloudWatch write | matches design §14 |

## Table ownership

CDK is the **source of truth for staging/prod** tables. `kb init`
(`ensure_tables`) creates the *same* schema and stays the local-dev / dev
convenience — it is idempotent and safe to run against a CDK-created table.
`tests/test_infra_parity.py` asserts the CDK table definitions and
`table_specs()` cannot drift.

## Deploy

```bash
cd infra && pip install -r requirements.txt
cdk synth  -c env=staging
cdk deploy -c env=staging          # CI does this via OIDC on push to main
cdk deploy -c env=prod -c deploy_app_runner=true   # tag release + manual approval
```

CI/CD lives in `.github/workflows/` (`ci.yml`, `deploy.yml`). Deploys assume an
OIDC role per the `deploy.yml` comments — no long-lived keys.
