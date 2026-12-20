"""Per-request values that deep layers need without a request object (ADR-049)."""
from contextvars import ContextVar

# Client address of the HTTP request being served (security_policy.client_ip: trusted proxies only); None outside requests.
CLIENT_IP = ContextVar('studio_client_ip', default=None)
