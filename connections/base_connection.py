"""
Base Connection - Abstract base class for device connections
"""
from abc import ABC, abstractmethod
from typing import Dict, Any, Optional

class BaseConnection(ABC):
    """Base class for device connections"""
    
    def __init__(self, device_id: str, config: Dict[str, Any]):
        self.device_id = device_id
        self.config = config
        self.connected = False
    
    @abstractmethod
    def connect(self) -> bool:
        """Connect to device"""
        pass
    
    @abstractmethod
    def disconnect(self):
        """Disconnect from device"""
        pass
    
    @abstractmethod
    def send_command(self, command: str, parameters: Dict[str, Any] = None) -> Dict[str, Any]:
        """Send command to device"""
        pass
    
    @abstractmethod
    def read_data(self, size: int = 1024) -> bytes:
        """Read data from device"""
        pass
    
    @abstractmethod
    def write_data(self, data: bytes) -> int:
        """Write data to device"""
        pass

