"""Runtime build identity.

The production build overwrites this module in the isolated build workspace with
release-specific metadata. The checked-in values keep source launches useful
without coupling developer runs to a public deployment repository.
"""

from __future__ import annotations


DISPLAY_VERSION = "v4.5"
RELEASE_NUMBER = None
PUBLIC_BASE_REVISION = None
PUBLIC_BASE_COMMIT = "unknown"
SOURCE_COMMIT = "unknown"
SOURCE_WORKTREE_DIRTY = True
