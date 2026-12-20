"""Guardrails for the generic ``use_aws`` boto3 proxy.

The tool runs with the shared runtime role, so it must not be a general AWS
client. Only read-only operations on non-sensitive services are allowed; the
web tier additionally restricts the tool to admins.
"""

from __future__ import annotations

# Services that expose credentials, identity, keys or the control plane.
DENIED_SERVICES = frozenset(
    {
        "secretsmanager",
        "iam",
        "sts",
        "kms",
        "ssm",
        "organizations",
        "sso",
        "sso-admin",
        "identitystore",
        "bedrock-agentcore-control",
        "bedrock-agentcore",
        "cognito-idp",
        "cognito-identity",
        "acm-pca",
    }
)

# Read-only operation name prefixes / exact names (boto3 snake_case).
_READ_PREFIXES = ("get_", "list_", "describe_", "batch_get_", "lookup_", "search_")
_READ_EXACT = frozenset({"query", "scan", "filter_log_events", "head_object", "head_bucket"})

# Reads that return secret material even on an otherwise allowed service.
_DENIED_OPERATIONS = frozenset(
    {
        "get_secret_value",
        "get_parameter",
        "get_parameters",
        "get_parameters_by_path",
        "get_session_token",
        "get_federation_token",
        "get_credentials_for_identity",
        "get_authorization_token",
        "get_login_password",
    }
)


def check_use_aws(service_name: str, operation_name: str) -> str | None:
    """Return a refusal message, or None when the call is allowed."""
    service = (service_name or "").strip().lower()
    operation = (operation_name or "").strip().lower()
    if service in DENIED_SERVICES:
        return f"Service '{service_name}' is not permitted through use_aws."
    if operation in _DENIED_OPERATIONS:
        return f"Operation '{operation_name}' is not permitted through use_aws."
    if operation in _READ_EXACT or operation.startswith(_READ_PREFIXES):
        return None
    return (
        f"Operation '{operation_name}' is not permitted: use_aws is read-only "
        "(get_/list_/describe_/batch_get_/lookup_/search_)."
    )
