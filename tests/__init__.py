import os

# The suite can run inside a session of the autopilot: its mark would make the
# commands under test refuse. The tests of the mark set it themselves.
os.environ.pop("ITM_AUTOPILOT_SESSION", None)
