#!/usr/bin/env python3
"""CDK app entry. Deploy one environment at a time:

    cdk synth  -c env=staging
    cdk deploy -c env=prod -c deploy_app_runner=true -c image_tag=<sha>

`env` is required and must be dev|staging|prod — there is no default, so a
deploy can never land in the wrong environment by omission.
"""

import aws_cdk as cdk

from twashta_infra.stack import TwashtaStack
from twashta.environ import ENVS

app = cdk.App()
env_name = app.node.try_get_context("env")
if env_name not in ENVS:
    raise SystemExit(f"pass -c env=<{'|'.join(ENVS)}> (got {env_name!r})")

TwashtaStack(
    app, env_name,
    env=cdk.Environment(
        account=app.node.try_get_context("account"),  # CI supplies via OIDC
        region=app.node.try_get_context("region") or "us-east-1",
    ),
)
app.synth()
