"""Build-injected trust material for signed public release manifests.

The source checkout intentionally carries no release public key.  A production
build must replace this module inside its isolated workspace through
``build_armored.py --proof-public-key``.  Private signing material is never
read from or written to this module.
"""

PROOF_PUBLIC_KEYS: tuple[str, ...] = ()
REQUIRE_PROOF = False
