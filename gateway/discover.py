"""Discover candidates on an explicitly authorized private IPv4 subnet."""
import argparse
import ipaddress
import socket
import json
from concurrent.futures import ThreadPoolExecutor

def subnet(value):
    net=ipaddress.ip_network(value,strict=False)
    private=any(net.subnet_of(ipaddress.ip_network(x)) for x in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")) if net.version==4 else False
    if not private or net.num_addresses>256:
        raise ValueError("Use an authorized private IPv4 subnet /24 or smaller")
    return net

def probe(host):
    ports=[]
    for port in (4370,80,443,8000):
        try:
            with socket.create_connection((str(host),port),timeout=0.4):
                ports.append(port)
        except OSError:
            pass
    return {"ip":str(host),"open_tcp_ports":ports,"classification":"unverified candidate"} if ports else None

def discover(network):
    with ThreadPoolExecutor(max_workers=16) as pool:
        return [result for result in pool.map(probe,subnet(network).hosts()) if result]

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("subnet")
    args=p.parse_args()
    print(json.dumps(discover(args.subnet),indent=2))
