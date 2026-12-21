"""Central authorization for authenticated v1 API operations.

Non-request callers bind a fresh session with bind_authorizer() before using the
authorized repositories. Workers use their ordinary authenticated API identity.
"""
