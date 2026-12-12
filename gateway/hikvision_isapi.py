"""Run on a trusted branch LAN or VPN. Only confirmed event codes are forwarded."""
import os
import time
import uuid
import json
from pathlib import Path
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
import requests
from requests.auth import HTTPDigestAuth

def required(name):
    value = os.environ.get(name)
    if not value:
        raise RuntimeError("Missing "+name)
    return value

def sync():
    base = required("HIK_DEVICE_URL").rstrip("/")
    target = required("ZIGTECH_URL").rstrip("/")
    if urlsplit(target).scheme != "https":
        raise RuntimeError("Gateway requires HTTPS")
    auth = HTTPDigestAuth(required("HIK_USER"), required("HIK_PASSWORD"))
    token = required("ZIGTECH_GATEWAY_TOKEN")
    serial = required("HIK_SERIAL")
    # Configure verified success codes for this firmware, e.g. 5:75.
    codes = {tuple(map(int, x.split(":"))) for x in required("HIK_SUCCESS_CODES").split(",")}
    end = datetime.now(timezone.utc)
    checkpoint=Path(os.getenv("HIK_CHECKPOINT_FILE","hikvision-"+serial.replace("/","_").replace("\\","_")+".json"))
    start = end - timedelta(minutes=int(os.getenv("HIK_LOOKBACK_MINUTES","60")))
    if checkpoint.exists():
        state=json.loads(checkpoint.read_text())
        if state["serial"] != serial: raise RuntimeError("Checkpoint serial mismatch")
        start=min(end,datetime.fromisoformat(state["through"]))-timedelta(minutes=2)
    search_id = uuid.uuid4().hex
    pos = 0
    with requests.Session() as device, requests.Session() as cloud:
        for _ in range(1000):
            body = {"AcsEventCond":{"searchID":search_id,"searchResultPosition":pos,
                "maxResults":30,"major":0,"minor":0,
                "startTime":start.isoformat(timespec="seconds"),
                "endTime":end.isoformat(timespec="seconds")}}
            r = device.post(base+"/ISAPI/AccessControl/AcsEvent?format=json",
                json=body,auth=auth,timeout=20,allow_redirects=False)
            r.raise_for_status()
            data = r.json()["AcsEvent"]
            items = data.get("InfoList",[])
            events = []
            for item in items:
                if (int(item.get("major",-1)),int(item.get("minor",-1))) not in codes:
                    continue
                pin = str(item.get("employeeNoString") or "")
                stamp = item.get("time")
                if not pin or not stamp:
                    continue
                dt = datetime.fromisoformat(stamp.replace("Z","+00:00"))
                if dt.tzinfo is None:
                    raise ValueError("Device returned timestamp without offset")
                events.append({"employee_id":pin,"timestamp":dt.isoformat()})
            if events:
                response = cloud.post(target+"/api/gateway/events",json={"serial":serial,"events":events},
                    headers={"Authorization":"Bearer "+token},timeout=30,allow_redirects=False)
                if response.status_code != 200 or not response.json().get("ok"):
                    raise RuntimeError("Gateway rejected events: "+str(response.status_code))
            pos += len(items)
            if not items or pos >= int(data.get("totalMatches",pos)):
                # Empty batch serves as a heartbeat after successful device poll.
                response = cloud.post(target+"/api/gateway/events",json={"serial":serial,"events":[]},
                    headers={"Authorization":"Bearer "+token},timeout=30,allow_redirects=False)
                if response.status_code != 200 or not response.json().get("ok"):
                    raise RuntimeError("Gateway heartbeat rejected")
                tmp=checkpoint.with_suffix(checkpoint.suffix+".tmp")
                tmp.write_text(json.dumps({"serial":serial,"through":end.isoformat()}))
                tmp.replace(checkpoint)
                return
        raise RuntimeError("Pagination limit reached")

if __name__ == "__main__":
    while True:
        try:
            sync()
            print("Poll completed",flush=True)
        except Exception as exc:
            print("Poll failed:",type(exc).__name__,flush=True)
        time.sleep(60)
