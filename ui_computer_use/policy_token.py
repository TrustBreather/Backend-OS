import time
import uuid
import hashlib
from typing import Dict, Optional

class PolicyTokenManager:
    """
    Manages confirmation tokens for high-risk UI actions.
    Tokens expire after a set duration and can only be used once.
    """
    def __init__(self, expiration_seconds: int = 300):
        self.expiration_seconds = expiration_seconds
        # Mapping token -> (action_hash, expires_at)
        self._tokens: Dict[str, dict] = {}

    def generate_token(self, snapshot_id: str, ref_id: str, action: str) -> str:
        """Generates a confirmation token for a specific action on an element."""
        action_hash = self._compute_hash(snapshot_id, ref_id, action)
        token = f"confirm_{uuid.uuid4().hex}"
        
        self._tokens[token] = {
            "action_hash": action_hash,
            "expires_at": time.time() + self.expiration_seconds
        }
        return token

    def validate_and_consume(self, token: str, snapshot_id: str, ref_id: str, action: str) -> bool:
        """Validates the token for the action and consumes it if valid."""
        if not token or token not in self._tokens:
            return False
            
        record = self._tokens[token]
        if time.time() > record["expires_at"]:
            del self._tokens[token]
            return False
            
        expected_hash = self._compute_hash(snapshot_id, ref_id, action)
        if record["action_hash"] != expected_hash:
            return False
            
        # Consume token
        del self._tokens[token]
        return True

    def _compute_hash(self, snapshot_id: str, ref_id: str, action: str) -> str:
        raw = f"{snapshot_id}:{ref_id}:{action}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

POLICY_TOKENS = PolicyTokenManager()
