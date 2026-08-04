import socket

# Save the original getaddrinfo
_original_getaddrinfo = socket.getaddrinfo

# Monkeypatch getaddrinfo to force IPv4 (AF_INET) in dual-stack networks (like campus firewalls)
# where IPv6 DNS is advertised but the gateway doesn't route IPv6 packets, causing 170-second hangs.
def _patched_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    if family == socket.AF_UNSPEC or family == 0:
        family = socket.AF_INET
    return _original_getaddrinfo(host, port, family, type, proto, flags)

socket.getaddrinfo = _patched_getaddrinfo

from app.database.base import Base
from app.database.models import (
    ChatMessage,
    ChatThread,
    DocumentChunk,
    EMBEDDING_DIMENSIONS,
    MessageCitation,
    MessageRole,
    SourceDocument,
    User,
)
from app.database.supabase import create_user_client, get_service_role_client

__all__ = [
    "Base",
    "ChatMessage",
    "ChatThread",
    "DocumentChunk",
    "EMBEDDING_DIMENSIONS",
    "MessageCitation",
    "MessageRole",
    "SourceDocument",
    "User",
    "create_user_client",
    "get_service_role_client",
]
