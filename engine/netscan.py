"""Find every 3D printer on this network.

- Flashforge (AD5X, Adventurer 5M): their own UDP search.
- Klipper / Moonraker (Snapmaker U1, Voron, Sovol, Elegoo, Qidi...): any machine
  answering Moonraker's /printer/info on port 7125 or 80.
- Creality stock firmware (K1, K1C, K1 Max, Ender-3 V3, Hi): the WebSocket on 9999.

Only the PC's own local networks (/24 around each of its addresses) are checked.
"""
import json
import socket
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import connect

PORTS = (7125, 80, 9999)


def _my_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))   # no packet is sent; it just picks the main network
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            ips.add(ip)
    except OSError:
        pass
    return {ip for ip in ips if ip.count(".") == 3 and not ip.startswith(("127.", "169.254."))
            and (ip.startswith(("10.", "192.168.")) or (ip.startswith("172.") and 16 <= int(ip.split(".")[1]) <= 31))}


def _open(ip, port, timeout=0.5):
    try:
        socket.create_connection((ip, port), timeout=timeout).close()
        return True
    except OSError:
        return False


def _get(url, timeout=2):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read()).get("result") or {}


def _moonraker(ip, port):
    try:
        info = _get(f"http://{ip}:{port}/printer/info")
    except Exception:
        return None
    if "klippy_state" not in info and "state" not in info and "hostname" not in info:
        return None
    model = ""
    try:
        pi = (_get(f"http://{ip}:{port}/machine/system_info").get("system_info") or {}).get("product_info") or {}
        model = pi.get("machine_type") or pi.get("device_name") or ""
    except Exception:
        pass
    name = model or info.get("hostname") or "Klipper printer"
    guess = "u1" if "snapmaker u1" in model.lower() else None
    return {"ip": ip, "port": port, "name": name, "hostname": info.get("hostname"), "driver": "moonraker", "printer": guess}


def _creality(ip):
    try:
        st = {}
        for m in connect.CrealityK1({"ip": ip})._talk({"method": "get", "params": {"ReqPrinterPara": 1}}, 2):
            try:
                d = json.loads(m)
            except ValueError:
                continue
            if isinstance(d, dict):
                st.update(d)
    except Exception:
        return None
    if not st:
        return None
    model = str(st.get("model") or "")
    return {"ip": ip, "name": ("Creality " + model).strip() if model else (st.get("hostname") or "Creality printer"),
            "hostname": st.get("hostname"), "driver": "creality_k1", "printer": "k1c" if model.upper() == "K1C" else None}


def scan():
    """[{ip, name, driver, printer (Beige id it matches, or None), port?, serial?}]"""
    mine = _my_ips()
    hosts = sorted({f"{ip.rsplit('.', 1)[0]}.{n}" for ip in mine for n in range(1, 255)} - mine)
    found = {}

    with ThreadPoolExecutor(1) as ff_pool:
        ff = ff_pool.submit(connect.discover_flashforge)
        with ThreadPoolExecutor(200) as ex:
            opened = list(ex.map(lambda hp: (hp, _open(*hp)), [(h, p) for h in hosts for p in PORTS]))
        live = {}
        for (h, p), ok in opened:
            if ok:
                live.setdefault(h, set()).add(p)

        def identify(h):
            ports = live[h]
            if 9999 in ports:
                r = _creality(h)
                if r:
                    return r
            for p in (7125, 80):
                if p in ports:
                    r = _moonraker(h, p)
                    if r:
                        return r
            return None
        with ThreadPoolExecutor(32) as ex:
            for r in ex.map(identify, list(live)):
                if r:
                    found[r["ip"]] = r
        for f in ff.result():
            # Only call it an AD5X when the name doesn't clearly say another model.
            other = any(k in (f.get("name") or "").upper() for k in ("5M", "ADVENTURER 4", "ADVENTURER 3", "CREATOR", "GUIDER"))
            found[f["ip"]] = {"ip": f["ip"], "name": "Flashforge " + (f.get("name") or "printer"),
                              "serial": f.get("serial", ""), "driver": "flashforge", "printer": None if other else "ad5x"}
    return sorted(found.values(), key=lambda r: tuple(int(x) for x in r["ip"].split(".")))
