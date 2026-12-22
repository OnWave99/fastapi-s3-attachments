import pytest


@pytest.fixture(scope="session")
def db() -> None:
    """The processing tests are pure. This fixture replaces the database fixture
    of tests/conftest.py, so that these tests run with no database."""
