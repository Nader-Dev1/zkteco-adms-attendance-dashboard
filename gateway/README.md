# Experimental Hikvision LAN connector

Install Python 3.10+ and requests (python -m pip install requests). Run python gateway/hikvision_isapi.py on a computer on the device LAN or routed VPN. No incoming branch port is needed. This is ISAPI polling, NOT a native ISUP receiver.

Register the device as ISAPI in the dashboard with a unique serial and branch. Register its employees with matching employee IDs and branch. Set environment variables locally: HIK_DEVICE_URL (device HTTPS URL with trusted certificate), HIK_USER, HIK_PASSWORD, HIK_SERIAL, HIK_SUCCESS_CODES (comma-separated verified major:minor pairs), ZIGTECH_URL (HTTPS dashboard URL), ZIGTECH_GATEWAY_TOKEN (same secret of at least 32 characters on server and agent), HIK_LOOKBACK_MINUTES (default 60). Do not commit secrets. Device HTTP should only be used on an isolated trusted LAN if HTTPS is unavailable.

The agent polls every minute, re-reading a rolling window. Existing server deduplication handles repeat events. Extended downtime requires manually increasing the lookback; no durable checkpoint yet. Unknown employees cause batch rejection. Confirm success codes using real device events before production. This is experimental and has not been tested on hardware. Native ISUP requires a separate compatible receiver/SDK on VPS; this connector does not implement that protocol.

Run backend tests from repository root: python -m unittest discover -s tests
