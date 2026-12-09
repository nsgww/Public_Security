"""Small dependency-free ONVIF discovery and SOAP client."""
from .client import OnvifClient, OnvifError, build_username_token
from .discovery import discover

__all__ = ["OnvifClient", "OnvifError", "build_username_token", "discover"]
