import pytest

from hubwatch.lock import AlreadyRunning, SingleInstanceLock, is_locked


def test_lock_is_exclusive(tmp_path):
    path = tmp_path / "hubwatch.lock"
    first = SingleInstanceLock(path)
    first.acquire()
    assert first.held and is_locked(path)
    with pytest.raises(AlreadyRunning):
        SingleInstanceLock(path).acquire()
    first.release()
    assert not first.held and not is_locked(path)
    with SingleInstanceLock(path) as again:
        assert again.held
    assert not is_locked(path)


def test_missing_lock_file_means_not_running(tmp_path):
    assert is_locked(tmp_path / "nope.lock") is False


def test_release_twice_is_harmless(tmp_path):
    lock = SingleInstanceLock(tmp_path / "x.lock")
    lock.acquire()
    lock.acquire()  # idempotent
    lock.release()
    lock.release()
