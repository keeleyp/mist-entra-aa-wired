"""Build docs/README.pdf: the README plus simulated screenshots of the script.

The screenshots are drawn from example data (Contoso org, example names) in the same
colours and layout the script prints, so no real org, site or device appears.

    python3 docs/make_readme_pdf.py
"""
import os
import re

from PIL import Image, ImageDraw, ImageFont
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (Image as RLImage, KeepTogether, ListFlowable, ListItem, Paragraph,
                                Preformatted, SimpleDocTemplate, Spacer, Table, TableStyle)

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SHOTS = os.path.join(HERE, "screenshots")
MONO = "/System/Library/Fonts/Menlo.ttc"
SANS = "/System/Library/Fonts/Supplemental/Arial.ttf"
SANS_B = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
SANS_I = "/System/Library/Fonts/Supplemental/Arial Italic.ttf"
UNI = "/Library/Fonts/Arial Unicode.ttf"
ACCENT = colors.HexColor("#1F4E79")

# ----------------------------------------------------------------- terminal screenshots
TERM = {"bg": (30, 32, 36), "fg": (220, 220, 220), "dim": (130, 135, 140), "bold": (255, 255, 255),
        "cyan": (80, 200, 220), "green": (110, 200, 110), "yellow": (230, 190, 80), "red": (235, 95, 95)}


def banner(n, total, title):
    return [("cyan", "━━ "), ("cyan+bold", f"Step {n}/{total}  {title} "), ("cyan", "━" * max(3, 60 - len(title)))]


def explain(text):
    return [("dim", f"   {text}")]


def ev(status, kind, name, extra=""):
    sym, col = {"exists": ("•", "dim"), "unchanged": ("•", "dim"), "note": ("i", "yellow"), "skipped": ("i", "yellow")}.get(
        status, ("○", "yellow") if status.startswith("would") else ("✓", "green"))
    line = [("", "   "), (col, sym), ("", " "), (col, status.ljust(9)), ("", f" {kind}: "), ("bold", name)]
    return line + ([("dim", f"  ({extra})")] if extra else [])


def text(t, style=""):
    return [(style, t)]


def render_terminal(lines, path, title, cols=104):
    font = ImageFont.truetype(MONO, 26)
    bold = ImageFont.truetype(MONO, 26, index=1)
    cw = font.getlength("M")
    lh = 36
    w, h = int(cols * cw) + 60, len(lines) * lh + 110
    img = Image.new("RGB", (w, h), TERM["bg"])
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 52], fill=(52, 54, 60))
    for i, c in enumerate([(237, 106, 94), (245, 191, 79), (98, 197, 84)]):
        d.ellipse([24 + i * 36, 16, 44 + i * 36, 36], fill=c)
    tf = ImageFont.truetype(SANS, 22)
    d.text((w / 2 - tf.getlength(title) / 2, 14), title, fill=(200, 200, 200), font=tf)
    y = 76
    for segs in lines:
        x = 30
        for style, t in segs:
            parts = style.split("+")
            col = TERM.get(parts[0], TERM["fg"]) if parts[0] else TERM["fg"]
            if parts[0] == "bold":
                col = TERM["bold"]
            f = bold if "bold" in parts else font
            for ch in t:  # bold Menlo lacks box-drawing glyphs: draw those in the regular face
                d.text((x, y), ch, fill=col, font=font if ch in "━•✓○" else f)
                x += cw
        y += lh
    img.save(path)
    return path


def shot_summary():
    L = [text("$ python3 mist_entra_aa_wired.py", "bold"),
         text("Audit log: /demo/runs/20261211-090000_build/Mist_AA_Wired_Audit_20261211-090000_build.log", "dim"),
         text(""),
         text("About to build:", "bold"),
         text("   • Networks: Manage_Net 192.168.0.0/24, Corp 192.168.10.0/24 v10, BYoD 192.168.20.0/24 v20,"),
         text("     IOT 192.168.30.0/24 v30, Quarantine 192.168.40.0/24 v40, AP_Mgmt 192.168.50.0/24 v50"),
         text("   • SRX: 'Wired-SRX-Standalone' (standalone, WAN ge-0/0/0, ae10 ge-0/0/3-4)"),
         text("   • EX: 'Wired-EX-Campus' (roles wired-core, wired-edge; Mist NAC on wired ports)"),
         text("   • Wired NAC: EAP-TLS -> Corp, others -> Quarantine (group 'Wired Policies');"),
         text("     Marvis Minis -> block (group 'Marvis Catch')"),
         text("   • Mist APs: MAB -> AP_Mgmt, device certificate -> AP trunk (AP_Mgmt untagged);"),
         text("     AP profile 'AP-802.1x-Profile' (802.1X supplicant)"),
         text(""),
         text("   1  Templates, and assign them (and the AP profile) to the demo site"),
         text("   2  Templates only  (leave the site as it is)"),
         text(""),
         [("", "What should I build? [1/2, Enter = 1, q = quit]: "), ("bold", "1")],
         text(""),
         banner(1, 8, "Connect"),
         explain("Check the org and the Entra builder's ini, and save a snapshot before any change."),
         ev("set", "Mist org", "Contoso_NAC_Demo", "api.gc1.mist.com"),
         ev("set", "demo site", "AA Demo"),
         ev("set", "Entra builder ini", "mist_entra_access_assurance.ini", "same org"),
         ev("exists", "Entra SSID VLAN", "[wlan] psk_vlan_id = 20", "BYoD"),
         ev("exists", "Entra SSID VLAN", "[wlan] cert_vlan_id = 10", "Corp"),
         ev("set", "snapshot", "mist_entra_aa_wired.state.json")]
    return render_terminal(L, os.path.join(SHOTS, "01_summary_connect.png"), "Start-up summary, choice and connect")


def shot_build():
    L = [banner(6, 8, "Wired Access Assurance policy"),
         explain("NAC labels returning VLANs, and wired-only rules - separate from the Entra builder's ..."),
         ev("created", "NAC label", "Wired VLAN: Corp", "returns VLAN 10 (Corp)"),
         ev("created", "NAC label", "Wired VLAN: Quarantine", "returns VLAN 40 (Quarantine)"),
         ev("created", "NAC label", "Wired Mist AP cert", "issued by the org's Mist device CA"),
         ev("created", "NAC label", "Wired AP trunk VLANs", "AP_Mgmt untagged, SSID VLANs tagged"),
         ev("created", "auth policy rule", "Wired Mist AP to AP trunk", "Mist AP certificate -> AP trunk"),
         ev("created", "NAC label", "Wired Mist AP MACs", "Mist AP MAC prefixes: 003e73*, 5c5b35*, d420b0*, ac2316*"),
         ev("created", "NAC label", "Wired VLAN: AP_Mgmt", "returns VLAN 50 (AP_Mgmt)"),
         ev("created", "auth policy rule", "Wired AP MAB to AP_Mgmt", "Mist AP MAC before 802.1X -> AP_Mgmt"),
         ev("created", "auth policy rule", "Wired EAP-TLS to Corp", "wired certificate users -> Corp"),
         ev("skipped", "auth policy rule", "Wired IOT MAB to IOT", "no [nac] iot_macs"),
         ev("created", "auth policy rule", "Wired other to Quarantine", "every other wired client -> Quarantine"),
         ev("created", "auth policy rule", "Marvis User", "Marvis Minis test user -> block, group 'Marvis Catch'"),
         text("   done in 1.6s", "dim"),
         text(""),
         banner(7, 8, "AP device profile"),
         explain("Turns on the 802.1X supplicant on each AP's uplink, so the AP rule can give it its trunk."),
         ev("created", "AP device profile", "AP-802.1x-Profile", "802.1X supplicant on the AP uplink"),
         text(""),
         banner(8, 8, "Assign to the site"),
         explain("Both templates to the site, and the AP device profile to its APs."),
         ev("assigned", "site templates", "AA Demo", "SRX + EX templates"),
         ev("assigned", "AP device profile", "AP 1", "AP-802.1x-Profile"),
         ev("assigned", "AP device profile", "AP 2", "AP-802.1x-Profile"),
         text(""),
         text("Report: /demo/runs/20261211-090000_build/Mist_AA_Wired_Report_20261211-090000.docx", "bold")]
    return render_terminal(L, os.path.join(SHOTS, "02_build_steps.png"), "Build steps 6-8")


def shot_teardown():
    L = [text("$ python3 mist_entra_aa_wired.py --teardown", "bold"),
         text(""),
         text("Teardown removes only what this script built (2026-12-10 09:00:02 UTC):", "bold"),
         text("   - delete network: Manage_Net"),
         text("   - delete SRX gateway template: Wired-SRX-Standalone"),
         text("   - delete auth policy rule: Wired EAP-TLS to Corp"),
         text("   ...", "dim"),
         text("   - put back site 'AA Demo' gateway/switch template (only if still ours)"),
         text("   - put back the device profile of 2 AP(s) (only if still ours)"),
         text("   The Entra builder's SSIDs, NAC rules, portals and site details are left alone."),
         [("", "Type 'teardown' to continue: "), ("bold", "teardown")],
         text(""),
         banner(1, 2, "Restore the site"),
         ev("restored", "site templates", "AA Demo", "gateway template, switch template"),
         ev("restored", "AP device profile", "AP 1", "none"),
         ev("restored", "AP device profile", "AP 2", "none"),
         banner(2, 2, "Delete what was built"),
         ev("deleted", "AP device profile", "AP-802.1x-Profile"),
         ev("deleted", "auth policy rule", "Marvis User"),
         ev("deleted", "auth policy rule", "Wired other to Quarantine"),
         ev("deleted", "NAC label", "Wired VLAN: Quarantine"),
         ev("deleted", "EX switch template", "Wired-EX-Campus"),
         ev("deleted", "SRX gateway template", "Wired-SRX-Standalone"),
         ev("deleted", "application", "Wired-DNS"),
         ev("deleted", "network", "Quarantine"),
         text("   ...", "dim"),
         text(""),
         text("Teardown complete. Snapshot archived: mist_entra_aa_wired.state.restored-20261210-100000.json", "green+bold")]
    return render_terminal(L, os.path.join(SHOTS, "03_teardown.png"), "Teardown")


def col_widths(rows, total=170):
    """Share the page width by how much text each column holds (each at least 14 mm)."""
    n = len(rows[0])
    weight = [max(6, max(min(len(r[i]) if i < len(r) else 0, 60) for r in rows)) for i in range(n)]
    w = [max(14, total * x / sum(weight)) for x in weight]
    scale = total / sum(w)
    return [x * scale * mm for x in w]


def setup_fonts():
    pdfmetrics.registerFont(TTFont("Body", SANS))
    pdfmetrics.registerFont(TTFont("Body-Bold", SANS_B))
    pdfmetrics.registerFont(TTFont("Body-Italic", SANS_I))
    pdfmetrics.registerFont(TTFont("Uni", UNI))
    pdfmetrics.registerFont(TTFont("Mono", MONO, subfontIndex=0))
    from reportlab.pdfbase.pdfmetrics import registerFontFamily
    registerFontFamily("Body", normal="Body", bold="Body-Bold", italic="Body-Italic", boldItalic="Body-Bold")


def inline(t):
    t = t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    t = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1", t)  # [text](link) -> text
    t = re.sub(r"`([^`]+)`", r'<font face="Mono" size="8.5" color="#8B1A1A">\1</font>', t)
    t = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"(?<![\w*])\*([^*]+)\*(?![\w*])", r"<i>\1</i>", t)
    for ch in "✓→×":
        t = t.replace(ch, f'<font face="Uni">{ch}</font>')
    return t


STY = {
    "h1": ParagraphStyle("h1", fontName="Body-Bold", fontSize=20, leading=24, textColor=ACCENT, spaceAfter=8),
    "h2": ParagraphStyle("h2", fontName="Body-Bold", fontSize=14, leading=18, textColor=ACCENT, spaceBefore=12,
                         spaceAfter=6),
    "p": ParagraphStyle("p", fontName="Body", fontSize=10, leading=14, spaceAfter=6),
    "cell": ParagraphStyle("cell", fontName="Body", fontSize=8.5, leading=11),
    "cellh": ParagraphStyle("cellh", fontName="Body-Bold", fontSize=9, leading=11, textColor=colors.white),
    "cap": ParagraphStyle("cap", fontName="Body-Italic", fontSize=8.5, leading=11, alignment=TA_CENTER,
                          textColor=colors.HexColor("#555555"), spaceAfter=10),
    "code": ParagraphStyle("code", fontName="Mono", fontSize=8.5, leading=11, backColor=colors.HexColor("#F3F3F3"),
                           borderPadding=6, spaceBefore=4, spaceAfter=10),
}


def figure(path, caption, width=170 * mm):
    iw, ih = Image.open(path).size
    return KeepTogether([Spacer(1, 4), RLImage(path, width=width, height=width * ih / iw),
                         Paragraph(inline(caption), STY["cap"])])


def md_to_flowables(md, figures):
    out, lines, i = [], md.splitlines(), 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("```"):
            j = i + 1
            while not lines[j].startswith("```"):
                j += 1
            out.append(Preformatted("\n".join(lines[i + 1:j]), STY["code"]))
            i = j + 1
            continue
        if ln.startswith("# "):
            out.append(Paragraph(inline(ln[2:]), STY["h1"]))
        elif ln.startswith("## "):
            out.append(Paragraph(inline(ln[3:]), STY["h2"]))
        elif ln.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r"-+", c) for c in cells):
                    rows.append(cells)
                i += 1
            data = [[Paragraph(inline(c), STY["cellh" if r == 0 else "cell"]) for c in row]
                    for r, row in enumerate(rows)]
            t = Table(data, colWidths=col_widths(rows), repeatRows=1)
            t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), ACCENT),
                                   ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#BBBBBB")),
                                   ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                   ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F5F8FB")])]))
            out += [t, Spacer(1, 8)]
            continue
        elif ln.startswith("- "):
            items = []
            while i < len(lines) and (lines[i].startswith("- ") or lines[i].startswith("  ")):
                if lines[i].startswith("- "):
                    items.append(lines[i][2:])
                else:
                    items[-1] += " " + lines[i].strip()
                i += 1
            out.append(ListFlowable([ListItem(Paragraph(inline(x), STY["p"]), leftIndent=12) for x in items],
                                    bulletType="bullet", start="•", leftIndent=12))
            continue
        elif ln.strip():
            out.append(Paragraph(inline(ln), STY["p"]))
        for key, figs in figures.items():
            if ln.startswith(key):
                out += figs
        i += 1
    return out


def main():
    os.makedirs(SHOTS, exist_ok=True)
    s1, s2, s3 = shot_summary(), shot_build(), shot_teardown()
    setup_fonts()
    figures = {
        "## Steps": [],
        "## Output": [
            figure(s1, "The build summarises what it will create, asks what to build, then connects."),
            figure(s2, "Each step prints a banner, a one-line explanation and a mark for every change."),
            figure(s3, "Teardown lists what it will remove, then deletes only this script's objects.")],
    }
    md = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    pdf = os.path.join(HERE, "README.pdf")
    doc = SimpleDocTemplate(pdf, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm,
                            bottomMargin=18 * mm, title="Mist AA Wired: SRX + EX templates",
                            author="mist-entra-aa-wired")

    def footer(c, d):
        c.setFont("Body", 8)
        c.setFillColor(colors.HexColor("#888888"))
        c.drawRightString(A4[0] - 20 * mm, 10 * mm, f"Page {d.page}")
        c.drawString(20 * mm, 10 * mm, "Mist AA Wired - screenshots use example data")

    doc.build(md_to_flowables(md, figures), onFirstPage=footer, onLaterPages=footer)
    print(pdf)


if __name__ == "__main__":
    main()
