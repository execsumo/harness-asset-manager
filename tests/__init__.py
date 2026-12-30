# Test package marker for unittest discovery.

import os

# T3 Code sets this in every shell it spawns; it would outrank a test's temporary HOME
# and point the suite at the real T3 config.
os.environ.pop("T3CODE_HOME", None)
