# Experimental Hikvision LAN connector

Install Python 3.10+ and requests (python -m pip install requests). Run python gateway/hikvision_isapi.py on a computer on the device LAN or routed VPN. No incoming branch port is needed. This is ISAPI polling, NOT a native ISUP receiver.

Register the device as ISAPI in the dashboard with a unique serial and branch. Register its employees with matching employee IDs and branch. Set environment variables locally: HIK_DEVICE_URL (device HTTPS URL with trusted certificate), HIK_USER, HIK_PASSWORD, HIK_SERIAL, HIK_SUCCESS_CODES (comma-separated verified major:minor pairs), ZIGTECH_URL (HTTPS dashboard URL), ZIGTECH_GATEWAY_TOKEN (same secret of at least 32 characters on server and agent), HIK_LOOKBACK_MINUTES (default 60). Do not commit secrets. Device HTTP should only be used on an isolated trusted LAN if HTTPS is unavailable.

The agent polls every minute, re-reading a rolling window. Existing server deduplication handles repeat events. A local checkpoint records the last fully acknowledged poll. Set HIK_CHECKPOINT_FILE to a persistent writable path unique to each terminal. After downtime the connector resumes from that checkpoint with a two-minute overlap. If the terminal has already overwritten historical events, the connector cannot restore them. Unknown employees cause batch rejection. Confirm success codes using real device events before production. This is experimental and has not been tested on hardware. Native ISUP requires a separate compatible receiver/SDK on VPS; this connector does not implement that protocol.

Run backend tests from repository root: python -m unittest discover -s tests

## Employee roster preview

Issue a device-specific gateway key in the Super Admin dashboard. Run `python gateway/roster_sync.py` with the same environment as the polling connector. It defaults to preview only. After checking firmware compatibility, set `HIK_ROSTER_APPLY=1` to attempt creation of missing identity records. No existing users are overwritten or deleted, and biometric enrollment and access permissions are not synchronized. Verify the device's handling of validity and access defaults on an isolated test terminal before enabling writes. Do not use the global legacy token for roster access.
