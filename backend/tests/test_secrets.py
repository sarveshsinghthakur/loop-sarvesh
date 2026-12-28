"""Secret vault tests."""
from __future__ import annotations

from backend.core.secrets import SecretVault


def test_set_get_delete(vault):
    vault.set("test:key", "supersecret123")
    assert vault.get("test:key") == "supersecret123"
    assert vault.delete("test:key") is True
    assert vault.get("test:key") is None


def test_mask():
    assert SecretVault.mask("sk-1234567890abcdef") == "sk-1••••••••cdef"
    assert SecretVault.mask("short") == "•••••"
    assert SecretVault.mask("") == ""
    assert SecretVault.mask(None) == ""


def test_names(vault):
    vault.set("a", "123456")
    vault.set("b", "789012")
    names = vault.names()
    assert "a" in names
    assert "b" in names


def test_persistence_across_instances(settings, vault):
    vault.set("persist", "value123456")
    # new instance loads from disk
    v2 = SecretVault(settings)
    assert v2.get("persist") == "value123456"