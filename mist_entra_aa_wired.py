#!/usr/bin/env python3
"""Mist AA Wired: SRX + EX templates that match the Entra Access Assurance demo.

Companion to mist-entra-access-assurance (the wireless / Entra half). This script builds
the wired half on the same Mist org, step by step with an explanation for each stage:
  * six org networks: Manage_Net (untagged), Corp, BYoD, IOT, Quarantine, AP_Mgmt
  * the applications the SRX policy needs (LAN subnets, private ranges, DNS, Mist cloud, AP DNS/NTP)
  * a standalone SRX gateway template: WAN on ge-0/0/0, a LAG (ae10) to the EX4000
    Virtual Chassis carrying every network, a .1 gateway + DHCP scope per network,
    and a zone policy (Corp reaches everything; BYoD/IOT/Manage_Net internet only;
    Quarantine DNS only; AP_Mgmt the Mist cloud, DNS and NTP only)
  * an EX switch template: the VLANs, uplink/NAC port profiles, and role-based rules
    for the EX4000 VC core and the EX4100 edge switches; every non-uplink port runs
    802.1X + MAB on Mist Access Assurance
  * wired Access Assurance labels + rules: Mist AP certificate -> AP trunk (Egress-VLAN-Name),
    Mist AP MAC (MAB) -> AP_Mgmt, EAP-TLS -> Corp, known IOT MACs -> IOT,
    everything else -> Quarantine; Marvis Minis test user -> block
  * an AP device profile that turns on the 802.1X supplicant on the AP uplink
  * optionally assigns both templates to the demo site, and the AP profile to its APs
  * a Word report of everything done

Before the first change it saves a snapshot (<ini>.state.json). --teardown deletes only
what this script created and puts back only the site fields it changed, so it never
touches the Entra builder's objects (and the Entra builder never touches these).

Usage:
    python3 mist_entra_aa_wired.py [--ini PATH] [--dry-run] [--pause] [--assign-site | --templates-only]
    python3 mist_entra_aa_wired.py --teardown [--yes]
    python3 mist_entra_aa_wired.py --report     (read only: Word report of what is built now)
"""
import argparse
import configparser
import ipaddress
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_INI = os.path.join(HERE, "mist_entra_aa_wired.ini")
DRY = "(dry-run)"
NET_KEYS = ("manage", "corp", "byod", "iot", "quarantine", "ap_mgmt")
NET_DEFAULTS = {"ap_mgmt": "AP_Mgmt, 192.168.50.0/24, 50"}  # added after v1.0.0: older inis lack it
OLD_KEYS = {"ap_mgmt": "ap_quarantine", "ap_mgmt_lease": "ap_quarantine_lease"}  # names used during development
MAX_NAME = 32  # Mist UI limit
# The Mist UI will not save these with spaces (the API accepts them, the UI then refuses edits).
NO_SPACES = ("gw_template", "sw_template", "app_lan", "app_private", "app_dns", "app_mist", "app_ap_dns", "app_ap_ntp")


class BuildError(Exception):
    pass


# --------------------------------------------------------------------------- screen output
COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def _c(code, text):
    return f"\033[{code}m{text}\033[0m" if COLOR else text


RUN_TS = datetime.now()
RUN_DIR = None
_ANSI = re.compile(r"\033\[[0-9;]*m")


class _Tee:
    """Copy the screen into the audit log, without colours and with a time on every line."""

    def __init__(self, real, fh):
        self.real, self.fh, self.bol = real, fh, True

    def write(self, s):
        self.real.write(s)
        for part in _ANSI.sub("", s).splitlines(keepends=True):
            if self.bol:
                self.fh.write(datetime.now().strftime("%H:%M:%S  "))
            self.fh.write(part)
            self.bol = part.endswith("\n")
        self.fh.flush()
        return len(s)

    def flush(self):
        self.real.flush()
        self.fh.flush()

    def isatty(self):
        return self.real.isatty()

    def __getattr__(self, name):
        return getattr(self.real, name)


def output_setting(cfg, key, default):
    return (cfg.get("output", key, fallback="").strip() if cfg.has_section("output") else "") or default


def start_audit_log(cfg, ini_path, mode, argv):
    global RUN_DIR
    root = os.path.expanduser(output_setting(cfg, "runs_dir", "runs"))
    if not os.path.isabs(root):
        root = os.path.join(os.path.dirname(os.path.abspath(ini_path)), root)
    RUN_DIR = os.path.join(root, f"{RUN_TS:%Y%m%d-%H%M%S}_{mode}")
    os.makedirs(RUN_DIR, exist_ok=True)
    base, ext = os.path.splitext(os.path.basename(output_setting(cfg, "audit_log", "Mist_AA_Wired_Audit.log")))
    path = os.path.join(RUN_DIR, f"{base}_{RUN_TS:%Y%m%d-%H%M%S}_{mode}{ext or '.log'}")
    fh = open(path, "w", encoding="utf-8")
    fh.write(f"Mist AA Wired (SRX + EX) - audit log\nRun:     {mode}\n"
             f"Started: {RUN_TS:%Y-%m-%d %H:%M:%S} {time.strftime('%Z')}\n"
             f"Ini:     {os.path.abspath(ini_path)}\nCommand: {' '.join(argv)}\n{'=' * 72}\n")
    sys.stdout = _Tee(sys.stdout, fh)
    sys.stderr = _Tee(sys.stderr, fh)
    return path


GOOD = {"created", "updated", "assigned", "set", "deleted", "restored"}


class Run:
    """Stage banners on screen + event log for the Word report."""

    def __init__(self, total, pause=False):
        self.total, self.pause, self.n = total, pause, 0
        self.stages, self.cur, self.t0 = [], None, None

    def stage(self, title, explain):
        self.end()
        self.n += 1
        if self.pause and self.n > 1:
            input(_c("2", "   Press Enter for the next step..."))
        print()
        print(_c("1;36", f"━━ Step {self.n}/{self.total}  {title} ") + _c("36", "━" * max(3, 60 - len(title))))
        print(_c("2", f"   {explain}"))
        self.cur = {"title": title, "explain": explain, "events": [], "secs": 0}
        self.t0 = time.time()

    def end(self):
        if self.cur:
            self.cur["secs"] = time.time() - self.t0
            self.stages.append(self.cur)
            print(_c("2", f"   done in {self.cur['secs']:.1f}s"))
            self.cur = None

    def log(self, status, kind, name, extra=""):
        if status in GOOD:
            sym, col = "✓", "32"
        elif status in ("exists", "unchanged"):
            sym, col = "•", "2"
        elif status.startswith("would"):
            sym, col = "○", "33"
        elif status in ("note", "skipped"):
            sym, col = "i", "33"
        else:
            sym, col = "!", "31"
        line = f"   {_c(col, sym)} {_c(col, status.ljust(9))} {kind}: {_c('1', name)}"
        print(line + (_c("2", f"  ({extra})") if extra else ""))
        if self.cur is not None:
            self.cur["events"].append((status, kind, name, extra))


RUN = Run(0)


def log(status, kind, name, extra=""):
    RUN.log(status, kind, name, extra)


# --------------------------------------------------------------------------- state (snapshot)
class State:
    """Snapshot of what this script changed + everything it created. Separate from the
    Entra builder's snapshot, so neither teardown touches the other's objects."""

    def __init__(self, path, dry=False):
        self.path, self.dry = path, dry
        self.data = json.load(open(path)) if os.path.exists(path) else None

    @property
    def exists(self):
        return self.data is not None

    def start(self, snapshot):
        if self.data is None:
            self.data = {"snapshot": snapshot, "created": []}
            self.save()

    def record(self, kind, oid, name, **extra):
        if self.dry or self.data is None:
            return
        self.data["created"].append({"kind": kind, "id": oid, "name": name, **extra})
        self.save()

    def owns(self, kind, oid):
        return any(c["kind"] == kind and c["id"] == oid for c in (self.data or {}).get("created", []))

    def save(self):
        if self.dry:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.data, f, indent=1)
        os.replace(tmp, self.path)

    def finish(self):
        """Archive the used snapshot into this run's folder."""
        name = os.path.basename(self.path).replace(".state.json", f".state.restored-{datetime.now():%Y%m%d-%H%M%S}.json")
        done = os.path.join(RUN_DIR or os.path.dirname(self.path), name)
        os.replace(self.path, done)
        return done


STATE = None


# --------------------------------------------------------------------------- config
def load_config(path):
    if not os.path.exists(path):
        raise BuildError(f"ini not found: {path} (copy mist_entra_aa_wired.ini.example)")
    cfg = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    cfg.read(path)
    for sec in ("mist", "site", "networks", "gateway", "switch", "nac"):
        if not cfg.has_section(sec):
            raise BuildError(f"ini is missing [{sec}]")
    return cfg


def csv_list(value):
    return [x.strip() for x in (value or "").split(",") if x.strip()]


def setting(sec, key, default):
    return (sec.get(key, "") or "").strip() or default


def plan(cfg):
    """Everything the build will create, derived from the ini. Fails fast on bad values."""
    nw = cfg["networks"]
    start, end = int(setting(nw, "dhcp_start", "10")), int(setting(nw, "dhcp_end", "200"))
    nets = {}
    for key in NET_KEYS:
        parts = csv_list(nw.get(key, "") or nw.get(OLD_KEYS.get(key, ""), "") or NET_DEFAULTS.get(key, ""))
        if len(parts) < 2:
            raise BuildError(f"[networks] {key} needs 'name, subnet[, vlan]'")
        name, subnet = parts[0], ipaddress.ip_network(parts[1], strict=True)
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            raise BuildError(f"[networks] {key}: '{name}' may only use letters, digits, '-', '_' and '.'")
        vlan = int(parts[2]) if len(parts) > 2 else None
        if key != "manage" and not vlan:
            raise BuildError(f"[networks] {key} needs a VLAN ID")
        hosts = list(subnet.hosts())
        if end >= len(hosts):
            raise BuildError(f"[networks] dhcp_end {end} does not fit {subnet}")
        nets[key] = {"name": name, "subnet": str(subnet), "vlan": vlan, "gw": str(hosts[0]),
                     "start": str(hosts[start - 1]), "end": str(hosts[end - 1]), "prefix": subnet.prefixlen}
    g, s, n = cfg["gateway"], cfg["switch"], cfg["nac"]
    app = setting(g, "app_prefix", "Wired")
    nac = setting(n, "prefix", "Wired")
    p = {
        "nets": nets,
        "dns": csv_list(setting(nw, "dns_servers", "8.8.8.8, 1.1.1.1")),
        "lease": int(setting(nw, "lease_time", "86400")),
        "gw_template": setting(g, "template", "Wired-SRX-Standalone"),
        "wan_port": setting(g, "wan_port", "ge-0/0/0"),
        "wan_ip": setting(g, "wan_ip", "dhcp"),
        "wan_gateway": setting(g, "wan_gateway", ""),
        "lan_ports": setting(g, "lan_ports", "ge-0/0/3-4"),
        "ae_idx": setting(g, "ae_idx", "10"),
        "app_lan": f"{app}-LAN-Subnets",
        "app_private": f"{app}-Private-Ranges",
        "app_dns": f"{app}-DNS",
        "app_mist": f"{app}-Mist-Cloud",
        "app_ap_dns": f"{app}-AP-DNS",
        "app_ap_ntp": f"{app}-AP-NTP",
        # What a Mist AP needs before it is trusted (mist.com/documentation/ports-enable-firewall)
        "ap_cloud_hosts": csv_list(g.get("ap_cloud_hosts", "")),
        "ap_dns": csv_list(setting(g, "ap_dns_servers", "8.8.8.8, 8.8.4.4")),
        # NTP: "any" = UDP 123 to anywhere; otherwise IPs/CIDRs or hostnames; blank = none.
        "ap_ntp": csv_list(g.get("ap_ntp_servers", "any") if g is not None else "any"),
        "ap_lease": int(setting(nw, "ap_mgmt_lease", nw.get("ap_quarantine_lease", "3600"))),
        "sw_template": setting(s, "template", "Wired-EX-Campus"),
        "core_role": setting(s, "core_role", "wired-core"),
        "edge_role": setting(s, "edge_role", "wired-edge"),
        "core_uplink": setting(s, "core_uplink", "ge-0/0/11,ge-1/0/11"),
        "core_uplink_ae": int(setting(s, "core_uplink_ae", "10")),
        "core_downlinks": [],
        # Every non-uplink port is a NAC port by default: Mist APs get their trunk from the AP rule.
        # *_ap_ports keeps fixed AP trunk ports if you want some.
        "core_ap": (s.get("core_ap_ports", "") or "").strip(),
        "core_nac": setting(s, "core_nac_ports", "mge-0/0/0-3,mge-1/0/0-3,ge-0/0/4-10,ge-1/0/4-10"),
        "edge_uplink": setting(s, "edge_uplink", "xe-0/1/0-1"),
        "edge_uplink_ae": int(setting(s, "edge_uplink_ae", "1")),
        "edge_ap": (s.get("edge_ap_ports", "") or "").strip(),
        "edge_nac": setting(s, "edge_nac_ports", "ge-0/0/0-11"),
        "reauth": setting(s, "reauth_interval", "3600"),
        "tag_corp": f"{nac} VLAN: {nets['corp']['name']}",
        "tag_iot": f"{nac} VLAN: {nets['iot']['name']}",
        "tag_quar": f"{nac} VLAN: {nets['quarantine']['name']}",
        "tag_iot_macs": f"{nac} IOT MACs",
        "rule_corp": f"{nac} EAP-TLS to {nets['corp']['name']}",
        "rule_iot": f"{nac} IOT MAB to {nets['iot']['name']}",
        "rule_quar": f"{nac} other to {nets['quarantine']['name']}",
        "iot_macs": [re.sub(r"[^0-9a-f]", "", m.lower()) for m in csv_list(n.get("iot_macs", ""))],
        "first_order": int(setting(n, "first_order", "10")),
        "rule_group": setting(n, "group", "Wired Policies"),
        "ap_profile": setting(cfg["ap"] if cfg.has_section("ap") else {}, "device_profile", "AP-802.1x-Profile"),
        "ap_trunk": setting(n, "ap_trunk", "true").lower() in ("1", "true", "yes", "on"),
        # Untagged network on the AP trunk. ap_mgmt = the same VLAN MAB gave the AP, so its
        # address never changes (Mist APs don't re-DHCP when 802.1X moves their VLAN).
        "ap_native": {"ap_quarantine": "ap_mgmt"}.get(setting(n, "ap_native", "ap_mgmt"), setting(n, "ap_native", "ap_mgmt")),
        "tag_ap_cert": f"{nac} Mist AP cert",
        "tag_ap_port": f"{nac} AP trunk VLANs",
        "rule_ap": f"{nac} Mist AP to AP trunk",
        "tag_ap_mac": f"{nac} Mist AP MACs",
        "tag_ap_mgmt": f"{nac} VLAN: {nets['ap_mgmt']['name']}",
        "rule_ap_mab": f"{nac} AP MAB to {nets['ap_mgmt']['name']}",
        "ap_mac_prefixes": [m.strip().lower() for m in csv_list(n.get("ap_mac_prefixes", "003e73*, 5c5b35*, d420b0*, ac2316*"))],
        "marvis_user": n.get("marvis_user", "").strip(),
        "marvis_tag": setting(n, "marvis_tag", "Marvis User"),
        "marvis_rule": setting(n, "marvis_rule", "Marvis User"),
        "marvis_group": setting(n, "marvis_group", "Marvis Catch"),
        "marvis_action": setting(n, "marvis_action", "block").lower(),
        "sites": csv_list(setting(cfg["site"], "names", "Primary Site")),
    }
    for chunk in setting(s, "core_downlinks", "xe-0/1/2,xe-1/1/2|1; xe-0/1/3,xe-1/1/3|2").split(";"):
        ports, _, idx = chunk.strip().partition("|")
        if not (ports.strip() and idx.strip().isdigit()):
            raise BuildError(f"[switch] core_downlinks: '{chunk.strip()}' should be ports|ae_idx")
        p["core_downlinks"].append((ports.strip(), int(idx)))
    if p["ap_native"] not in ("manage", "ap_mgmt"):
        raise BuildError("[nac] ap_native must be manage or ap_mgmt")
    if p["ap_lease"] < 3600:  # Mist silently leaves a shorter lease out of the SRX config
        raise BuildError("[networks] ap_mgmt_lease must be at least 3600 (the Mist minimum)")
    if p["marvis_action"] not in ("allow", "block"):
        raise BuildError("[nac] marvis_action must be allow or block")
    bad = [m for m in p["iot_macs"] if len(m) != 12]
    if bad:
        raise BuildError(f"[nac] iot_macs: not MAC addresses: {', '.join(bad)}")
    for key in ("gw_template", "sw_template", "app_lan", "app_private", "app_dns", "app_mist", "app_ap_dns", "app_ap_ntp", "tag_corp", "tag_iot",
                "tag_quar", "tag_iot_macs", "rule_corp", "rule_iot", "rule_quar", "rule_group",
                "tag_ap_cert", "tag_ap_port", "rule_ap", "tag_ap_mac", "tag_ap_mgmt", "rule_ap_mab",
                "marvis_tag", "marvis_rule", "marvis_group"):
        if key in NO_SPACES and not re.fullmatch(r"[A-Za-z0-9_.-]+", p[key]):
            raise BuildError(f"Mist name '{p[key]}' may only use letters, digits, '-', '_' and '.' "
                             "(the Mist UI refuses to save WAN Edge templates, apps and networks with spaces)")
        if len(p[key]) > MAX_NAME:
            raise BuildError(f"Mist name '{p[key]}' is {len(p[key])} chars (max {MAX_NAME}) - shorten it in the ini")
    return p


def mist_credentials(cfg):
    m = cfg["mist"]
    cloud, token = m.get("cloud", "").strip(), m.get("token", "").strip()
    if not (cloud and token):
        store = os.path.expanduser(m.get("credentials", "").strip())
        label = m.get("label", "").strip()
        if not (store and label):
            raise BuildError("[mist] needs cloud + token (or credentials + label)")
        sc = configparser.ConfigParser()
        sc.read(store)
        if not sc.has_section(label):
            raise BuildError(f"label [{label}] not in {store}")
        cloud, token = sc[label].get("cloud", "").strip(), sc[label].get("token", "").strip()
    cloud = cloud.replace("https://", "").rstrip("/")
    if cloud.startswith("manage."):
        cloud = "api." + cloud[len("manage."):]
    return cloud, token


def build_session(cfg):
    s = requests.Session()
    if cfg.has_section("network"):
        net = cfg["network"]
        ca = net.get("ca_bundle", "").strip()
        if ca:
            s.verify = os.path.expanduser(ca)
        elif not net.getboolean("verify_ssl", fallback=True):
            s.verify = False
            requests.packages.urllib3.disable_warnings()
        proxies = {k: net.get(f"{k}_proxy", "").strip() for k in ("http", "https")}
        proxies = {k: v for k, v in proxies.items() if v}
        if proxies:
            s.proxies.update(proxies)
    return s


# --------------------------------------------------------------------------- Mist API
class Mist:
    def __init__(self, session, cloud, token, org_id=None):
        self.s, self.cloud = session, cloud
        self.base = f"https://{cloud}/api/v1"
        self.h = {"Authorization": f"Token {token}"}
        self.org_id = org_id or self._single_org()
        self.org = f"{self.base}/orgs/{self.org_id}"

    def req(self, method, url, body=None, ok404=False):
        r = self.s.request(method, url, headers=self.h, json=body, timeout=60)
        if ok404 and r.status_code == 404:
            return None
        if not r.ok:
            raise BuildError(f"Mist {method} {url.replace(self.base, '')} -> {r.status_code}: {r.text[:400]}")
        return r.json() if r.text else {}

    def _single_org(self):
        me = self.req("GET", f"{self.base}/self")
        orgs = [p["org_id"] for p in me.get("privileges", [])
                if p.get("scope") == "org" and p.get("role") in ("admin", "write")]
        if len(orgs) != 1:
            raise BuildError(f"token has write access to {len(orgs)} orgs - set [mist] org_id")
        return orgs[0]

    def list(self, ep):
        return self.req("GET", f"{self.org}/{ep}?limit=1000")

    def find(self, ep, value, key="name"):
        hits = [o for o in self.list(ep) if o.get(key) == value]
        if len(hits) > 1:
            raise BuildError(f"{len(hits)} Mist {ep} named '{value}' - remove duplicates first")
        return hits[0] if hits else None

    def create(self, ep, body):
        return self.req("POST", f"{self.org}/{ep}", body)

    def update(self, ep, oid, body):
        return self.req("PUT", f"{self.org}/{ep}/{oid}", body)

    def delete(self, ep, oid):
        return self.req("DELETE", f"{self.org}/{ep}/{oid}", ok404=True)


KIND = {"networks": "network", "services": "application", "gatewaytemplates": "SRX gateway template",
        "networktemplates": "EX switch template", "nactags": "NAC label", "nacrules": "auth policy rule",
        "deviceprofiles": "AP device profile"}


def differs(want, have):
    """True if any key in want (recursively) is not what Mist holds."""
    if isinstance(want, dict):
        return not isinstance(have, dict) or any(differs(v, have.get(k)) for k, v in want.items())
    return want != have


CREATE_ONLY = ("order",)  # set when created, then left alone: the Mist UI renumbers rules when they are moved


def ensure(mist, ep, name, body, dry, explain="", same=None):
    """Create by name, or bring our own object up to date. A same-named object this script
    did not create is reused only if `same(obj)` says it matches; otherwise stop."""
    kind = KIND[ep]
    obj = mist.find(ep, name)
    if obj:
        body = {k: v for k, v in body.items() if k not in CREATE_ONLY}
    if obj and not STATE.owns(ep, obj["id"]):
        if same and same(obj):
            log("exists", kind, name, "already in the org - reused, never deleted by teardown")
            return obj
        raise BuildError(f"{kind} '{name}' already exists in the org and was not created by this script - "
                         "rename it in the ini (or remove it) and re-run")
    if obj:
        if not differs(body, obj):
            log("unchanged", kind, name)
            return obj
        if dry:
            log("would update", kind, name, "differs from the ini")
            return obj
        obj = mist.update(ep, obj["id"], {**obj, **body})
        log("updated", kind, name, "brought in line with the ini")
        return obj
    if dry:
        log("would create", kind, name, explain)
        return {"id": DRY, **body}
    obj = mist.create(ep, body)
    STATE.record(ep, obj["id"], name)
    log("created", kind, name, explain)
    return obj


# --------------------------------------------------------------------------- Entra link (read only)
def entra_link(cfg, ini_path, mist, p):
    """Compare with the sibling Entra builder's ini: same org? SSID VLANs on our networks?
    Read only - never changes that ini or anything the Entra builder created."""
    if not cfg.has_section("entra_link"):
        return []
    path = os.path.expanduser(cfg["entra_link"].get("ini", "").strip())
    if not path:
        return []
    if not os.path.isabs(path):
        path = os.path.join(os.path.dirname(os.path.abspath(ini_path)), path)
    if not os.path.exists(path):
        log("note", "Entra builder ini", path, "not found - link check skipped")
        return []
    e = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    e.read(path)
    notes = []
    e_org = e.get("mist", "org_id", fallback="").strip()
    if e_org and e_org != mist.org_id:
        raise BuildError(f"the Entra builder ini points at org {e_org}, this one at {mist.org_id} - "
                         "both halves of the demo must be on the same org")
    log("set", "Entra builder ini", os.path.basename(path), "same org" if e_org else "org not set there")
    n = p["nets"]
    vlans = {v["vlan"]: v["name"] for v in n.values() if v["vlan"]}
    checks = [
        ("[wlan] psk_vlan_id", e.get("wlan", "psk_vlan_id", fallback=""), n["byod"]),
        ("[wlan] cert_vlan_id", e.get("wlan", "cert_vlan_id", fallback=""), n["corp"]),
    ]
    if e.getboolean("psk_portal_isolated", "enabled", fallback=False):
        checks.append(("[psk_portal_isolated] vlan_id", e.get("psk_portal_isolated", "vlan_id", fallback=""),
                       n["quarantine"]))
    if e.getboolean("openroaming", "enabled", fallback=False):
        checks.append(("[openroaming] vlan_id", e.get("openroaming", "vlan_id", fallback=""), n["byod"]))
    for key, val, want in checks:
        val = (val or "").strip()
        if val == str(want["vlan"]):
            log("exists", "Entra SSID VLAN", f"{key} = {val}", f"{want['name']}")
        else:
            msg = (f"{key} is {'blank' if not val else val} - suggest {want['vlan']} ({want['name']}); "
                   + ("blank = untagged, so those clients land on " + n["manage"]["name"] if not val
                      else f"VLAN {val} is {'not one of these networks' if int(val) not in vlans else vlans[int(val)]}"))
            log("note", "Entra SSID VLAN", key, msg)
            notes.append(msg)
    return notes


# --------------------------------------------------------------------------- build steps
def find_site(mist, p):
    sites = mist.list("sites")
    for name in p["sites"]:
        for s in sites:
            if s["name"] == name:
                return s
    raise BuildError(f"none of the [site] names exist in the org: {', '.join(p['sites'])}")


def step_networks(mist, p, dry):
    for key in NET_KEYS:
        n = p["nets"][key]
        body = {"name": n["name"], "subnet": n["subnet"], "isolation": False, "disallow_mist_services": False}
        if n["vlan"]:
            body["vlan_id"] = n["vlan"]

        def same(obj, n=n):
            return obj.get("subnet") == n["subnet"] and str(obj.get("vlan_id") or "") == str(n["vlan"] or "")
        ensure(mist, "networks", n["name"], body, dry,
               f"{n['subnet']}, " + (f"VLAN {n['vlan']}" if n["vlan"] else "untagged"), same)


def ap_cloud_hosts(mist, p):
    """[gateway] ap_cloud_hosts, or the AP hosts Mist lists for this cloud: the shared terminator and
    redirect, plus the regional terminator and portal (api.gc3.mist.com -> *.gc3.mist.com)."""
    if p["ap_cloud_hosts"]:
        return p["ap_cloud_hosts"]
    m = re.fullmatch(r"api\.([a-z0-9]+)\.mist\.com", mist.cloud)
    if not m:
        raise BuildError(f"can't work out the Mist AP hosts for {mist.cloud} - set [gateway] ap_cloud_hosts "
                         "(see mist.com/documentation/ports-enable-firewall)")
    r = m.group(1)
    return ["ep-terminator.mistsys.net", f"ep-terminator.{r}.mist.com", f"portal.{r}.mist.com", "redirect.mist.com"]


def ntp_dest(items):
    """Mist application destination for the AP NTP servers: 'any', addresses, or hostnames."""
    if [i.lower() for i in items] == ["any"]:
        return {"addresses": ["0.0.0.0/0"]}
    addr = [i if "/" in i else f"{i}/32" for i in items if re.fullmatch(r"[\d./]+", i)]
    return {"addresses": addr} if len(addr) == len(items) else {"hostnames": items}


def step_apps(mist, p, dry):
    lans = [p["nets"][k]["subnet"] for k in NET_KEYS]
    apps = [
        (p["app_lan"], {"addresses": lans, "specs": [{"protocol": "any"}]},
         "the demo subnets - Corp's route to the other networks"),
        (p["app_private"], {"addresses": ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"],
                            "specs": [{"protocol": "any"}]}, "RFC 1918 - blocked for internet-only networks"),
        (p["app_dns"], {"addresses": ["0.0.0.0/0"],
                        "specs": [{"protocol": "udp", "port_range": "53"}, {"protocol": "tcp", "port_range": "53"}]},
         "DNS only - all that Quarantine may reach"),
        (p["app_mist"], {"hostnames": ap_cloud_hosts(mist, p), "specs": [{"protocol": "tcp", "port_range": "443"}]},
         "the Mist cloud hosts an AP needs (TCP 443)"),
        (p["app_ap_dns"], {"addresses": [f"{a}/32" for a in p["ap_dns"]],
                           "specs": [{"protocol": "udp", "port_range": "53"}, {"protocol": "tcp", "port_range": "53"}]},
         "DNS to " + ", ".join(p["ap_dns"]) + " only"),
    ]
    if p["ap_ntp"]:
        apps.append((p["app_ap_ntp"], {**ntp_dest(p["ap_ntp"]), "specs": [{"protocol": "udp", "port_range": "123"}]},
                     "NTP (UDP 123) to " + ", ".join(p["ap_ntp"])))
    for name, extra, why in apps:
        ensure(mist, "services", name, {"name": name, "type": "custom", **extra}, dry, why)


def gateway_body(p):
    n = p["nets"]
    names = [n[k]["name"] for k in NET_KEYS]
    tagged = [n[k]["name"] for k in NET_KEYS if k != "manage"]
    wan_ip = {"type": "dhcp"}
    if p["wan_ip"].lower() != "dhcp":
        ip, _, pfx = p["wan_ip"].partition("/")
        wan_ip = {"type": "static", "ip": ip, "netmask": f"/{pfx or '24'}", "gateway": p["wan_gateway"]}
    m, c, b, i, q, a = (n[k]["name"] for k in NET_KEYS)
    return {
        "name": p["gw_template"],
        "type": "standalone",
        "dns_servers": p["dns"],
        "ip_configs": {n[k]["name"]: {"type": "static", "ip": n[k]["gw"], "netmask": f"/{n[k]['prefix']}"}
                       for k in NET_KEYS},
        "dhcpd_config": {"enabled": True, **{
            n[k]["name"]: {"type": "local", "ip_start": n[k]["start"], "ip_end": n[k]["end"],
                           "gateway": n[k]["gw"],
                           "dns_servers": p["ap_dns"] if k == "ap_mgmt" else p["dns"],
                           # short lease on AP_Mgmt bounds the outage if ap_native = manage
                           "lease_time": p["ap_lease"] if k == "ap_mgmt" else p["lease"]}
            for k in NET_KEYS}},
        "port_config": {
            p["wan_port"]: {"name": "wan", "usage": "wan", "wan_type": "broadband", "ip_config": wan_ip,
                            "wan_source_nat": {"disabled": False}},
            p["lan_ports"]: {"usage": "lan", "aggregated": True, "ae_idx": p["ae_idx"],
                             "port_network": m, "networks": tagged},
        },
        "path_preferences": {
            "wan": {"strategy": "ordered", "paths": [{"name": "wan", "type": "wan"}]},
            "lan": {"strategy": "ordered", "paths": [{"type": "local", "networks": names}]},
        },
        "service_policies": [
            {"name": f"{c}-to-LAN", "tenants": [c], "services": [p["app_lan"]],
             "action": "allow", "path_preference": "lan"},
            {"name": f"{c}-to-Internet", "tenants": [c], "services": ["any"],
             "action": "allow", "path_preference": "wan"},
            # Mist skips a policy with no path_preference ("does not have path_preference specified").
            # Traffic between these zones is already denied by default; this stops them reaching
            # private ranges beyond the WAN (e.g. the upstream lab), ahead of Internet-Only.
            {"name": "Block-Private", "tenants": [m, b, i, q], "services": [p["app_private"]],
             "action": "deny", "path_preference": "wan"},
            {"name": "Internet-Only", "tenants": [m, b, i], "services": ["any"],
             "action": "allow", "path_preference": "wan"},
            {"name": f"{q}-DNS", "tenants": [q], "services": [p["app_dns"]],
             "action": "allow", "path_preference": "wan"},
            # An AP that has only passed MAB: the Mist cloud and its DNS servers, nothing else.
            {"name": f"{a}-Mist", "tenants": [a], "services": [p["app_mist"], p["app_ap_dns"]] + ([p["app_ap_ntp"]] if p["ap_ntp"] else []),
             "action": "allow", "path_preference": "wan"},
        ],
    }


def step_gateway(mist, p, dry):
    return ensure(mist, "gatewaytemplates", p["gw_template"], gateway_body(p), dry,
                  f"standalone; WAN {p['wan_port']}, ae{p['ae_idx']} {p['lan_ports']} to the core")


def switch_body(p):
    n = p["nets"]
    tagged = [n[k]["name"] for k in NET_KEYS if k != "manage"]
    nac_vlans = [n[k]["name"] for k in ("corp", "iot", "quarantine", "byod", "ap_mgmt")]

    def lag(usage, idx):
        return {"usage": usage, "aggregated": True, "ae_idx": idx, "ae_disable_lacp": False,
                "no_local_overwrite": True, "critical": True}

    def port(usage):
        return {"usage": usage, "no_local_overwrite": True}

    core = {p["core_uplink"]: {**lag("wired-uplink", p["core_uplink_ae"]), "description": "to SRX"}}
    for ports, idx in p["core_downlinks"]:
        core[ports] = {**lag("wired-uplink", idx), "description": "to EX4100 edge"}
    if p["core_ap"]:
        core[p["core_ap"]] = port("wired-ap")
    core[p["core_nac"]] = port("wired-nac")
    edge = {p["edge_uplink"]: {**lag("wired-uplink", p["edge_uplink_ae"]), "description": "to EX4000 core"}}
    if p["edge_ap"]:
        edge[p["edge_ap"]] = port("wired-ap")
    edge[p["edge_nac"]] = port("wired-nac")
    mgmt = {"type": "dhcp", "network": "default"}
    # Keep the out-of-band port (me0) on DHCP. Without this Mist removes me0's config, and a
    # switch managed out of band (e.g. on a lab network) drops off the cloud.
    oob = {"type": "dhcp", "use_mgmt_vrf": False}
    return {
        "name": p["sw_template"],
        "networks": {n[k]["name"]: {"vlan_id": str(n[k]["vlan"]), "subnet": n[k]["subnet"]}
                     for k in NET_KEYS if k != "manage"},
        "port_usages": {
            "wired-uplink": {"mode": "trunk", "port_network": "default", "networks": tagged,
                             "all_networks": False, "stp_edge": False,
                             "description": f"uplink: {n['manage']['name']} untagged + all VLANs"},
            "wired-ap": {"mode": "trunk", "port_network": "default", "networks": tagged,
                         "all_networks": False, "stp_edge": True, "poe_disabled": False,
                         "description": f"AP: {n['manage']['name']} untagged, SSID VLANs tagged"},
            "wired-nac": {"mode": "access", "port_network": n["corp"]["name"], "port_auth": "dot1x",
                          "enable_mac_auth": True,
                          # Junos only takes RADIUS Egress-VLANs (the AP trunk) on a single-supplicant port
                          "allow_multiple_supplicants": not p["ap_trunk"],
                          "dynamic_vlan_networks": nac_vlans,
                          "guest_network": n["quarantine"]["name"],
                          "server_reject_network": n["quarantine"]["name"],
                          "server_fail_network": n["quarantine"]["name"],
                          "reauth_interval": p["reauth"], "stp_edge": True,
                          "description": "802.1X + MAB on Mist Access Assurance"},
        },
        "mist_nac": {"enabled": True},
        "additional_config_cmds": [],  # this template carries no extra CLI (clears any left by older builds)
        "switch_matching": {"enable": True, "rules": [
            {"name": "EX4000-VC-Core", "match_role": p["core_role"], "port_config": core, "ip_config": mgmt, "oob_ip_config": oob},
            {"name": "EX4100-Edge", "match_role": p["edge_role"], "port_config": edge, "ip_config": mgmt, "oob_ip_config": oob},
        ]},
    }


def step_switch(mist, p, dry):
    return ensure(mist, "networktemplates", p["sw_template"], switch_body(p), dry,
                  f"roles {p['core_role']} / {p['edge_role']}; Mist NAC on wired ports")


def step_nac(mist, p, dry):
    n = p["nets"]
    tags = {}
    for key, net in (("tag_corp", "corp"), ("tag_iot", "iot"), ("tag_quar", "quarantine")):
        vlan = str(n[net]["vlan"])
        tags[key] = ensure(mist, "nactags", p[key], {"name": p[key], "type": "vlan", "vlan": vlan}, dry,
                           f"returns VLAN {vlan} ({n[net]['name']})")
    order, grp = p["first_order"] + (2 if p["ap_trunk"] else 0), p["rule_group"]  # AP rules go first
    step_ap_rule(mist, p, dry)
    ensure(mist, "nacrules", p["rule_corp"],
           {"name": p["rule_corp"], "action": "allow", "enabled": True, "order": order, "groupName": grp,
            "matching": {"auth_type": "eap-tls", "port_types": ["wired"]}, "apply_tags": [tags["tag_corp"]["id"]]},
           dry, f"wired certificate users -> {n['corp']['name']}")
    if p["iot_macs"]:
        mac_tag = ensure(mist, "nactags", p["tag_iot_macs"],
                         {"name": p["tag_iot_macs"], "type": "match", "match": "client_mac", "values": p["iot_macs"]},
                         dry, f"{len(p['iot_macs'])} MAC(s)")
        ensure(mist, "nacrules", p["rule_iot"],
               {"name": p["rule_iot"], "action": "allow", "enabled": True, "order": order + 1, "groupName": grp,
                "matching": {"auth_type": "mab", "port_types": ["wired"], "nactags": [mac_tag["id"]]},
                "apply_tags": [tags["tag_iot"]["id"]]},
               dry, f"known IOT MACs -> {n['iot']['name']}")
    else:
        log("skipped", "auth policy rule", p["rule_iot"], "no [nac] iot_macs")
    ensure(mist, "nacrules", p["rule_quar"],
           {"name": p["rule_quar"], "action": "allow", "enabled": True, "order": order + 2, "groupName": grp,
            "matching": {"port_types": ["wired"]}, "apply_tags": [tags["tag_quar"]["id"]]},
           dry, f"every other wired client -> {n['quarantine']['name']}")
    step_marvis(mist, p, dry)


def ap_issuer(mist):
    """Mist APs authenticate with a device certificate from the org's own device CA."""
    return f"/C=US/O=Mist/OU=OrgCA/CN={mist.org_id}"


def step_ap_rule(mist, p, dry):
    """Mist APs on a NAC port: EAP-TLS with the org's AP device certificate -> RADIUS Egress-VLAN-Name
    for every network ([nac] ap_native untagged, the SSID networks tagged), so the port carries the
    AP trunk for this session. Junos needs the port in single-supplicant mode for that (see wired-nac).
    Must sit above the wired EAP-TLS rule, which would otherwise put the AP on Corp."""
    if not p["ap_trunk"]:
        log("skipped", "auth policy rule", p["rule_ap"], "[nac] ap_trunk = false")
        return
    cert = ensure(mist, "nactags", p["tag_ap_cert"],
                  {"name": p["tag_ap_cert"], "type": "match", "match": "cert_issuer", "values": [ap_issuer(mist)]},
                  dry, "certificate issued by the org's Mist device CA (OrgCA)")
    n = p["nets"]
    trunk = [k for k in NET_KEYS if k not in ("manage", "ap_mgmt")]
    native = p["ap_native"]
    vlans = ["2" + ("default" if native == "manage" else n[native]["name"])] + ["1" + n[k]["name"] for k in trunk]
    port = ensure(mist, "nactags", p["tag_ap_port"],
                  {"name": p["tag_ap_port"], "type": "egress_vlan_names", "egress_vlan_names": vlans},
                  dry, f"Egress-VLAN-Name: {n[native]['name']} untagged, "
                       + ", ".join(n[k]["name"] for k in trunk) + " tagged")
    rule_above(mist, p, p["rule_ap"], p["rule_corp"], p["first_order"], dry,
               {"name": p["rule_ap"], "action": "allow", "enabled": True, "groupName": p["rule_group"],
                "matching": {"auth_type": "eap-tls", "port_types": ["wired"], "nactags": [cert["id"]]},
                "apply_tags": [port["id"]]},
               "Mist AP certificate -> port becomes the AP trunk")
    # Before the AP sends 802.1X, MAB answers first. Without this the AP's first DHCP lease is in
    # Quarantine (DNS only) and it never reaches the cloud. So a MAC from a Mist prefix gets
    # AP_Mgmt: the Mist cloud, DNS and NTP only, so a spoofed AP MAC gains nothing useful.
    if not p["ap_mac_prefixes"]:
        log("skipped", "auth policy rule", p["rule_ap_mab"], "no [nac] ap_mac_prefixes")
        return
    macs = ensure(mist, "nactags", p["tag_ap_mac"],
                  {"name": p["tag_ap_mac"], "type": "match", "match": "client_mac", "values": p["ap_mac_prefixes"]},
                  dry, "Mist AP MAC prefixes: " + ", ".join(p["ap_mac_prefixes"]))
    aq = n["ap_mgmt"]
    mgmt = ensure(mist, "nactags", p["tag_ap_mgmt"],
                  {"name": p["tag_ap_mgmt"], "type": "vlan", "vlan": str(aq["vlan"])},
                  dry, f"returns VLAN {aq['vlan']} ({aq['name']})")
    rule_above(mist, p, p["rule_ap_mab"], p["rule_corp"], p["first_order"] + 1, dry,
               {"name": p["rule_ap_mab"], "action": "allow", "enabled": True, "groupName": p["rule_group"],
                "matching": {"auth_type": "mab", "port_types": ["wired"], "nactags": [macs["id"]]},
                "apply_tags": [mgmt["id"]]},
               f"Mist AP MAC before 802.1X -> {aq['name']} (Mist cloud + DNS only)")


def rule_above(mist, p, name, anchor, order, dry, body, explain):
    """Create rule `name` just above rule `anchor` (moving this script's rules below it down one),
    or at `order` in a fresh build. An existing rule keeps its place."""
    have = mist.find("nacrules", anchor)
    if have and not mist.find("nacrules", name):
        order = have.get("order", order)
        for r in sorted(mist.list("nacrules"), key=lambda r: -(r.get("order") or 0)):
            if (r.get("order") or 0) >= order and STATE.owns("nacrules", r["id"]):
                if dry:
                    log("would update", "auth policy rule", r["name"], f"order {r['order']} -> {r['order'] + 1}")
                else:
                    mist.update("nacrules", r["id"], {"order": r["order"] + 1})
                    log("updated", "auth policy rule", r["name"], f"order {r['order']} -> {r['order'] + 1}")
    return ensure(mist, "nacrules", name, {**body, "order": order}, dry, explain)


def step_marvis(mist, p, dry):
    """Marvis Minis test the RADIUS service as a fixed user (device-auth on a 'vty' port). With no
    rule they hit the implicit deny and show as failed authentications; this rule catches them in
    their own policy group."""
    if not p["marvis_user"]:
        log("skipped", "auth policy rule", p["marvis_rule"], "no [nac] marvis_user")
        return
    tag = ensure(mist, "nactags", p["marvis_tag"],
                 {"name": p["marvis_tag"], "type": "match", "match": "user_name", "values": [p["marvis_user"]]},
                 dry, f"user name {p['marvis_user']}")
    ensure(mist, "nacrules", p["marvis_rule"],
           {"name": p["marvis_rule"], "action": p["marvis_action"], "enabled": True, "dry_run": False,
            "order": p["first_order"] + 5, "groupName": p["marvis_group"],
            "matching": {"nactags": [tag["id"]]}, "apply_tags": []},
           dry, f"Marvis Minis test user -> {p['marvis_action']}, group '{p['marvis_group']}'")


def step_ap_profile(mist, p, dry):
    """AP device profile that turns on the 802.1X supplicant on the AP's uplink (eth0), so APs
    authenticate with their device certificate and the AP rule gives their port the trunk."""
    return ensure(mist, "deviceprofiles", p["ap_profile"],
                  {"name": p["ap_profile"], "type": "ap", "uplink_port_config": {"dot1x": True}},
                  dry, "802.1X supplicant on the AP uplink")


def step_assign_profile(mist, site, prof, dry):
    """Give every AP at the site the profile; the snapshot keeps each AP's previous profile."""
    aps = mist.req("GET", f"{mist.base}/sites/{site['id']}/devices?type=ap") if site.get("id") != DRY else []
    todo = [a for a in aps if a.get("deviceprofile_id") != prof["id"]]
    for a in aps:
        if a not in todo:
            log("unchanged", "AP device profile", a.get("name") or a["mac"], prof["name"])
    if not todo:
        return
    if dry:
        for a in todo:
            log("would assign", "AP device profile", a.get("name") or a["mac"], prof["name"])
        return
    prev = STATE.data.setdefault("ap_profiles", {})
    for a in todo:
        prev.setdefault(a["mac"], a.get("deviceprofile_id"))
    STATE.save()
    mist.req("POST", f"{mist.org}/deviceprofiles/{prof['id']}/assign", {"macs": [a["mac"] for a in todo]})
    for a in todo:
        log("assigned", "AP device profile", a.get("name") or a["mac"], prof["name"])


def step_assign(mist, site, gw, sw, dry):
    want = {"gatewaytemplate_id": gw["id"], "networktemplate_id": sw["id"]}
    if all(site.get(k) == v for k, v in want.items()):
        log("unchanged", "site templates", site["name"])
        return
    if dry:
        log("would set", "site templates", site["name"], "SRX + EX templates")
        return
    mist.req("PUT", f"{mist.base}/sites/{site['id']}", want)
    log("assigned", "site templates", site["name"], "SRX + EX templates")


# --------------------------------------------------------------------------- report
STAGES = [  # (state kind, stage title, explanation) - also used to rebuild the report from the snapshot
    ("networks", "Networks", "Six org networks. The SRX uses them as zones; Manage_Net is untagged on every trunk."),
    ("services", "Applications", "Destinations the SRX policy refers to: demo subnets, private ranges, DNS, and the Mist cloud for APs."),
    ("gatewaytemplates", "SRX gateway template",
     "Standalone template: WAN, LAG to the core, a gateway + DHCP scope per network, zone policy."),
    ("networktemplates", "EX switch template",
     "VLANs, port profiles (uplink, NAC) and role rules for the EX4000 VC and EX4100 edges."),
    ("nac", "Wired Access Assurance policy",
     "NAC labels returning VLANs, and wired-only rules - separate from the Entra builder's wireless rules."),
    ("deviceprofiles", "AP device profile",
     "Turns on the 802.1X supplicant on each AP's uplink, so the AP rule can give it its trunk."),
    ("site", "Assign to the site", "Both templates to the site, and the AP device profile to its APs."),
]


def save_history():
    """Keep every change a build made (not 'exists'/'unchanged'), so a re-run's report still
    shows the original build."""
    if STATE.dry or not STATE.exists:
        return
    hist = STATE.data.setdefault("history", [])
    for st in RUN.stages:
        if st["title"] == "Connect":
            continue
        h = next((x for x in hist if x["title"] == st["title"]), None)
        if h is None:
            h = {"title": st["title"], "explain": st["explain"], "events": []}
            hist.append(h)
        for ev in st["events"]:
            if ev[0] not in ("exists", "unchanged", "skipped", "note") and list(ev) not in h["events"]:
                h["events"].append(list(ev))
    STATE.save()


def created_detail(p, kind, name):
    """What step_* would have logged as the reason, for objects built before history was kept."""
    n = p["nets"]
    for v in n.values():
        if kind == "networks" and name == v["name"]:
            return f"{v['subnet']}, " + (f"VLAN {v['vlan']}" if v["vlan"] else "untagged")
    return {
        p["app_lan"]: "the demo subnets - Corp's route to the other networks",
        p["app_private"]: "RFC 1918 - blocked for internet-only networks",
        p["app_dns"]: "DNS only - all that Quarantine may reach",
        p["gw_template"]: f"standalone; WAN {p['wan_port']}, ae{p['ae_idx']} {p['lan_ports']} to the core",
        p["sw_template"]: f"roles {p['core_role']} / {p['edge_role']}; Mist NAC on wired ports",
        p["tag_corp"]: f"returns VLAN {n['corp']['vlan']} ({n['corp']['name']})",
        p["tag_iot"]: f"returns VLAN {n['iot']['vlan']} ({n['iot']['name']})",
        p["tag_quar"]: f"returns VLAN {n['quarantine']['vlan']} ({n['quarantine']['name']})",
        p["tag_iot_macs"]: f"{len(p['iot_macs'])} MAC(s)",
        p["rule_corp"]: f"wired certificate users -> {n['corp']['name']}",
        p["rule_iot"]: f"known IOT MACs -> {n['iot']['name']}",
        p["rule_quar"]: f"every other wired client -> {n['quarantine']['name']}",
        p["tag_ap_cert"]: "certificate issued by the org's Mist device CA (OrgCA)",
        p["tag_ap_port"]: f"Egress-VLAN-Name: {n[p['ap_native']]['name']} untagged, the SSID networks tagged",
        p["rule_ap"]: "Mist AP certificate -> port becomes the AP trunk",
        p["tag_ap_mac"]: "Mist AP MAC prefixes",
        p["tag_ap_mgmt"]: f"returns VLAN {n['ap_mgmt']['vlan']} ({n['ap_mgmt']['name']})",
        p["rule_ap_mab"]: f"Mist AP MAC before 802.1X -> {n['ap_mgmt']['name']}",
        p["ap_profile"] if kind == "deviceprofiles" else None: "802.1X supplicant on the AP uplink",
        p["app_mist"]: "the Mist cloud hosts an AP needs (TCP 443)",
        p["app_ap_dns"]: "DNS to " + ", ".join(p["ap_dns"]) + " only",
        p["app_ap_ntp"]: "NTP (UDP 123) to " + ", ".join(p["ap_ntp"] or ["-"]),
        p["marvis_tag"] if kind == "nactags" else None: f"user name {p['marvis_user']}",
        p["marvis_rule"] if kind == "nacrules" else None: f"Marvis Minis test user -> {p['marvis_action']}",
    }.get(name, "")


def device_stats(mist, site_id):
    """Switch + gateway stats for the site. type=all has been seen to return a passing 400,
    so fall back to one call per type."""
    try:
        return mist.req("GET", f"{mist.base}/sites/{site_id}/stats/devices?type=all")
    except BuildError:
        return [d for t in ("switch", "gateway") for d in mist.req("GET", f"{mist.base}/sites/{site_id}/stats/devices?type={t}")]


def report_stages(p, site_assigned, site_name):
    """What this script owns now, grouped into the build's stages (objects later deleted or
    renamed drop out). The detail comes from the build history where it has one."""
    created = (STATE.data or {}).get("created", [])
    seen = {}
    for h in (STATE.data or {}).get("history", []):
        for e in h["events"]:
            if e[0] == "created":
                seen[(e[1], e[2])] = e[3]
    out = []
    for kind, title, explain in STAGES:
        kinds = ("nactags", "nacrules") if kind == "nac" else (kind,)
        ev = [("created", KIND[c["kind"]], c["name"],
               created_detail(p, c["kind"], c["name"]) or seen.get((KIND[c["kind"]], c["name"]), ""))
              for c in created if c["kind"] in kinds]
        if kind == "site" and site_assigned:
            ev = [("assigned", "site templates", site_name, "SRX + EX templates")]
            n_aps = len((STATE.data or {}).get("ap_profiles", {}))
            if n_aps:
                ev.append(("assigned", "AP device profile", p["ap_profile"], f"{n_aps} AP(s) at the site"))
        out.append({"title": title, "explain": explain, "events": ev})
    return out


def live_nac_rules(mist, p):
    """The org's whole auth policy as Mist evaluates it: (order, group, rule, matches, result, built by)."""
    tags = {t["id"]: t for t in mist.list("nactags")}

    def tag_text(tid):
        t = tags.get(tid, {})
        if t.get("type") == "match":
            label = {"idp_role": "Entra group", "user_name": "user name", "client_mac": "MAC"}.get(t.get("match"), t.get("match"))
            vals = t.get("values") or []
            return f"{label} {', '.join(vals[:3])}" + (f" (+{len(vals) - 3})" if len(vals) > 3 else "")
        if t.get("type") == "vlan":
            return f"VLAN {t.get('vlan')}"
        if t.get("type") == "egress_vlan_names":
            v = t.get("egress_vlan_names") or []
            return ("trunk: " + ", ".join(x[1:] for x in v if x.startswith("2")) + " untagged; "
                    + ", ".join(x[1:] for x in v if x.startswith("1")) + " tagged")
        if t.get("type") == "radius_group":
            return f"Filter-Id {t.get('radius_group')}"
        return t.get("name", tid)

    ours = {p["rule_corp"], p["rule_iot"], p["rule_quar"], p["marvis_rule"], p["rule_ap"], p["rule_ap_mab"]}
    rows = []
    for r in sorted(mist.list("nacrules"), key=lambda r: r.get("order", 0)):
        m = r.get("matching") or {}
        match = [{"eap-tls": "EAP-TLS certificate", "mab": "MAB", "device-auth": "device login"}.get(m["auth_type"], m["auth_type"])
                 ] if m.get("auth_type") else []
        match += [f"{'/'.join(m['port_types'])} port"] if m.get("port_types") else []
        match += [tag_text(t) for t in m.get("nactags") or []]
        result = r.get("action", "").capitalize()
        if r.get("apply_tags"):
            result += ", " + ", ".join(tag_text(t) for t in r["apply_tags"])
        if not r.get("enabled", True):
            result += " (disabled)"
        rows.append((r.get("order", ""), r.get("groupName") or "", r["name"], " + ".join(match) or "anything",
                     result, "this script" if r["name"] in ours else "Entra demo"))
    return rows


def write_report(mist, p, site, dry):
    try:
        import wired_report
    except ImportError as e:
        log("skipped", "Word report", "python-docx not installed", str(e))
        return None
    n = p["nets"]
    org = mist.req("GET", mist.org)
    site = mist.req("GET", f"{mist.base}/sites/{site['id']}") if site.get("id") != DRY else site
    gw_obj, sw_obj = mist.find("gatewaytemplates", p["gw_template"]), mist.find("networktemplates", p["sw_template"])
    assigned = bool(gw_obj and sw_obj and site.get("gatewaytemplate_id") == gw_obj["id"]
                    and site.get("networktemplate_id") == sw_obj["id"])
    devices = []
    stats = {d["mac"]: d for d in device_stats(mist, site["id"])} if site.get("id") != DRY else {}
    for dv in (mist.req("GET", f"{mist.base}/sites/{site['id']}/devices?type=all") if site.get("id") != DRY else []):
        if dv["type"] not in ("gateway", "switch"):
            continue
        st = stats.get(dv["mac"], {})
        members = [m["mac"] for m in (dv.get("virtual_chassis") or {}).get("members", [])]
        devices.append({"name": dv.get("name") or dv["mac"], "model": dv.get("model", ""),
                        "mac": dv["mac"] + (f"\n(VC: {', '.join(members)})" if members else ""),
                        "role": dv.get("role"), "status": st.get("status", ""), "ip": st.get("ip")})
    devices.sort(key=lambda d: (d["model"][:3] != "SRX", d["name"]))
    by_vlan = {v["vlan"]: v["name"] for v in n.values() if v["vlan"]}
    wireless = []
    for w in sorted(mist.list("wlans"), key=lambda w: w["ssid"]):
        v = w.get("vlan_id") if w.get("vlan_enabled") else None
        wireless.append((f"SSID {w['ssid']}", v or "untagged", by_vlan.get(int(v)) if v else n["manage"]["name"],
                         "OK" if v and int(v) in by_vlan else "lands on the management network"))
    for pp in sorted(mist.list("pskportals"), key=lambda x: x["name"]):
        v = pp.get("vlan_id")
        wireless.append((f"PSK portal {pp['name']}", v or "SSID's VLAN", by_vlan.get(int(v), "") if v else "",
                         "OK" if v and int(v) in by_vlan else ""))
    nac_rules = live_nac_rules(mist, p)
    ctx = {"org_name": org["name"], "org_id": mist.org_id, "cloud": mist.cloud,
           "site": {"name": site["name"], "address": site.get("address")}, "finished": datetime.now(),
           "plan": p, "gateway": gateway_body(p), "switch": switch_body(p), "devices": devices,
           "ap_cloud_hosts": ap_cloud_hosts(mist, p),
           "nac_rules": nac_rules, "wireless": wireless, "assigned": assigned,
           "stages": report_stages(p, assigned, site["name"])}
    base = os.path.splitext(output_setting(CFG, "report", "Mist_AA_Wired_Report.docx"))[0]
    path = os.path.join(RUN_DIR, f"{os.path.basename(base)}_{RUN_TS:%Y%m%d-%H%M%S}.docx")
    return wired_report.write_report(path, ctx)


# --------------------------------------------------------------------------- build / teardown
CFG = None


def build(cfg, ini_path, mist, p, args):
    global RUN
    dry = args.dry_run
    RUN = Run(8 if args.assign else 7, pause=args.pause)
    RUN.stage("Connect", "Check the org and the Entra builder's ini, and save a snapshot before any change.")
    me = mist.req("GET", f"{mist.base}/self")
    org = mist.req("GET", mist.org)
    log("set", "Mist org", org["name"], f"{mist.cloud}, key '{me.get('name', '?')}'")
    site = find_site(mist, p)
    log("set", "demo site", site["name"])
    notes = entra_link(cfg, ini_path, mist, p)
    if STATE.exists:
        if STATE.data["snapshot"]["org_id"] != mist.org_id:
            raise BuildError(f"snapshot {STATE.path} is for another org - tear that down first")
        log("exists", "snapshot", os.path.basename(STATE.path), "kept from the first build")
    elif dry:
        log("would save", "snapshot", os.path.basename(STATE.path))
    else:
        STATE.start({"taken": datetime.now(timezone.utc).isoformat(), "org_id": mist.org_id, "cloud": mist.cloud,
                     "site": {"id": site["id"], "name": site["name"],
                              "gatewaytemplate_id": site.get("gatewaytemplate_id"),
                              "networktemplate_id": site.get("networktemplate_id")}})
        log("set", "snapshot", os.path.basename(STATE.path), "used by --teardown")

    RUN.stage("Networks", "Six org networks. The SRX uses them as zones; Manage_Net is untagged on every trunk.")
    step_networks(mist, p, dry)
    RUN.stage("Applications", "Destinations the SRX policy refers to: demo subnets, private ranges, DNS, and the Mist cloud for APs.")
    step_apps(mist, p, dry)
    RUN.stage("SRX gateway template",
              "Standalone template: WAN, LAG to the core, a gateway + DHCP scope per network, zone policy.")
    gw = step_gateway(mist, p, dry)
    RUN.stage("EX switch template",
              "VLANs, port profiles (uplink, NAC) and role rules for the EX4000 VC and EX4100 edges.")
    sw = step_switch(mist, p, dry)
    RUN.stage("Wired Access Assurance policy",
              "NAC labels returning VLANs, and wired-only rules - separate from the Entra builder's wireless rules.")
    step_nac(mist, p, dry)
    RUN.stage("AP device profile", "Turns on the 802.1X supplicant on each AP's uplink, so the AP rule can give it its trunk.")
    prof = step_ap_profile(mist, p, dry)
    if args.assign:
        RUN.stage("Assign to the site", "Both templates to the site, and the AP device profile to its APs.")
        if not dry and site.get("gatewaytemplate_id") not in (None, gw["id"]) and \
                site["gatewaytemplate_id"] != STATE.data["snapshot"]["site"].get("gatewaytemplate_id"):
            raise BuildError("the site's gateway template was changed by someone else since the snapshot")
        step_assign(mist, site, gw, sw, dry)
        step_assign_profile(mist, site, prof, dry)
    RUN.end()
    save_history()
    report = write_report(mist, p, site, dry)
    print(_c("1;32", f"\n{'Dry run complete - nothing changed.' if dry else 'Build complete.'}"))
    if report:
        print(f"Report: {report}")
    print("Devices: give the EX4000 VC role '" + p["core_role"] + "' and each EX4100 role '" + p["edge_role"]
          + "', then assign them and the SRX to the site.")


def teardown(cfg, mist, args):
    global RUN
    if not STATE.exists:
        raise BuildError(f"no snapshot {STATE.path} - nothing was built with this ini, or it was already torn down")
    snap = STATE.data["snapshot"]
    if snap["org_id"] != mist.org_id:
        raise BuildError(f"snapshot is for org {snap['org_id']}, ini points at {mist.org_id}")
    created = STATE.data["created"]
    ours = {c["id"] for c in created}
    print(_c("1", f"\nTeardown removes only what this script built ({snap['taken'][:19].replace('T', ' ')} UTC):"))
    for c in reversed(created):
        print(f"   - delete {KIND.get(c['kind'], c['kind'])}: {c['name']}")
    print(f"   - put back site '{snap['site']['name']}' gateway/switch template (only if still ours)")
    if STATE.data.get("ap_profiles"):
        print(f"   - put back the device profile of {len(STATE.data['ap_profiles'])} AP(s) (only if still ours)")
    print("   The Entra builder's SSIDs, NAC rules, portals and site details are left alone.")
    if not args.yes and input("\nType 'teardown' to continue: ").strip() != "teardown":
        print("Cancelled - nothing changed.")
        return
    RUN = Run(2, pause=args.pause)
    RUN.stage("Restore the site", "Unassign our templates; the site name/address belong to the Entra builder.")
    site = mist.req("GET", f"{mist.base}/sites/{snap['site']['id']}", ok404=True)
    if site:
        back = {k: snap["site"][k] for k in ("gatewaytemplate_id", "networktemplate_id")
                if site.get(k) in ours and site.get(k) != snap["site"][k]}
        if back:
            mist.req("PUT", f"{mist.base}/sites/{site['id']}", back)
            log("restored", "site templates", site["name"], ", ".join(back))
        else:
            log("unchanged", "site templates", site["name"], "not ours")
    else:
        log("note", "site", snap["site"]["name"], "gone - nothing to restore")
    prof_ids = {c["id"] for c in created if c["kind"] == "deviceprofiles"}
    prev = (STATE.data or {}).get("ap_profiles", {})
    if prev and site:
        now = {a["mac"]: a for a in mist.req("GET", f"{mist.base}/sites/{site['id']}/devices?type=ap")}
        for mac, old in prev.items():
            a = now.get(mac)
            if not a or a.get("deviceprofile_id") not in prof_ids:
                continue  # gone, or moved to another profile since: leave it
            mist.req("POST", f"{mist.org}/deviceprofiles/{a['deviceprofile_id']}/unassign", {"macs": [mac]})
            if old:
                mist.req("POST", f"{mist.org}/deviceprofiles/{old}/assign", {"macs": [mac]})
            log("restored", "AP device profile", a.get("name") or mac, "previous profile" if old else "none")
    RUN.stage("Delete what was built", "Rules before labels, templates before the networks and apps they use.")
    rank = {"deviceprofiles": 0, "nacrules": 1, "nactags": 2, "networktemplates": 3, "gatewaytemplates": 4,
            "services": 5, "networks": 6}
    for c in sorted(reversed(created), key=lambda c: rank.get(c["kind"], 9)):
        mist.delete(c["kind"], c["id"])
        log("deleted", KIND.get(c["kind"], c["kind"]), c["name"])
    RUN.end()
    print(_c("1;32", f"\nTeardown complete. Snapshot archived: {STATE.finish()}"))


def main():
    global STATE, CFG
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ini", default=DEFAULT_INI)
    ap.add_argument("--dry-run", action="store_true", help="read only; show what would be built")
    ap.add_argument("--pause", action="store_true", help="wait for Enter between steps (live demo)")
    ap.add_argument("--teardown", action="store_true", help="undo this script's build using its snapshot")
    ap.add_argument("--yes", action="store_true", help="teardown without the confirmation prompt")
    ap.add_argument("--report", action="store_true", help="read only: write the Word report of what is built now")
    scope = ap.add_mutually_exclusive_group()
    scope.add_argument("--assign-site", action="store_true", help="build and assign both templates to the site")
    scope.add_argument("--templates-only", action="store_true", help="build the templates; leave the site alone")
    args = ap.parse_args()
    try:
        CFG = cfg = load_config(args.ini)
        p = plan(cfg)  # fail fast on bad values / long names
        mode = "teardown" if args.teardown else "report" if args.report else "dry-run" if args.dry_run else "build"
        print(_c("2", f"Audit log: {start_audit_log(cfg, args.ini, mode, sys.argv)}"))
        if not (args.teardown or args.report):
            args.assign = choose_scope(args, p)
        STATE = State(os.path.splitext(os.path.abspath(args.ini))[0] + ".state.json", dry=args.dry_run)
        cloud, token = mist_credentials(cfg)
        mist = Mist(build_session(cfg), cloud, token, cfg["mist"].get("org_id", "").strip() or None)
        if args.report:
            print(f"Report: {write_report(mist, p, find_site(mist, p), True)}")
        elif args.teardown:
            teardown(cfg, mist, args)
        else:
            build(cfg, args.ini, mist, p, args)
    except BuildError as e:
        RUN.end() if RUN.cur else None
        print(_c("1;31", f"\nERROR: {e}"), file=sys.stderr)
        print("Fix it and re-run: finished steps are detected and skipped, and --teardown still "
              "undoes whatever was built.", file=sys.stderr)
        sys.exit(1)
    except requests.exceptions.SSLError:
        print(_c("1;31", "\nERROR: SSL error - set [network] ca_bundle (Zscaler/proxy)"), file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)


def choose_scope(args, p):
    n = p["nets"]
    print(_c("1", "\nAbout to build:"))
    for line in [
        "Networks: " + ", ".join(f"{n[k]['name']} {n[k]['subnet']}" + (f" v{n[k]['vlan']}" if n[k]["vlan"] else "")
                                 for k in NET_KEYS),
        f"SRX: '{p['gw_template']}' (standalone, WAN {p['wan_port']}, ae{p['ae_idx']} {p['lan_ports']})",
        f"EX: '{p['sw_template']}' (roles {p['core_role']}, {p['edge_role']}; Mist NAC on wired ports)",
        f"Wired NAC: EAP-TLS -> {n['corp']['name']}, "
        + (f"{len(p['iot_macs'])} IOT MAC(s) -> {n['iot']['name']}, " if p["iot_macs"] else "")
        + f"others -> {n['quarantine']['name']} (group '{p['rule_group']}')"
        + (f"; Marvis Minis -> {p['marvis_action']} (group '{p['marvis_group']}')" if p["marvis_user"] else ""),
    ] + ([f"Mist APs: MAB -> {n['ap_mgmt']['name']}, device certificate -> AP trunk "
          f"({n[p['ap_native']]['name']} untagged); AP profile '{p['ap_profile']}' (802.1X supplicant)"]
         if p["ap_trunk"] else []):
        print(f"   • {line}")
    if args.assign_site or args.templates_only:
        print(f"\n   {'Assigning to the site' if args.assign_site else 'Templates only'} (from the command line)\n")
        return args.assign_site
    if not sys.stdin.isatty():
        raise BuildError("no terminal to ask on - pass --assign-site or --templates-only")
    print("\n   1  Templates, and assign them (and the AP profile) to the demo site")
    print("   2  Templates only  (leave the site as it is)")
    while True:
        a = input("\nWhat should I build? [1/2, Enter = 1, q = quit]: ").strip().lower()
        if a in ("", "1"):
            return True
        if a == "2":
            return False
        if a in ("q", "quit"):
            raise KeyboardInterrupt


if __name__ == "__main__":
    main()
