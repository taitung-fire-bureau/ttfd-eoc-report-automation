"""Unit tests must mock network transports, including local model servers."""
import socket

import pytest


@pytest.fixture(autouse=True)
def forbid_unit_network(monkeypatch):
    def blocked(*args, **kwargs):
        # pytest.fail is not an Exception: application fallback/retry handlers
        # must not swallow the failure and silently turn a live call into a pass.
        pytest.fail("Unit test attempted network access; mock the transport or LLM call.",
                    pytrace=False)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
