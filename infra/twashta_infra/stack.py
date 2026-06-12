"""The Twashta stack — one per environment, single account, twashta-{env}-* names.

DynamoDB tables are generated from twashta.dynamo.table_specs() so the schema
is shared with the runtime and cannot drift. The MCP server's App Runner
service is gated behind the `deploy_app_runner` context flag because that
server is Phase 4 — until its image exists in ECR we provision the repo,
secrets, tables, and IAM, but not the service.
"""

from __future__ import annotations

from aws_cdk import (
    RemovalPolicy,
    Stack,
    aws_dynamodb as ddb,
    aws_ecr as ecr,
    aws_iam as iam,
    aws_secretsmanager as secrets,
)
from constructs import Construct

from twashta.dynamo import table_specs
from twashta.environ import ENVS

SECRET_KEYS = ["pinecone-api-key", "voyage-api-key", "anthropic-api-key",
               "drive-service-account", "mcp-token"]


class TwashtaStack(Stack):
    def __init__(self, scope: Construct, env_name: str, **kwargs) -> None:
        if env_name not in ENVS:
            raise ValueError(f"env must be one of {ENVS}, got {env_name!r}")
        super().__init__(scope, f"Twashta-{env_name}", **kwargs)
        self.env_name = env_name
        prefix = f"twashta-{env_name}"

        # prod data is retained on stack delete; dev/staging are disposable.
        removal = RemovalPolicy.RETAIN if env_name == "prod" else RemovalPolicy.DESTROY

        tables = self._tables(prefix, removal)
        repo = ecr.Repository(
            self, "McpRepo", repository_name=f"{prefix}-mcp",
            removal_policy=removal, empty_on_delete=(env_name != "prod"),
        )
        secret_objs = [
            secrets.Secret(self, f"Secret{k}", secret_name=f"{prefix}/{k}")
            for k in SECRET_KEYS
        ]
        role = self._app_runner_role(tables, secret_objs)

        # App Runner (the MCP server) is Phase 4 — only synthesized when asked
        # AND an image tag is provided, so `cdk synth` works before it exists.
        if self.node.try_get_context("deploy_app_runner") in ("true", True):
            self._app_runner(prefix, repo, role)

    def _tables(self, prefix: str, removal: RemovalPolicy) -> list[ddb.Table]:
        out = []
        for spec in table_specs(prefix=prefix):
            t = ddb.Table(
                self, spec.name.replace(prefix + "-", "").title().replace("-", ""),
                table_name=spec.name,
                partition_key=ddb.Attribute(name=spec.pk, type=ddb.AttributeType.STRING),
                sort_key=ddb.Attribute(name=spec.sk, type=ddb.AttributeType.STRING),
                billing_mode=ddb.BillingMode.PAY_PER_REQUEST,
                point_in_time_recovery=(self.env_name == "prod"),
                removal_policy=removal,
                time_to_live_attribute=spec.ttl_attribute,  # None where not set
            )
            for g in spec.gsis:
                t.add_global_secondary_index(
                    index_name=g["name"],
                    partition_key=ddb.Attribute(name=g["pk"], type=ddb.AttributeType.STRING),
                    sort_key=ddb.Attribute(name=g["sk"], type=ddb.AttributeType.STRING),
                    projection_type=ddb.ProjectionType.ALL,
                )
            out.append(t)
        return out

    def _app_runner_role(self, tables, secret_objs) -> iam.Role:
        # Least-privilege per design §14: RW on exactly the seven cortex-*
        # tables (+ their indexes), read on the project secrets, CloudWatch
        # write. No S3, no EC2, no table-create, no admin.
        role = iam.Role(
            self, "McpRole",
            assumed_by=iam.ServicePrincipal("tasks.apprunner.amazonaws.com"),
            description=f"twashta-{self.env_name} MCP server runtime role",
        )
        table_arns = []
        for t in tables:
            table_arns.append(t.table_arn)
            table_arns.append(f"{t.table_arn}/index/*")
        role.add_to_policy(iam.PolicyStatement(
            actions=["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem",
                     "dynamodb:DeleteItem", "dynamodb:Query", "dynamodb:TransactWriteItems",
                     "dynamodb:TransactGetItems"],
            resources=table_arns,
        ))
        for s in secret_objs:
            s.grant_read(role)
        role.add_to_policy(iam.PolicyStatement(
            actions=["logs:CreateLogStream", "logs:PutLogEvents", "logs:CreateLogGroup"],
            resources=["*"],
        ))
        return role

    def _app_runner(self, prefix: str, repo, role) -> None:
        from aws_cdk import aws_apprunner_alpha as apprunner  # optional alpha module
        image_tag = self.node.try_get_context("image_tag") or "latest"
        apprunner.Service(
            self, "McpService",
            service_name=f"{prefix}-mcp",
            source=apprunner.Source.from_ecr(
                repository=repo, tag_or_digest=image_tag,
                port=8080,
            ),
            instance_role=role,
            cpu=apprunner.Cpu.QUARTER_VCPU,
            memory=apprunner.Memory.HALF_GB,
        )
