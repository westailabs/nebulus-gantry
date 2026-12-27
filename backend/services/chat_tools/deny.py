"""Hard deny list for chat tools. Unknown names are denied separately."""

# Exact names and prefixes that chat must never execute, even if an admin
# or persona allowlist includes them.
HARD_DENY_NAMES: frozenset[str] = frozenset(
    {
        "shell",
        "run_shell",
        "bash",
        "sh",
        "zsh",
        "exec",
        "execute",
        "system",
        "popen",
        "subprocess",
        "docker",
        "docker_exec",
        "docker_run",
        "docker_socket",
        "ltm_write",
        "memory_write",
        "embed",
        "embed_message",
        "graph_write",
        "write_memory",
        "query_cypher",
        "cypher",
        "raw_cypher",
        "run_cypher",
    }
)

HARD_DENY_PREFIXES: tuple[str, ...] = (
    "shell",
    "docker",
    "ltm_write",
    "query_cypher",
    "raw_cypher",
)


def is_hard_denied(name: str) -> bool:
    """Return True when ``name`` is on the chat hard deny list."""
    if not isinstance(name, str) or not name.strip():
        return True
    lowered = name.strip().lower()
    if lowered in HARD_DENY_NAMES:
        return True
    return any(lowered == prefix or lowered.startswith(prefix + "_")
               for prefix in HARD_DENY_PREFIXES)
