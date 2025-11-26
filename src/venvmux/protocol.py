from __future__ import annotations

# Central protocol version for pool <-> worker messages.
# Increment when making protocol changes that affect compatibility.
PROTOCOL_VERSION: int = 1

# Reserved manifest key used when workers spill large results to a temp file.
# The pool recognizes this key and will fetch and return the actual result.
RESULT_FILE_KEY: str = "__venvmux_result_file__"
