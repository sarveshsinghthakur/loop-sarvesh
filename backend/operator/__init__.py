"""Advanced computer-operator services built on the existing LOOP runtime.

Everything here reuses the existing service container (agent engine, provider
manager, Playwright adapter, local computer runtime, workflows, approvals and
audit log). Nothing is simulated: a missing dependency or permission raises a
real error.
"""
