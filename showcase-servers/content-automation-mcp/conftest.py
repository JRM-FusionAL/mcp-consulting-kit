"""Test path setup: mirror the image layout.

In the image, `common/` is copied to `showcase_servers/common/` and
`mcp_auth.py` only exists in the shared `common/` source, so append that
directory (append, not prepend, so the vendored security.py still wins).
"""

import sys
from pathlib import Path

_COMMON = Path(__file__).resolve().parents[1] / "common"
if str(_COMMON) not in sys.path:
    sys.path.append(str(_COMMON))
