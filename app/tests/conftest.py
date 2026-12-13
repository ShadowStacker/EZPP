import pytest

from ezpp.device.simulator import SimTransport


@pytest.fixture(autouse=True)
def fresh_simulated_eeprom():
    """The simulated EEPROM outlives a connection (like the real one); start
    every test without a saved calibration."""
    SimTransport.eeprom.clear()
    yield
    SimTransport.eeprom.clear()
