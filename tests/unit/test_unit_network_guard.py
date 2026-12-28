import socket

import pytest


def test_unit_network_fails_before_connecting():
    with pytest.raises(pytest.fail.Exception, match="Unit test attempted network access"):
        socket.create_connection(("localhost", 11434))


def test_unit_network_failure_cannot_be_swallowed_by_application_fallback():
    with pytest.raises(pytest.fail.Exception, match="Unit test attempted network access"):
        try:
            socket.getaddrinfo("example.invalid", 443)
        except Exception:
            pass
