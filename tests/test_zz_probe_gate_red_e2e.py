"""A red e2e on purpose: the pull request that carries it proves `gate` stops the merge. Never merged."""
import pytest

pytestmark = pytest.mark.e2e


def test_the_probe_is_red():
    assert False, "red on purpose"
