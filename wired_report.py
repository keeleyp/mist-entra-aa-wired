"""Word (.docx) report of the Mist AA Wired build: SRX (WAN) + EX (LAN) for the Entra demo.

Styled to match the Entra Access Assurance demo report (mist-entra-access-assurance/demo_report.py).
"""
import io

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor

ACCENT = "1F4E79"
FONT = "Calibri"
WIDTH = 174  # mm between the margins


# --------------------------------------------------------------------------- docx helpers
def _shade(cell, fill):
    tcpr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tcpr.append(shd)


def _fixed_width(t, widths_mm):
    """Fixed layout + explicit grid so every renderer honours the column widths."""
    t.autofit = False
    tblpr = t._tbl.tblPr
    tblw = tblpr.find(qn("w:tblW"))
    if tblw is None:
        tblw = OxmlElement("w:tblW")
        tblpr.append(tblw)
    tblw.set(qn("w:type"), "dxa")
    tblw.set(qn("w:w"), str(int(sum(widths_mm) * 56.7)))
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tblpr.append(layout)
    for col, w in zip(t._tbl.tblGrid.findall(qn("w:gridCol")), widths_mm):
        col.set(qn("w:w"), str(int(w * 56.7)))


def _table(doc, headers, rows, widths_mm):
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, h in enumerate(headers):
        c = t.rows[0].cells[i]
        c.text = ""
        r = c.paragraphs[0].add_run(h)
        r.bold = True
        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        _shade(c, ACCENT)
    for row in rows:
        cells = t.add_row().cells
        for i, v in enumerate(row):
            cells[i].text = "" if v is None else str(v)
    _fixed_width(t, widths_mm)
    for row in t.rows:
        for i, w in enumerate(widths_mm):
            row.cells[i].width = Mm(w)
            for p in row.cells[i].paragraphs:
                p.paragraph_format.space_after = Pt(0)
                for r in p.runs:
                    r.font.size = Pt(9)
    doc.add_paragraph()
    return t


def _setup(doc):
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Mm(210), Mm(297)
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(sec, side, Mm(18))
    normal = doc.styles["Normal"]
    normal.font.name = FONT
    normal.font.size = Pt(10.5)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
    for name, size in (("Title", 24), ("Heading 1", 15), ("Heading 2", 12)):
        st = doc.styles[name]
        st.font.name = FONT
        st.font.size = Pt(size)
        st.font.color.rgb = RGBColor.from_string(ACCENT)
        st.paragraph_format.space_before = Pt(12 if name != "Title" else 0)
        st.paragraph_format.space_after = Pt(6)
        st.paragraph_format.keep_with_next = True


# --------------------------------------------------------------------------- topology picture
def _topology_png(ctx):
    """Simple box-and-line drawing of WAN -> SRX -> EX4000 VC -> EX4100 edges -> APs/NAC."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    p = ctx["plan"]
    W, H = 1600, 1030
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)

    def font(size, bold=False):
        for name in (("Arial Bold.ttf", "DejaVuSans-Bold.ttf") if bold else ("Arial.ttf", "DejaVuSans.ttf")):
            for base in ("/System/Library/Fonts/Supplemental/", "/Library/Fonts/", "/usr/share/fonts/truetype/dejavu/", ""):
                try:
                    return ImageFont.truetype(base + name, size)
                except OSError:
                    pass
        return ImageFont.load_default()

    f_t, f_s, f_l = font(30, True), font(22), font(20)
    accent, grey, light = "#1F4E79", "#555555", "#DCE6F1"

    def box(cx, cy, w, h, title, sub=""):
        d.rounded_rectangle((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), 18, fill=light, outline=accent, width=4)
        d.text((cx, cy - (14 if sub else 0)), title, fill=accent, font=f_t, anchor="mm")
        if sub:
            d.text((cx, cy + 22), sub, fill=grey, font=f_s, anchor="mm")

    def line(a, b, label="", side=1, width=6):
        d.line((a, b), fill=accent, width=width)
        if label:
            mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
            d.text((mx + 14 * side, my), label, fill=grey, font=f_l, anchor="lm" if side > 0 else "rm")

    srx, vc = (800, 230), (800, 520)
    e1, e2 = (420, 800), (1180, 800)
    d.text((800, 50), "Internet / WAN", fill=grey, font=f_t, anchor="mm")
    line((800, 75), (800, 175), f"{p['wan_port']} (DHCP)")
    box(*srx, 420, 110, "SRX320", "Wired-SRX-Standalone")
    line((780, 285), (780, 455), "", width=6)
    line((820, 285), (820, 455), f"ae{p['ae_idx']}  {p['lan_ports']}  <->  {p['core_uplink']}")
    box(*vc, 520, 130, "EX4000 Virtual Chassis", f"role {p['core_role']}  ·  member 0 + 1")
    for (cx, cy), (ports, idx) in zip((e2, e1), p["core_downlinks"]):
        sx = vc[0] + (-150 if cx < vc[0] else 150)
        line((sx - 12, vc[1] + 65), (cx - 12, cy - 55))
        line((sx + 12, vc[1] + 65), (cx + 12, cy - 55))
        d.text(((sx + cx) / 2 + (-20 if cx < vc[0] else 20), (vc[1] + cy) / 2),
               f"ae{idx}: {ports}", fill=grey, font=f_l, anchor="rm" if cx < vc[0] else "lm")
    box(*e1, 420, 110, "EX4100-F edge", f"role {p['edge_role']}")
    box(*e2, 420, 110, "EX4100-F edge", f"role {p['edge_role']}")
    for cx, cy in (e1, e2):
        d.text((cx, cy + 90), f"APs: {p['edge_ap']}", fill=grey, font=f_l, anchor="mm")
        d.text((cx, cy + 120), f"802.1X/MAB: {p['edge_nac']}", fill=grey, font=f_l, anchor="mm")
    d.text((800, 1000), f"Every trunk: {p['nets']['manage']['name']} untagged + VLANs "
           + ", ".join(str(p['nets'][k]['vlan']) for k in ('corp', 'byod', 'iot', 'quarantine', 'ap_mgmt')) + " tagged",
           fill=accent, font=f_s, anchor="mm")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return buf


# --------------------------------------------------------------------------- report
POLICY_MEANING = {
    "Corp-to-LAN": "Corp may reach every demo network (the LAN path keeps it inside the SRX)",
    "Corp-to-Internet": "Corp may reach the internet",
    "Block-Private": "Private ranges beyond the WAN (e.g. the lab network) are blocked",
    "Internet-Only": "Internet access for management, BYoD and IOT",
    "Quarantine-DNS": "Quarantine may only make DNS lookups",
    "AP_Mgmt-Mist": "Mist APs may reach the Mist cloud, their DNS servers and NTP only",
}


def write_report(path, ctx):
    """ctx keys: org_name, org_id, cloud, site{name,address}, finished, plan (from plan()),
    gateway (gateway template body), switch (switch template body), devices[{...}] (optional),
    nac_rules[(order, group, rule, matches, result, built_by)], wireless[(what, vlan, network, status)] (optional),
    stages[{title, explain, events[(status, kind, name, extra)]}], assigned (bool)"""
    p, gw, sw = ctx["plan"], ctx["gateway"], ctx["switch"]
    n = p["nets"]
    keys = ("manage", "corp", "byod", "iot", "quarantine", "ap_mgmt")
    doc = Document()
    _setup(doc)

    doc.add_paragraph("Mist Wired: SRX WAN Edge + EX Campus LAN", style="Title")
    r = doc.add_paragraph().add_run(f"Build report  ·  {ctx['finished']:%d %B %Y, %H:%M}")
    r.italic = True
    doc.add_paragraph(
        "This document records what the build script configured in Juniper Mist for the wired half "
        "of the Access Assurance demo: six networks, a standalone SRX WAN Edge template that routes "
        "and firewalls them, an EX switch template for the EX4000 Virtual Chassis core and the "
        "EX4100 edge switches, and wired Access Assurance rules that place each wired client in the "
        "right VLAN, including Mist APs, which get their trunk from their device certificate. It sits alongside the Microsoft Entra ID / Access Assurance demo on the same "
        "organisation. Secrets are never written to this report.")

    doc.add_heading("Environment", level=1)
    _table(doc, ["Item", "Value"], [
        ("Mist organisation", f"{ctx['org_name']}  ({ctx['org_id']})"),
        ("Mist cloud", ctx["cloud"]),
        ("Site", f"{ctx['site']['name']}" + (f" — {ctx['site']['address']}" if ctx["site"].get("address") else "")),
        ("WAN Edge template", f"{p['gw_template']} (standalone)" + ("" if ctx["assigned"] else "  — not assigned to the site")),
        ("Switch template", p["sw_template"] + ("" if ctx["assigned"] else "  — not assigned to the site")),
        ("Wireless / identity", "Entra ID Access Assurance demo (mist-entra-access-assurance) on the same org"),
    ], [45, 129])

    doc.add_heading("Topology", level=1)
    png = _topology_png(ctx)
    if png:
        pp = doc.add_paragraph()
        pp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        pp.add_run().add_picture(png, width=Mm(WIDTH - 4))
    doc.add_paragraph(
        f"The SRX is the only router: it is the .1 gateway and DHCP server on every network. The "
        f"switches are Layer 2 and are managed in band on {n['manage']['name']} (VLAN 1, untagged) "
        "and out of band on their management ports. Each EX4100 is dual-homed to both Virtual "
        "Chassis members, so a member can fail without cutting the edge off.")

    doc.add_heading("Networks", level=1)
    _table(doc, ["Network", "Subnet", "VLAN", "SRX gateway", "DHCP pool", "Purpose"], [
        (n[k]["name"], n[k]["subnet"], n[k]["vlan"] or "untagged (1)", n[k]["gw"],
         f".{n[k]['start'].split('.')[-1]} – .{n[k]['end'].split('.')[-1]}", purpose)
        for k, purpose in zip(keys, ("Switch management", "Corporate users (certificate)",
                                     "Personal devices (PSK)", "Headless devices (MAB)",
                                     "Unknown / failed clients",
                                     "Mist APs: Mist cloud, DNS and NTP only"))
    ], [26, 30, 20, 24, 22, 52])
    doc.add_paragraph(f"DNS handed out and used by the SRX: {', '.join(p['dns'])}. "
                      f"Lease time {p['lease'] // 3600} hours. {n['ap_mgmt']['name']} hands out "
                      f"{', '.join(p['ap_dns'])} with a {p['ap_lease']}-second lease. "
                      + (f"It is also the APs' management network: 802.1X keeps it untagged on the AP trunk, "
                         f"so an AP keeps its address." if p["ap_native"] == "ap_mgmt" else
                         f"After 802.1X the AP moves to {n['manage']['name']} when that lease runs out."))

    doc.add_heading(f"WAN Edge template: {p['gw_template']}", level=1)
    doc.add_heading("Ports", level=2)
    rows = []
    for port, c in gw["port_config"].items():
        if c["usage"] == "wan":
            ipc = c["ip_config"]
            rows.append((port, "WAN", "DHCP" if ipc["type"] == "dhcp" else f"{ipc['ip']}{ipc['netmask']}",
                         "Source NAT to the WAN address"))
        else:
            rows.append((port, f"LAN, LAG ae{c['ae_idx']} (LACP)",
                         f"{c['port_network']} untagged; {', '.join(c['networks'])} tagged",
                         "To the EX4000 Virtual Chassis"))
    _table(doc, ["Port", "Use", "Addressing / networks", "Notes"], rows, [26, 38, 62, 48])
    doc.add_heading("Firewall policy (in order)", level=2)
    _table(doc, ["#", "Policy", "From", "To", "Action", "Meaning"], [
        (i, x["name"], ", ".join(x["tenants"]), ", ".join(x["services"]), x["action"].capitalize(),
         POLICY_MEANING.get(x["name"], ""))
        for i, x in enumerate(gw["service_policies"], 1)
    ], [8, 30, 34, 28, 14, 60])
    doc.add_paragraph("Anything not allowed above is denied: there is no route between BYoD, IOT, "
                      "Quarantine and the management network. Each network is its own security zone.")
    doc.add_heading("Applications", level=2)
    _table(doc, ["Application", "Matches"], [
        (p["app_lan"], ", ".join(n[k]["subnet"] for k in keys)),
        (p["app_private"], "10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16"),
        (p["app_dns"], "UDP + TCP 53 to any address"),
        (p["app_mist"], "TCP 443 to " + ", ".join(ctx.get("ap_cloud_hosts") or [])),
        (p["app_ap_dns"], "UDP + TCP 53 to " + ", ".join(p["ap_dns"])),
        (p["app_ap_ntp"], "UDP 123 to " + ", ".join(p["ap_ntp"] or ["-"])),
    ], [50, 124])

    doc.add_heading(f"Switch template: {p['sw_template']}", level=1)
    doc.add_heading("VLANs", level=2)
    _table(doc, ["VLAN", "ID"], [("default (= " + n["manage"]["name"] + ")", 1)]
           + [(name, v["vlan_id"]) for name, v in sw["networks"].items()], [60, 30])
    doc.add_heading("Port profiles", level=2)
    prof = sw["port_usages"]
    nac = prof["wired-nac"]
    _table(doc, ["Profile", "Mode", "Networks", "Notes"], [
        ("wired-uplink", "Trunk", f"{n['manage']['name']} untagged; {', '.join(prof['wired-uplink']['networks'])} tagged",
         "LACP LAGs between SRX, core and edges"),
        ("wired-ap", "Trunk", f"{n['manage']['name']} untagged; {', '.join(prof['wired-ap']['networks'])} tagged",
         "Fixed AP trunk, used only on ports listed in [switch] *_ap_ports; NAC ports give APs their trunk instead"),
        ("wired-nac", "Access", f"{nac['port_network']} by default; dynamic {', '.join(nac['dynamic_vlan_networks'])}",
         f"802.1X with MAB fallback on Mist Access Assurance; reject / RADIUS down -> "
         f"{nac['server_reject_network']}; re-auth {nac['reauth_interval']} s"
         + ("" if nac.get("allow_multiple_supplicants") else
            "; single supplicant, so a Mist AP can be given its trunk by RADIUS")),
    ], [26, 18, 60, 70])
    doc.add_heading("Ports by switch role", level=2)
    rows = []
    for rule in sw["switch_matching"]["rules"]:
        for ports, c in rule["port_config"].items():
            rows.append((f"{rule['name']}\n(role {rule['match_role']})", ports, c["usage"],
                         f"ae{c['ae_idx']}" if c.get("aggregated") else "", c.get("description", "")))
    _table(doc, ["Switch", "Ports", "Profile", "LAG", "Description"], rows, [38, 56, 26, 14, 40])
    doc.add_paragraph("Management: in band by DHCP on the default VLAN (irb.0), and out of band by "
                      "DHCP on the management port (me0). Mist Access Assurance is the RADIUS server "
                      "for every NAC port.")

    if ctx.get("devices"):
        doc.add_heading("Devices at the site", level=1)
        _table(doc, ["Device", "Model", "MAC", "Role", "Status", "Management IP"], [
            (dv["name"], dv["model"], dv["mac"], dv.get("role") or "", dv["status"], dv.get("ip") or "")
            for dv in ctx["devices"]
        ], [34, 28, 30, 22, 24, 36])

    doc.add_heading("Access Assurance auth policy", level=1)
    doc.add_paragraph("The whole organisation policy as Mist checks it, top to bottom, in its policy "
                      "groups. The wired rules only match wired ports, so they never affect the Wi-Fi "
                      "rules from the Entra demo. Marvis Minis test the RADIUS service as a fixed user; "
                      "their own rule keeps those tests out of the implicit deny.")
    _table(doc, ["#", "Group", "Rule", "Matches", "Result", "Built by"], ctx["nac_rules"], [8, 26, 36, 46, 34, 24])

    if ctx.get("wireless"):
        doc.add_heading("Wi-Fi on these networks", level=1)
        doc.add_paragraph("The Entra demo's SSIDs and PSK portals put their clients on these VLANs; "
                          "the AP ports carry them tagged.")
        _table(doc, ["SSID / portal", "VLAN", "Network", "Check"], ctx["wireless"], [60, 18, 40, 56])

    doc.add_heading("What was built, step by step", level=1)
    for i, st in enumerate(ctx["stages"], 2):  # step 1 is Connect, as on screen
        doc.add_heading(f"Step {i}. {st['title']}", level=2)
        doc.add_paragraph(st["explain"])
        rows = [(s.capitalize(), f"{k}: {nm}", ex) for s, k, nm, ex in st["events"]]
        if rows:
            _table(doc, ["Result", "Object", "Detail"], rows, [24, 82, 68])
        else:
            doc.add_paragraph("Nothing to do.")

    doc.add_heading("Notes", level=1)
    for line in (
        "Teardown (--teardown) removes only what this script created and puts back only the site's "
        "template assignments. It never touches the Entra demo's SSIDs, NAC rules, portals or the "
        "site name and address, and the Entra teardown never touches these objects.",
        "Mist only applies an SRX policy that has a path preference, even a deny; Block-Private uses "
        "the WAN path. Template, application and network names must not contain spaces or the Mist "
        "UI refuses to save them.",
        "After a factory reset, EX4100-F uplinks come back as Virtual Chassis ports: run "
        "'request virtual-chassis mode network-port reboot' on each edge before the LAGs can form.",
        "The SRX needs working DNS on its WAN DHCP lease to finish zero-touch provisioning.",
        "Wired certificates come from the Entra demo's certificate portal with access type "
        "wireless+wired; a client without one lands in Quarantine.",
    ):
        doc.add_paragraph(line, style="List Bullet")

    doc.save(path)
    return path
