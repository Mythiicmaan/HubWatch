import psutil
import pytest

from hubwatch import ports


def test_lowest_port_when_nothing_is_used(fake_listeners):
    assert ports.next_free_port(registered=set()) == 8700


def test_skips_registered_listening_and_reserved(fake_listeners):
    fake_listeners(8701, 8800, established=(8703,))
    # 8700 registered, 8701 listening, 8702 reserved; 8703 only has an ESTABLISHED socket.
    assert ports.next_free_port(registered={8700}, reserved={8702}) == 8703


def test_returns_none_when_range_is_full(fake_listeners):
    fake_listeners(*range(8700, 8800))
    assert ports.next_free_port(registered=set()) is None


def test_listening_ports_ignore_pid_and_non_listen(fake_listeners):
    fake_listeners(8700, established=(8701,))
    assert ports.listening_ports() == {8700}


@pytest.mark.parametrize("exc", [psutil.AccessDenied(), OSError("nope")])
def test_falls_back_to_connect_probe_when_psutil_fails(monkeypatch, exc):
    def raise_exc(kind="inet"):
        raise exc

    monkeypatch.setattr(psutil, "net_connections", raise_exc)
    probed = []

    class FakeSock:
        def close(self):
            pass

    def fake_connect(host, port, timeout):
        probed.append((host, port))
        if port == 8700:
            return FakeSock()
        raise ConnectionRefusedError

    monkeypatch.setattr(ports, "_connect", fake_connect)
    assert ports.listening_ports() is None
    assert ports.next_free_port(registered=set()) == 8701
    assert probed == [("127.0.0.1", 8700), ("127.0.0.1", 8701)]
