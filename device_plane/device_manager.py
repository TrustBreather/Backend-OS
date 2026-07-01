"""
Device Manager - Core device management system
"""
import os
import sys
import json
import pathlib
import logging
from typing import Dict, List, Optional, Any, Literal
from pydantic import BaseModel, Field
from datetime import datetime

logger = logging.getLogger(__name__)

class DeviceInfo(BaseModel):
    """Device information (internal model - maps to API device_class/transport)"""
    device_id: str
    device_type: Literal["phone", "printer", "tv", "vehicle", "chip", "host", "other"]  # Maps to device_class
    connection_type: Literal["usb", "bluetooth", "serial", "network", "adb", "local"]  # Maps to transport
    name: str
    manufacturer: Optional[str] = None
    model: Optional[str] = None
    serial: Optional[str] = None
    capabilities: List[str] = Field(default_factory=list)  # List of verb IDs
    status: Literal["connected", "disconnected", "error"] = "disconnected"
    metadata: Dict[str, Any] = Field(default_factory=dict)
    connector_manifest: Optional[str] = None  # Connector manifest ID
    
    def to_api_format(self) -> Dict[str, Any]:
        """Convert to API format (device_class/transport)"""
        device_class_map = {
            "phone": "phone",
            "printer": "printer",
            "tv": "tv",
            "vehicle": "automotive",
            "chip": "chip",  # Keep chip as chip (not mcu) for better clarity
            "host": "host",
            "other": "generic"
        }
        transport_map = {
            "usb": "usb",
            "bluetooth": "bluetooth",
            "serial": "serial",
            "network": "network",
            "adb": "adb",
            "local": "local"
        }
        return {
            "device_id": self.device_id,
            "device_class": device_class_map.get(self.device_type, "generic"),
            "transport": transport_map.get(self.connection_type, "unknown"),
            "state": "online" if self.status == "connected" else "offline",
            "display_name": self.name,
            "identity": {
                "vendor": self.manufacturer,
                "product": self.model,
                "serial": self.serial
            },
            "connector": {
                "id": self.connector_manifest or "unknown",
                "version": "1.0.0"
            },
            "tags": []
        }

class DeviceManager:
    """Manage devices and connections"""
    
    # Shared device type mapping
    DEVICE_TYPE_MAP = {
        "generic": "other",
        "host": "host",  # Map host to host (not other)
        "phone": "phone",
        "printer": "printer",
        "tv": "tv",
        "vehicle": "vehicle",
        "automotive": "vehicle",
        "chip": "chip",
        "mcu": "chip",
        "microcontroller": "chip",  # ESP32, Arduino, etc.
        "other": "other",
        # Additional mappings for connector-specific types
        "adb": "other",
        "ble": "other",
        "bluetooth": "other",
        "storage": "other",
        "usb": "other",
        "serial": "other"
    }
    
    # Shared connection type mapping
    CONNECTION_TYPE_MAP = {
        "unknown": "network",  # Default unknown to network
        "usb": "usb",
        "bluetooth": "bluetooth",
        "serial": "serial",
        "network": "network",
        "adb": "adb",
        "local": "local"  # Add local connection type
    }
    
    @classmethod
    def map_device_class_to_type(cls, device_class: str) -> str:
        """Map device_class from manifest to valid device_type"""
        return cls.DEVICE_TYPE_MAP.get(device_class, "other")
    
    @classmethod
    def map_transport_to_connection_type(cls, transport: str) -> str:
        """Map transport from manifest to valid connection_type"""
        return cls.CONNECTION_TYPE_MAP.get(transport, "network")
    
    def __init__(self):
        self.devices: Dict[str, DeviceInfo] = {}
        self.connections: Dict[str, Any] = {}  # device_id -> connection object
        # Determine connectors root directory for path validation
        from utils.path_utils import get_connectors_root
        self.connectors_root = get_connectors_root()
        self._load_connector_manifests()
    
    def _validate_discovery_entrypoint_path(self, entrypoint: str, manifest_id: str) -> Optional[pathlib.Path]:
        """
        Validate and resolve connector discovery entrypoint path.
        
        Security: Enforces path must be within connectors_root directory.
        Rejects path traversal (..), absolute paths outside connectors_root,
        and symlinks.
        
        Args:
            entrypoint: Entrypoint path from manifest (relative or absolute)
            manifest_id: Connector manifest ID for logging
            
        Returns:
            Resolved pathlib.Path if valid, None if invalid
            
        Note:
            Returns None instead of raising exception to allow fail-gracefully
            (discovery is non-critical). Logs warnings for security issues.
        """
        from utils.path_utils import validate_connector_path
        return validate_connector_path(
            entrypoint=entrypoint,
            connectors_root=self.connectors_root,
            manifest_id=manifest_id,
            fail_gracefully=True  # Discovery is non-critical
        )
    
    def _load_connector_manifests(self):
        """Load connector manifests to discover capabilities"""
        try:
            from device_plane.utils.connector_manifest import get_manifest_loader
            loader = get_manifest_loader()
            # Manifests are loaded and can be used for device discovery
        except ImportError:
            pass  # Connector manifest system not available
    
    def scan_devices(self) -> List[DeviceInfo]:
        """Scan for available devices"""
        devices = []
        
        # Scan via connector manifests
        try:
            from device_plane.utils.connector_manifest import get_manifest_loader
            loader = get_manifest_loader()
            manifests = loader.list_manifests(eligible_only=True)  # Only eligible manifests for device discovery
            
            for manifest_id in manifests:
                manifest = loader.get_manifest(manifest_id)
                if not manifest:
                    continue
                
                # Check if this connector has discovery methods
                discovery = manifest.get("discovery", {})
                methods = discovery.get("methods", []) if isinstance(discovery, dict) else []
                
                # Check for always_return_one config first (including dev.mock)
                has_always_return_one = False
                for method in methods:
                    if isinstance(method, dict) and method.get("config", {}).get("always_return_one"):
                        has_always_return_one = True
                        break
                    
                # Special handling for dev.mock or always_return_one: create mock device immediately
                if manifest_id == "dev.mock" or has_always_return_one:
                    # derive device_class/transport if possible
                    device_class = "other"
                    transport = "network"
                    targets = manifest.get("targets", [])
                    if isinstance(targets, list) and targets:
                        device_class_raw = targets[0].get("device_class", device_class)
                        transports = targets[0].get("transports", [])
                        if isinstance(transports, list) and transports:
                            transport_raw = transports[0]
                        else:
                            transport_raw = transport
                    else:
                        device_class_raw = device_class
                        transport_raw = transport
                    
                    # Map device_class to valid device_type
                    device_type = self.map_device_class_to_type(device_class_raw)
                    
                    # Map transport to valid connection_type
                    connection_type = self.map_transport_to_connection_type(transport_raw)
                    
                    try:
                        device = DeviceInfo(
                            device_id=f"{manifest_id}:001",
                            device_type=device_type,
                            name=manifest.get("name") or manifest_id,
                            connection_type=connection_type,
                            manufacturer="BackendOS",
                            model="Mock",
                            status="connected",
                            capabilities=[cap.get("verb_id") for cap in manifest.get("capabilities", []) if cap.get("verb_id")],
                            connector_manifest=manifest_id,
                            metadata={"note": "Mock device for development", "original_device_class": device_class_raw, "original_transport": transport_raw}
                        )
                        devices.append(device)
                    except Exception as e:
                        print(f"Warning: Failed to create DeviceInfo for {manifest_id}: {e}")
                        # Continue - don't fail entire scan
                    continue  # Skip to next manifest, already created mock device
                
                # For other connectors, orchestrate discovery methods
                for method in methods:
                    if not isinstance(method, dict):
                        continue
                    
                    method_type = method.get("type")
                    method_config = method.get("config", {})
                    
                    # Orchestrate discovery based on method type
                    discovered_devices = self._orchestrate_discovery(
                        manifest_id=manifest_id,
                        manifest=manifest,
                        method_type=method_type,
                        method_config=method_config
                    )
                    devices.extend(discovered_devices)
        
        except Exception as e:
            print(f"Warning: Failed to scan via connectors: {e}")
        
        return devices
    
    def _orchestrate_discovery(
        self,
        manifest_id: str,
        manifest: Dict[str, Any],
        method_type: str,
        method_config: Dict[str, Any]
    ) -> List[DeviceInfo]:
        """
        Orchestrate device discovery based on connector's discovery method
        
        Core only orchestrates - actual discovery logic is in connector runtime
        This is pure orchestration, no device-specific code
        """
        devices = []
        
        # Standard discovery types that core can orchestrate
        if method_type == "mdns":
            # mDNS discovery - core can call mDNS library generically
            # But device matching/interpretation is in connector
            try:
                from zeroconf import ServiceBrowser, Zeroconf, ServiceInfo
                import socket
                import threading
                import time
                
                # Get mDNS service type from config
                service_type = method_config.get("service_type") if isinstance(method_config, dict) else None
                if not service_type:
                    # Default service type if not specified
                    service_type = "_http._tcp.local."
                
                # Get match hints from connector manifest
                targets = manifest.get("targets", [])
                match_hints = {}
                if isinstance(targets, list) and targets:
                    match_hints = targets[0].get("match", {})
                
                discovered_services = []
                
                class ServiceListener:
                    def __init__(self, services_list):
                        self.services_list = services_list
                        self.done = False
                    
                    def add_service(self, zeroconf, service_type, name):
                        info = zeroconf.get_service_info(service_type, name)
                        if info:
                            self.services_list.append({
                                "name": name,
                                "service_type": service_type,
                                "addresses": [socket.inet_ntoa(addr) for addr in info.addresses] if info.addresses else [],
                                "port": info.port,
                                "properties": {k.decode('utf-8') if isinstance(k, bytes) else k: 
                                             (v.decode('utf-8') if isinstance(v, bytes) else v) 
                                             for k, v in info.properties.items()} if info.properties else {}
                            })
                    
                    def remove_service(self, zeroconf, service_type, name):
                        pass
                    
                    def update_service(self, zeroconf, service_type, name):
                        pass
                
                timeout = method_config.get("timeout_sec", 5) if isinstance(method_config, dict) else 5
                
                zeroconf = Zeroconf()
                listener = ServiceListener(discovered_services)
                browser = ServiceBrowser(zeroconf, service_type, listener)
                
                # Wait for discovery timeout
                time.sleep(min(timeout, 10))  # Max 10 seconds
                
                browser.cancel()
                zeroconf.close()
                
                # Convert discovered services to DeviceInfo
                for svc in discovered_services:
                    # Skip if match hints don't match (if specified)
                    if match_hints:
                        if "service_name_pattern" in match_hints:
                            import re
                            pattern = match_hints.get("service_name_pattern", "")
                            if pattern and not re.search(pattern, svc.get("name", ""), re.IGNORECASE):
                                continue
                        if "property_match" in match_hints:
                            props = match_hints.get("property_match", {})
                            for key, value in props.items():
                                if svc.get("properties", {}).get(key) != value:
                                    break
                            else:
                                continue  # All properties matched
                    
                    try:
                        device_index = len(devices) + 1
                        device_id = f"{manifest_id}:{device_index:03d}"
                        
                        device = DeviceInfo(
                            device_id=device_id,
                            device_type=self.map_device_class_to_type(manifest.get("targets", [{}])[0].get("device_class", "other") if manifest.get("targets") else "other"),
                            connection_type="network",
                            name=svc.get("name", "").replace(f".{service_type}", ""),
                            manufacturer=svc.get("properties", {}).get("manufacturer"),
                            model=svc.get("properties", {}).get("model"),
                            serial=svc.get("properties", {}).get("serial"),
                            capabilities=[cap.get("verb_id") for cap in manifest.get("capabilities", []) if cap.get("verb_id")],
                            connector_manifest=manifest_id,
                            metadata={
                                "service_name": svc.get("name"),
                                "service_type": service_type,
                                "addresses": svc.get("addresses", []),
                                "port": svc.get("port"),
                                "properties": svc.get("properties", {}),
                                "discovery_method": "mdns"
                            }
                        )
                        devices.append(device)
                    except Exception as e:
                        logger.warning(
                            f"Failed to create DeviceInfo from mDNS service {svc.get('name')} "
                            f"(connector: {manifest_id}, error: {e})"
                        )
            except ImportError:
                # zeroconf not installed - log and continue
                logger.debug(
                    f"mDNS discovery requires zeroconf library (not installed). "
                    f"Install with: pip install zeroconf. "
                    f"Connector: {manifest_id}. "
                    f"Falling back to connector-specific discovery."
                )
            except Exception as e:
                logger.warning(
                    f"mDNS discovery failed for connector {manifest_id}: {e}",
                    exc_info=True
                )
        
        elif method_type == "usb":
            # USB scan - core can enumerate USB generically
            # But device matching is in connector (via match hints in manifest)
            try:
                import usb.core
                import usb.util
                
                # Get match hints from connector manifest (targets[].match)
                targets = manifest.get("targets", [])
                match_hints = {}
                if isinstance(targets, list) and targets:
                    match_hints = targets[0].get("match", {})
                
                # Find all USB devices
                usb_devices = usb.core.find(find_all=True)
                
                device_index = 0
                for usb_device in usb_devices:
                    try:
                        # Skip if match hints don't match (if specified)
                        if match_hints:
                            # Check vendor_id/product_id if specified
                            if "vendor_id" in match_hints and usb_device.idVendor != match_hints.get("vendor_id"):
                                continue
                            if "product_id" in match_hints and usb_device.idProduct != match_hints.get("product_id"):
                                continue
                            # Check class/subclass/protocol if specified
                            if "device_class" in match_hints and usb_device.bDeviceClass != match_hints.get("device_class"):
                                continue
                            if "device_subclass" in match_hints and usb_device.bDeviceSubClass != match_hints.get("device_subclass"):
                                continue
                        
                        # Get device descriptor info (may fail for some devices)
                        manufacturer = None
                        product = None
                        serial = None
                        try:
                            manufacturer = usb.util.get_string(usb_device, usb_device.iManufacturer) if usb_device.iManufacturer else None
                            product = usb.util.get_string(usb_device, usb_device.iProduct) if usb_device.iProduct else None
                            serial = usb.util.get_string(usb_device, usb_device.iSerialNumber) if usb_device.iSerialNumber else None
                        except (usb.core.USBError, ValueError, UnicodeDecodeError):
                            # Some devices don't expose descriptors or have encoding issues
                            pass
                        
                        device_index += 1
                        device_id = f"{manifest_id}:{device_index:03d}"
                        
                        # Create device from USB info
                        device = DeviceInfo(
                            device_id=device_id,
                            device_type=self.map_device_class_to_type(manifest.get("targets", [{}])[0].get("device_class", "other") if manifest.get("targets") else "other"),
                            connection_type="usb",
                            name=product or f"USB Device {device_index}",
                            manufacturer=manufacturer,
                            model=product,
                            serial=serial,
                            capabilities=[cap.get("verb_id") for cap in manifest.get("capabilities", []) if cap.get("verb_id")],
                            connector_manifest=manifest_id,
                            metadata={
                                "vendor_id": f"0x{usb_device.idVendor:04x}",
                                "product_id": f"0x{usb_device.idProduct:04x}",
                                "device_class": usb_device.bDeviceClass,
                                "device_subclass": usb_device.bDeviceSubClass,
                                "device_protocol": usb_device.bDeviceProtocol,
                                "bus": usb_device.bus,
                                "address": usb_device.address,
                                "manufacturer": manufacturer,
                                "product": product,
                                "serial_number": serial,
                                "discovery_method": "usb"
                            }
                        )
                        devices.append(device)
                    except (usb.core.USBError, ValueError, IndexError) as e:
                        # Skip devices that can't be accessed or parsed
                        logger.debug(
                            f"Failed to enumerate USB device (connector: {manifest_id}, error: {e})"
                        )
                        continue
                    except Exception as e:
                        logger.warning(
                            f"Failed to create DeviceInfo from USB device "
                            f"(connector: {manifest_id}, error: {e})"
                        )
            except ImportError:
                # pyusb not installed - log and continue
                logger.debug(
                    f"USB discovery requires pyusb library (not installed). "
                    f"Install with: pip install pyusb. "
                    f"Note: On Windows, you may also need libusb drivers (Zadig tool). "
                    f"Connector: {manifest_id}. "
                    f"Falling back to connector-specific discovery."
                )
            except Exception as e:
                logger.warning(
                    f"USB discovery failed for connector {manifest_id}: {e}",
                    exc_info=True
                )
        
        elif method_type == "serial":
            # Serial port scan - core can list ports generically
            # But device matching is in connector (via match hints in manifest)
            try:
                import serial.tools.list_ports
                
                # Get available serial ports
                available_ports = serial.tools.list_ports.comports()
                
                # Get match hints from connector manifest (targets[].match)
                targets = manifest.get("targets", [])
                match_hints = {}
                if isinstance(targets, list) and targets:
                    match_hints = targets[0].get("match", {})
                
                # Filter ports based on match hints (vendor_id, product_id, description, etc.)
                baud_rates = method_config.get("baud_rates", [9600, 115200]) if isinstance(method_config, dict) else [9600, 115200]
                
                for port_info in available_ports:
                    # Skip if match hints don't match (if specified)
                    if match_hints:
                        # Check vendor_id/product_id if specified
                        if "vendor_id" in match_hints and port_info.vid != match_hints.get("vendor_id"):
                            continue
                        if "product_id" in match_hints and port_info.pid != match_hints.get("product_id"):
                            continue
                        if "description_pattern" in match_hints:
                            import re
                            pattern = match_hints.get("description_pattern", "")
                            if pattern and not re.search(pattern, port_info.description or "", re.IGNORECASE):
                                continue
                    
                    # Create device from port info
                    try:
                        # Get device_class from manifest and map to valid device_type
                        device_class_raw = manifest.get("targets", [{}])[0].get("device_class", "other") if manifest.get("targets") else "other"
                        device_type = self.map_device_class_to_type(device_class_raw)
                        
                        device = DeviceInfo(
                            device_id=f"{manifest_id}:{port_info.device}",
                            device_type=device_type,
                            connection_type="serial",
                            name=port_info.description or port_info.device or manifest.get("name", manifest_id),
                            manufacturer=port_info.manufacturer or None,
                            model=port_info.product or None,
                            serial=port_info.serial_number or None,
                            capabilities=[cap.get("verb_id") for cap in manifest.get("capabilities", []) if cap.get("verb_id")],
                            connector_manifest=manifest_id,
                            metadata={
                                "port": port_info.device,
                                "vid": port_info.vid,
                                "pid": port_info.pid,
                                "description": port_info.description,
                                "serial_number": port_info.serial_number,
                                "hwid": port_info.hwid,
                                "baud_rates": baud_rates,
                                "discovery_method": "serial"
                            }
                        )
                        devices.append(device)
                    except Exception as e:
                        logger.warning(
                            f"Failed to create DeviceInfo from serial port {port_info.device} "
                            f"(connector: {manifest_id}, error: {e})"
                        )
            except ImportError:
                # pyserial not installed - log and continue
                logger.debug(
                    f"Serial discovery requires pyserial library (not installed). "
                    f"Install with: pip install pyserial. "
                    f"Connector: {manifest_id}. "
                    f"Falling back to connector-specific discovery."
                )
            except Exception as e:
                logger.warning(
                    f"Serial discovery failed for connector {manifest_id}: {e}",
                    exc_info=True
                )
        
        elif method_type == "bluetooth":
            # Bluetooth scan - core can scan generically
            # But device matching is in connector
            try:
                if sys.platform == "win32":
                    # Windows: Use Windows Bluetooth API via pywin32
                    import win32api
                    import win32con
                    # Windows Bluetooth discovery requires Bluetooth API calls
                    # For now, log and suggest using custom discovery
                    logger.debug(
                        f"Bluetooth discovery on Windows requires Windows Bluetooth API. "
                        f"Consider using custom discovery method. "
                        f"Connector: {manifest_id}."
                    )
                    # Try to use pybluez if available (may work on some Windows setups)
                    try:
                        import bluetooth  # pybluez library
                        timeout = method_config.get("timeout_sec", 10) if isinstance(method_config, dict) else 10
                        nearby_devices = bluetooth.discover_devices(duration=min(timeout, 30), lookup_names=True, flush_cache=True)
                        
                        targets = manifest.get("targets", [])
                        match_hints = {}
                        if isinstance(targets, list) and targets:
                            match_hints = targets[0].get("match", {})
                        
                        for addr, name in nearby_devices:
                            # Skip if match hints don't match (if specified)
                            if match_hints:
                                if "device_name_pattern" in match_hints:
                                    import re
                                    pattern = match_hints.get("device_name_pattern", "")
                                    if pattern and not re.search(pattern, name or "", re.IGNORECASE):
                                        continue
                            
                            try:
                                device_index = len(devices) + 1
                                device_id = f"{manifest_id}:{device_index:03d}"
                                
                                device = DeviceInfo(
                                    device_id=device_id,
                                    device_type=self.map_device_class_to_type(manifest.get("targets", [{}])[0].get("device_class", "other") if manifest.get("targets") else "other"),
                                    connection_type="bluetooth",
                                    name=name or addr,
                                    manufacturer=None,
                                    model=None,
                                    serial=addr,
                                    capabilities=[cap.get("verb_id") for cap in manifest.get("capabilities", []) if cap.get("verb_id")],
                                    connector_manifest=manifest_id,
                                    metadata={
                                        "address": addr,
                                        "name": name,
                                        "discovery_method": "bluetooth"
                                    }
                                )
                                devices.append(device)
                            except Exception as e:
                                logger.warning(
                                    f"Failed to create DeviceInfo from Bluetooth device {addr} "
                                    f"(connector: {manifest_id}, error: {e})"
                                )
                    except ImportError:
                        logger.debug(
                            f"Bluetooth discovery requires pybluez library (not installed). "
                            f"Install with: pip install pybluez (Linux/Mac) or use custom discovery. "
                            f"Connector: {manifest_id}."
                        )
                else:
                    # Linux/Mac: Use pybluez
                    import bluetooth
                    timeout = method_config.get("timeout_sec", 10) if isinstance(method_config, dict) else 10
                    nearby_devices = bluetooth.discover_devices(duration=min(timeout, 30), lookup_names=True, flush_cache=True)
                    
                    targets = manifest.get("targets", [])
                    match_hints = {}
                    if isinstance(targets, list) and targets:
                        match_hints = targets[0].get("match", {})
                    
                    for addr, name in nearby_devices:
                        # Skip if match hints don't match (if specified)
                        if match_hints:
                            if "device_name_pattern" in match_hints:
                                import re
                                pattern = match_hints.get("device_name_pattern", "")
                                if pattern and not re.search(pattern, name or "", re.IGNORECASE):
                                    continue
                        
                        try:
                            device_index = len(devices) + 1
                            device_id = f"{manifest_id}:{device_index:03d}"
                            
                            device = DeviceInfo(
                                device_id=device_id,
                                device_type=self.map_device_class_to_type(manifest.get("targets", [{}])[0].get("device_class", "other") if manifest.get("targets") else "other"),
                                connection_type="bluetooth",
                                name=name or addr,
                                manufacturer=None,
                                model=None,
                                serial=addr,
                                capabilities=[cap.get("verb_id") for cap in manifest.get("capabilities", []) if cap.get("verb_id")],
                                connector_manifest=manifest_id,
                                metadata={
                                    "address": addr,
                                    "name": name,
                                    "discovery_method": "bluetooth"
                                }
                            )
                            devices.append(device)
                        except Exception as e:
                            logger.warning(
                                f"Failed to create DeviceInfo from Bluetooth device {addr} "
                                f"(connector: {manifest_id}, error: {e})"
                            )
            except ImportError:
                # pybluez not installed - log and continue
                logger.debug(
                    f"Bluetooth discovery requires pybluez library (not installed). "
                    f"Install with: pip install pybluez (Linux/Mac). "
                    f"On Windows, consider using custom discovery. "
                    f"Connector: {manifest_id}. "
                    f"Falling back to connector-specific discovery."
                )
            except Exception as e:
                logger.warning(
                    f"Bluetooth discovery failed for connector {manifest_id}: {e}",
                    exc_info=True
                )
        
        elif method_type == "custom":
            # Custom discovery - call connector runtime discover function if available
            # This is where connector-specific discovery happens
            try:
                # Try to call connector runtime discover function
                runtime = manifest.get("runtime", {}) if isinstance(manifest, dict) else {}
                entrypoint = runtime.get("entrypoint")
                
                if entrypoint:
                    # Import connector runtime module and call discover function
                    import importlib
                    import importlib.util
                    
                    module = None
                    ep = str(entrypoint)
                    if ep.endswith(".py") or "/" in ep or "\\" in ep:
                        # File path: validate and load from file
                        path = self._validate_discovery_entrypoint_path(ep, manifest_id)
                        if path:
                            try:
                                mod_name = f"connector_discover_{manifest_id.replace('.','_')}"
                                spec_obj = importlib.util.spec_from_file_location(mod_name, str(path))
                                if spec_obj and spec_obj.loader:
                                    module = importlib.util.module_from_spec(spec_obj)
                                    spec_obj.loader.exec_module(module)
                                else:
                                    logger.warning(
                                        f"Failed to create module spec for discovery entrypoint: {ep} "
                                        f"(connector: {manifest_id})"
                                    )
                            except Exception as e:
                                logger.warning(
                                    f"Failed to load discovery entrypoint module: {ep} "
                                    f"(connector: {manifest_id}, error: {e})"
                                )
                    else:
                        # Module name: import directly (allowed for built-in modules only)
                        # For security, log when importing non-connector modules
                        if not ep.startswith("connector") and not ep.startswith("connectors"):
                            logger.warning(
                                f"Importing non-connector module as discovery entrypoint: {ep} "
                                f"(connector: {manifest_id}). "
                                f"Consider using file path instead."
                            )
                        try:
                            module = importlib.import_module(ep)
                        except ImportError as e:
                            logger.debug(
                                f"Failed to import discovery entrypoint module: {ep} "
                                f"(connector: {manifest_id}, error: {e})"
                            )
                    
                    # Try to call discover function if module loaded
                    if module:
                        discover_fn = getattr(module, "discover", None)
                        if callable(discover_fn):
                            discovered = discover_fn(config=method_config)
                            if isinstance(discovered, list):
                                # Convert discovered devices to DeviceInfo
                                for dev_data in discovered:
                                    if isinstance(dev_data, dict):
                                        try:
                                            # Map device_type to valid values
                                            raw_device_type = dev_data.get("device_type", "other")
                                            mapped_device_type = self.map_device_class_to_type(raw_device_type)
                                            if mapped_device_type == "other" and raw_device_type not in self.DEVICE_TYPE_MAP:
                                                # Additional mappings for connector-specific types
                                                if raw_device_type in ["adb", "ble", "storage", "usb", "serial"]:
                                                    mapped_device_type = "other"
                                            
                                            # Map connection_type to valid values
                                            raw_connection_type = dev_data.get("connection_type", "network")
                                            mapped_connection_type = self.map_transport_to_connection_type(raw_connection_type)
                                            
                                            device = DeviceInfo(
                                                device_id=dev_data.get("device_id", f"{manifest_id}:{len(devices)+1:03d}"),
                                                device_type=mapped_device_type,
                                                connection_type=mapped_connection_type,
                                                name=dev_data.get("name", manifest_id),
                                                manufacturer=dev_data.get("manufacturer"),
                                                model=dev_data.get("model"),
                                                serial=dev_data.get("serial"),
                                                capabilities=[cap.get("verb_id") for cap in manifest.get("capabilities", [])],
                                                connector_manifest=manifest_id,
                                                metadata=dev_data.get("metadata", {})
                                            )
                                            devices.append(device)
                                        except Exception as e:
                                            logger.warning(f"Failed to create DeviceInfo from discovered device: {e}")
                else:
                    # No runtime entrypoint - this is expected for pure manifest-based connectors
                    # Custom discovery without runtime should use discovery.methods config
                    pass
            except Exception as e:
                logger.warning(
                    f"Custom discovery failed for {manifest_id}: {e}",
                    exc_info=True
                )
        
        elif method_type == "adb":
            # ADB discovery - use adb devices command
            # This is a specialized case of CLI discovery
            try:
                import subprocess
                import re
                
                timeout = method_config.get("timeout_sec", 10) if isinstance(method_config, dict) else 10
                adb_path = method_config.get("adb_path", "adb") if isinstance(method_config, dict) else "adb"
                
                # Run adb devices command
                result = subprocess.run(
                    [adb_path, "devices"],
                    capture_output=True,
                    text=True,
                    timeout=min(timeout, 30)
                )
                
                if result.returncode != 0:
                    logger.debug(
                        f"ADB discovery failed: adb devices returned exit code {result.returncode}. "
                        f"Make sure ADB is installed and in PATH. Connector: {manifest_id}."
                    )
                else:
                    # Parse adb devices output
                    # Format: <serial>    <state>
                    lines = result.stdout.strip().split('\n')[1:]  # Skip header
                    
                    targets = manifest.get("targets", [])
                    match_hints = {}
                    if isinstance(targets, list) and targets:
                        match_hints = targets[0].get("match", {})
                    
                    for line in lines:
                        if not line.strip():
                            continue
                        parts = line.strip().split('\t')
                        if len(parts) < 2:
                            continue
                        serial = parts[0].strip()
                        state = parts[1].strip()
                        
                        # Skip if not authorized or offline
                        if state not in ["device", "unauthorized", "offline"]:
                            continue
                        
                        # Skip if match hints don't match (if specified)
                        if match_hints:
                            if "serial_pattern" in match_hints:
                                import re
                                pattern = match_hints.get("serial_pattern", "")
                                if pattern and not re.search(pattern, serial, re.IGNORECASE):
                                    continue
                        
                        try:
                            device_index = len(devices) + 1
                            device_id = f"{manifest_id}:{serial}"
                            
                            device = DeviceInfo(
                                device_id=device_id,
                                device_type=self.map_device_class_to_type(manifest.get("targets", [{}])[0].get("device_class", "phone") if manifest.get("targets") else "phone"),
                                connection_type="adb",
                                name=f"Android Device {serial[:8]}" if len(serial) > 8 else f"Android Device {serial}",
                                manufacturer=None,
                                model=None,
                                serial=serial,
                                capabilities=[cap.get("verb_id") for cap in manifest.get("capabilities", []) if cap.get("verb_id")],
                                connector_manifest=manifest_id,
                                metadata={
                                    "serial": serial,
                                    "state": state,
                                    "adb_path": adb_path,
                                    "discovery_method": "adb"
                                }
                            )
                            devices.append(device)
                        except Exception as e:
                            logger.warning(
                                f"Failed to create DeviceInfo from ADB device {serial} "
                                f"(connector: {manifest_id}, error: {e})"
                            )
            except FileNotFoundError:
                logger.debug(
                    f"ADB discovery requires ADB tool (not found). "
                    f"Install Android SDK Platform Tools and add to PATH. "
                    f"Connector: {manifest_id}. "
                    f"Falling back to connector-specific discovery."
                )
            except Exception as e:
                logger.warning(
                    f"ADB discovery failed for connector {manifest_id}: {e}",
                    exc_info=True
                )
        
        elif method_type == "cli":
            # CLI discovery - execute CLI command to discover devices
            try:
                import subprocess
                import json
                
                command = method_config.get("command") if isinstance(method_config, dict) else None
                if not command:
                    logger.warning(
                        f"CLI discovery requires 'command' in config. Connector: {manifest_id}."
                    )
                else:
                    parse_output = method_config.get("parse_output", True) if isinstance(method_config, dict) else True
                    timeout = method_config.get("timeout_sec", 10) if isinstance(method_config, dict) else 10
                    shell = method_config.get("shell", False) if isinstance(method_config, dict) else False
                    
                    # Run CLI command
                    if shell:
                        result = subprocess.run(
                            command,
                            shell=True,
                            capture_output=True,
                            text=True,
                            timeout=min(timeout, 60)
                        )
                    else:
                        # Split command into args
                        import shlex
                        args = shlex.split(command) if isinstance(command, str) else command
                        result = subprocess.run(
                            args,
                            capture_output=True,
                            text=True,
                            timeout=min(timeout, 60)
                        )
                    
                    if result.returncode != 0:
                        logger.debug(
                            f"CLI discovery failed: command '{command}' returned exit code {result.returncode}. "
                            f"Connector: {manifest_id}."
                        )
                    else:
                        # Parse output
                        if parse_output:
                            try:
                                # Try JSON first
                                output_data = json.loads(result.stdout)
                                if isinstance(output_data, list):
                                    discovered_list = output_data
                                elif isinstance(output_data, dict) and "devices" in output_data:
                                    discovered_list = output_data["devices"]
                                else:
                                    discovered_list = [output_data]
                            except json.JSONDecodeError:
                                # Parse text output line by line
                                lines = result.stdout.strip().split('\n')
                                discovered_list = [{"raw": line.strip()} for line in lines if line.strip()]
                        else:
                            # Raw output
                            discovered_list = [{"raw": result.stdout.strip()}]
                        
                        targets = manifest.get("targets", [])
                        match_hints = {}
                        if isinstance(targets, list) and targets:
                            match_hints = targets[0].get("match", {})
                        
                        for dev_data in discovered_list:
                            if not isinstance(dev_data, dict):
                                continue
                            
                            # Skip if match hints don't match (if specified)
                            if match_hints:
                                if "device_id_pattern" in match_hints:
                                    import re
                                    pattern = match_hints.get("device_id_pattern", "")
                                    device_id_candidate = dev_data.get("device_id") or dev_data.get("raw", "")
                                    if pattern and not re.search(pattern, str(device_id_candidate), re.IGNORECASE):
                                        continue
                            
                            try:
                                device_index = len(devices) + 1
                                device_id = dev_data.get("device_id") or f"{manifest_id}:{device_index:03d}"
                                
                                # Map device_type correctly
                                device_type_raw = dev_data.get("device_type") or (manifest.get("targets", [{}])[0].get("device_class", "other") if manifest.get("targets") else "other")
                                device_type = self.map_device_class_to_type(device_type_raw)
                                
                                device = DeviceInfo(
                                    device_id=device_id,
                                    device_type=device_type,
                                    connection_type=dev_data.get("connection_type") or "network",
                                    name=dev_data.get("name") or dev_data.get("device_id") or f"Device {device_index}",
                                    manufacturer=dev_data.get("manufacturer"),
                                    model=dev_data.get("model"),
                                    serial=dev_data.get("serial"),
                                    capabilities=[cap.get("verb_id") for cap in manifest.get("capabilities", []) if cap.get("verb_id")],
                                    connector_manifest=manifest_id,
                                    metadata={
                                        "discovery_method": "cli",
                                        "command": command,
                                        "raw_data": dev_data
                                    }
                                )
                                devices.append(device)
                            except Exception as e:
                                logger.warning(
                                    f"Failed to create DeviceInfo from CLI discovery data "
                                    f"(connector: {manifest_id}, error: {e})"
                                )
            except Exception as e:
                logger.warning(
                    f"CLI discovery failed for connector {manifest_id}: {e}",
                    exc_info=True
                )
        
        elif method_type == "inventory":
            # Inventory discovery - read from static inventory file
            try:
                import json
                
                inventory_path = method_config.get("inventory_path") if isinstance(method_config, dict) else None
                if not inventory_path:
                    # Default inventory path
                    inventory_path = pathlib.Path("workspace/inventory/devices.json")
                else:
                    inventory_path = pathlib.Path(inventory_path)
                
                if not inventory_path.exists():
                    logger.debug(
                        f"Inventory discovery: inventory file not found at {inventory_path}. "
                        f"Connector: {manifest_id}. "
                        f"Create inventory file with device list to enable discovery."
                    )
                else:
                    # Load inventory
                    with open(inventory_path, 'r', encoding='utf-8') as f:
                        inventory_data = json.load(f)
                    
                    # Expect list of devices or dict with "devices" key
                    if isinstance(inventory_data, list):
                        inventory_devices = inventory_data
                    elif isinstance(inventory_data, dict) and "devices" in inventory_data:
                        inventory_devices = inventory_data["devices"]
                    else:
                        inventory_devices = [inventory_data]
                    
                    targets = manifest.get("targets", [])
                    match_hints = {}
                    if isinstance(targets, list) and targets:
                        match_hints = targets[0].get("match", {})
                    
                    for dev_data in inventory_devices:
                        if not isinstance(dev_data, dict):
                            continue
                        
                        # Skip if match hints don't match (if specified)
                        if match_hints:
                            if "device_id_pattern" in match_hints:
                                import re
                                pattern = match_hints.get("device_id_pattern", "")
                                device_id_candidate = dev_data.get("device_id") or dev_data.get("serial", "")
                                if pattern and not re.search(pattern, str(device_id_candidate), re.IGNORECASE):
                                    continue
                        
                        try:
                            device_id = dev_data.get("device_id") or f"{manifest_id}:{dev_data.get('serial', 'unknown')}"
                            
                            # Map device_type correctly
                            device_type_raw = dev_data.get("device_type") or (manifest.get("targets", [{}])[0].get("device_class", "other") if manifest.get("targets") else "other")
                            device_type = self.map_device_class_to_type(device_type_raw)
                            
                            device = DeviceInfo(
                                device_id=device_id,
                                device_type=device_type,
                                connection_type=dev_data.get("connection_type") or "network",
                                name=dev_data.get("name") or dev_data.get("device_id") or "Unknown Device",
                                manufacturer=dev_data.get("manufacturer"),
                                model=dev_data.get("model"),
                                serial=dev_data.get("serial"),
                                capabilities=[cap.get("verb_id") for cap in manifest.get("capabilities", []) if cap.get("verb_id")],
                                connector_manifest=manifest_id,
                                metadata={
                                    "discovery_method": "inventory",
                                    "inventory_path": str(inventory_path),
                                    "inventory_data": dev_data
                                }
                            )
                            devices.append(device)
                        except Exception as e:
                            logger.warning(
                                f"Failed to create DeviceInfo from inventory device "
                                f"(connector: {manifest_id}, error: {e})"
                            )
            except Exception as e:
                logger.warning(
                    f"Inventory discovery failed for connector {manifest_id}: {e}",
                    exc_info=True
                )
        
        elif method_type == "upnp":
            # UPnP discovery - discover UPnP devices on network
            try:
                from upnpclient import discover
                
                timeout = method_config.get("timeout_sec", 5) if isinstance(method_config, dict) else 5
                upnp_devices = discover.discover(timeout=min(timeout, 10))
                
                targets = manifest.get("targets", [])
                match_hints = {}
                if isinstance(targets, list) and targets:
                    match_hints = targets[0].get("match", {})
                
                for upnp_device in upnp_devices:
                    try:
                        # Get device info
                        device_type = upnp_device.device_type or "other"
                        friendly_name = upnp_device.friendly_name or upnp_device.location
                        manufacturer = upnp_device.manufacturer if hasattr(upnp_device, 'manufacturer') else None
                        model = upnp_device.model_name if hasattr(upnp_device, 'model_name') else None
                        serial = upnp_device.serial_number if hasattr(upnp_device, 'serial_number') else None
                        
                        # Skip if match hints don't match (if specified)
                        if match_hints:
                            if "device_type_pattern" in match_hints:
                                import re
                                pattern = match_hints.get("device_type_pattern", "")
                                if pattern and not re.search(pattern, device_type, re.IGNORECASE):
                                    continue
                            if "friendly_name_pattern" in match_hints:
                                import re
                                pattern = match_hints.get("friendly_name_pattern", "")
                                if pattern and not re.search(pattern, friendly_name or "", re.IGNORECASE):
                                    continue
                        
                        device_index = len(devices) + 1
                        device_id = f"{manifest_id}:{device_index:03d}"
                        
                        device = DeviceInfo(
                            device_id=device_id,
                            device_type=self.map_device_class_to_type(manifest.get("targets", [{}])[0].get("device_class", "other") if manifest.get("targets") else "other"),
                            connection_type="network",
                            name=friendly_name or device_type,
                            manufacturer=manufacturer,
                            model=model,
                            serial=serial,
                            capabilities=[cap.get("verb_id") for cap in manifest.get("capabilities", []) if cap.get("verb_id")],
                            connector_manifest=manifest_id,
                            metadata={
                                "device_type": device_type,
                                "location": upnp_device.location if hasattr(upnp_device, 'location') else None,
                                "discovery_method": "upnp"
                            }
                        )
                        devices.append(device)
                    except Exception as e:
                        logger.warning(
                            f"Failed to create DeviceInfo from UPnP device "
                            f"(connector: {manifest_id}, error: {e})"
                        )
            except ImportError:
                # upnpclient not installed - log and continue
                logger.debug(
                    f"UPnP discovery requires upnpclient library (not installed). "
                    f"Install with: pip install upnpclient. "
                    f"Connector: {manifest_id}. "
                    f"Falling back to connector-specific discovery."
                )
            except Exception as e:
                logger.warning(
                    f"UPnP discovery failed for connector {manifest_id}: {e}",
                    exc_info=True
                )
        
        elif method_type == "windows_print_api":
            # This should NOT be in core - it's OS-specific
            # Should be in connector runtime or host connector
            # For backward compatibility, we'll delegate to connector runtime
            # But ideally this should be removed from core entirely
            # FIX: Documented - this should be in connector runtime, not core
            # Keeping for backward compatibility, but connectors should use discovery.methods instead
            logger.warning(
                f"windows_print_api discovery type should be in connector runtime, not core. "
                f"Connector: {manifest_id}. "
                f"Consider using custom discovery method instead."
            )
            # Note: This is kept for backward compatibility. New connectors should use discovery.methods.
        
        return devices
    
    def register_device(self, device: DeviceInfo):
        """Register a device"""
        self.devices[device.device_id] = device
    
    def get_device(self, device_id: str) -> Optional[DeviceInfo]:
        """Get device by ID"""
        return self.devices.get(device_id)
    
    def list_devices(self) -> List[DeviceInfo]:
        """List all registered devices"""
        return list(self.devices.values())
    
    def connect_device(self, device_id: str) -> bool:
        """Connect to a device"""
        device = self.get_device(device_id)
        if not device:
            return False
        
        try:
            # FIX: Prefer connector-handled connection (device plane) to keep core full-power + portable.
            # Core should NOT depend on USB/Serial raw drivers (often stub/not-implemented).
            if device.connector_manifest:
                # Connection handled by connector runtime, mark as connected
                device.status = "connected"
                return True

            # Network connection: Use connector runtime instead of deprecated NetworkConnection.
            # Network devices should have connector_manifest and be handled by connector runtime.
            if device.connection_type == "network":
                # Network connection should be handled via connector runtime, not direct connection class.
                # If device has connector_manifest, it's already handled above.
                # If not, mark as error and suggest using connector runtime.
                device.status = "error"
                device.metadata["last_error"] = {
                    "code": "NOT_SUPPORTED",
                    "message": "Network connection without connector_manifest is not supported. Use connector runtime for network device communication."
                }
                return False

            # Unsupported/unknown connection without connector
            device.status = "error"
            device.metadata["last_error"] = {
                "code": "NOT_SUPPORTED",
                "message": f"Core connect not supported for transport={device.connection_type} without connector_manifest. Use connector runtime for USB/Serial connections."
            }
            return False
                
        except Exception as e:
            print(f"Warning: Failed to connect device {device_id}: {e}")
            device.status = "error"
            device.metadata["last_error"] = {"code": "CONNECT_FAILED", "message": str(e)}
            return False
    
    def disconnect_device(self, device_id: str):
        """Disconnect from a device"""
        device = self.get_device(device_id)
        if device:
            # Close connection if exists
            if device_id in self.connections:
                try:
                    self.connections[device_id].disconnect()
                except Exception:  # noqa: BLE001 — broad catch intentional
                    pass
                del self.connections[device_id]
            
            device.status = "disconnected"

# Global device manager instance
_device_manager_instance: Optional[DeviceManager] = None

def get_device_manager() -> DeviceManager:
    """Get global device manager instance"""
    global _device_manager_instance
    if _device_manager_instance is None:
        _device_manager_instance = DeviceManager()
    return _device_manager_instance

