# Mist AA Wired: SRX + EX templates for the Entra Access Assurance demo

This is the wired half of the [mist-entra-access-assurance](https://github.com/keeleyp/mist-entra-access-assurance) demo. That script builds the wireless and Entra ID side: SSIDs, identity providers, NAC rules and portals. This one builds a matching **SRX standalone gateway template** (`Wired-SRX-Standalone`) and **EX switch template** (`Wired-EX-Campus`) on the same Mist org, and adds wired Access Assurance rules that hand out VLANs.

The two scripts are independent. You can run, re-run or tear down either one in any order:
- Each keeps its own snapshot (`<ini>.state.json`).
- Teardown deletes only objects that script created.
- Teardown restores only the site fields that script changed. The Entra builder restores the site's name, address and location; this script restores its gateway and switch templates.
- Neither script edits the other's objects. Wired NAC rules match wired ports only.

## Topology

```
            WAN (ge-0/0/0, DHCP)
                 │
            ┌─────────┐
            │ SRX320  │  standalone gateway template
            └─┬─────┬─┘
     ge-0/0/3 │     │ ge-0/0/4        ae10: Manage_Net untagged + VLANs 10/20/30/40
       ge-0/0/11  ge-1/0/11
     ┌───────────┬───────────┐
     │  EX4000 member 0 ═ 1  │  Virtual Chassis (VC ports xe-0/1/0, xe-0/1/1); role wired-core
     └─┬───────┬───┬───────┬─┘
 xe-0/1/2  xe-1/1/2  xe-0/1/3  xe-1/1/3
     └─ ae1 ─┘       └─ ae2 ─┘
   EX4100 edge       EX4100 edge       (xe-0/1/0-1 uplink LAG); role wired-edge
```

## Networks

| Network | Subnet | VLAN | SRX gateway / DHCP |
|---|---|---|---|
| Manage_Net | 192.168.0.0/24 | untagged (switch `default`) | .1, pool .10-.200 |
| Corp | 192.168.10.0/24 | 10 | .1, pool .10-.200 |
| BYoD | 192.168.20.0/24 | 20 | .1, pool .10-.200 |
| IOT | 192.168.30.0/24 | 30 | .1, pool .10-.200 |
| Quarantine | 192.168.40.0/24 | 40 | .1, pool .10-.200 |

## SRX policy

| From | Allowed |
|---|---|
| Corp | everything: the other demo networks and the internet |
| Manage_Net, BYoD, IOT | internet only (RFC 1918 denied) |
| Quarantine | DNS only |

## Switch template

| Switch (role) | Ports | Profile |
|---|---|---|
| EX4000 VC (`wired-core`) | ge-0/0/11, ge-1/0/11 → ae10 | uplink to SRX |
| | xe-0/1/2, xe-1/1/2 → ae1; xe-0/1/3, xe-1/1/3 → ae2 | downlinks to the EX4100s |
| | mge-0/0/0-3, mge-1/0/0-3 | AP trunk |
| | ge-0/0/4-10, ge-1/0/4-10 | 802.1X + MAB |
| EX4100 (`wired-edge`) | xe-0/1/0-1 → ae1 | uplink to the VC |
| | ge-0/0/0-3 | AP trunk |
| | ge-0/0/4-11 | 802.1X + MAB |

- **Trunk ports** (`wired-uplink`, `wired-ap`) carry Manage_Net untagged and VLANs 10/20/30/40 tagged.
- **NAC ports** (`wired-nac`) run 802.1X with MAB fallback on Mist Access Assurance, with dynamic VLANs.
  - Rejected clients and RADIUS failures go to Quarantine.
  - An accept that carries no VLAN lands on Corp. Only the Entra builder's EAP-TLS rule does that.

## Wired Access Assurance rules

| Group | Rule | Match | Result |
|---|---|---|---|
| Wired Policies | Wired EAP-TLS to Corp | wired + EAP-TLS | VLAN 10 |
| Wired Policies | Wired IOT MAB to IOT | wired + MAB + a MAC in `[nac] iot_macs` | VLAN 30 (only built if MACs are listed) |
| Wired Policies | Wired other to Quarantine | any other wired client | VLAN 40 |
| Marvis Catch | Marvis User | user name `[nac] marvis_user` (`minis-radius-user`) | `marvis_action` (block) |

- Rules sit in **policy groups** (the rule's `groupName` field in the API). The Entra builder puts its rules in `Wireless Policies`.
- `first_order` only sets the order when a rule is created. After that the script leaves the order alone, because the Mist UI renumbers rules whenever you move them.
- **Marvis rule:** Marvis Minis test the RADIUS service as `minis-radius-user` (auth type device-auth, port type vty). With no rule they hit the implicit deny and show as failed authentications. Leave `marvis_user` blank to skip the rule.

Wired EAP-TLS needs a client certificate from the Entra builder's certificate portal. Set `[cert_portal] access_type = wireless+wired` there.

## Steps

| Step | What it does |
|---|---|
| 1. Connect | Checks the org, finds the site, and checks the Entra builder's ini (same org, SSID VLANs). Saves the snapshot. |
| 2. Networks | Creates the five org networks. |
| 3. Applications | Creates the `Wired-LAN-Subnets`, `Wired-Private-Ranges` and `Wired-DNS` applications used by the policy. |
| 4. SRX gateway template | Builds the standalone template: WAN, ae10, gateway IPs, DHCP and policy. |
| 5. EX switch template | Builds the VLANs, port profiles and role rules, with Mist NAC on. |
| 6. Wired Access Assurance policy | Creates the VLAN labels and the wired rules. |
| 7. Assign templates to the site | Optional; see the scope prompt. |

## Wireless VLANs (Entra builder)

The SSIDs need these values in the Entra builder's ini, otherwise their clients land untagged on Manage_Net. This script checks them and reports any mismatch:

| Entra ini key | Value |
|---|---|
| `[wlan] psk_vlan_id` | 20 (BYoD) |
| `[wlan] cert_vlan_id` | 10 (Corp) |
| `[psk_portal_isolated] vlan_id` | 40 (Quarantine) |
| `[openroaming] vlan_id` | 20 (BYoD) |

## Usage

```bash
cp mist_entra_aa_wired.ini.example mist_entra_aa_wired.ini   # then edit; chmod 600
pip install -r requirements.txt   # docs/make_readme_pdf.py also needs reportlab
python3 mist_entra_aa_wired.py --dry-run
python3 mist_entra_aa_wired.py                 # asks: 1 = assign to site, 2 = templates only
python3 mist_entra_aa_wired.py --assign-site   # or --templates-only (no terminal)
python3 mist_entra_aa_wired.py --teardown [--yes]
python3 mist_entra_aa_wired.py --report        # read only: Word report of the build
```

Template, application and network names must not contain spaces: the API accepts them but the Mist UI then refuses to save the template. The script checks this before it starts.

`--pause` waits for Enter between steps, for live demos. Re-runs are safe:
- Objects are found by name, and this script's own objects are brought in line with the ini.
- A same-named object the script didn't create stops the build, unless it is a network that already matches.

## Devices

The script builds templates only. Once the SRX and switches are claimed into the org:
1. Give the EX4000 VC the role `wired-core`.
2. Give each EX4100 the role `wired-edge`.
3. Assign them and the SRX to the site.

**After a factory reset (zeroize):**
- EX4100-F switches bring their four SFP+ uplinks back as Virtual Chassis ports (`vcp-0/1/x`), so ae1 has no members and the core sees no LACP. Turn the uplinks back into network ports on each EX4100:
  `request virtual-chassis mode network-port reboot` (`vc-port delete` is refused on these switches; the switch reboots).
- The SRX needs working DNS on its WAN DHCP lease to complete zero-touch provisioning.

## Output

Each run writes to `runs/<YYYYmmdd-HHMMSS>_<build|dry-run|teardown>/`:
- the audit log, which is the screen output with times added
- the Word report, styled like the Entra demo report: topology diagram, networks, SRX ports + policy in order, switch VLANs / port profiles / ports by role, live devices, the whole auth policy by group, how the Entra SSIDs map onto the VLANs, and what was built step by step
- for a teardown, the archived snapshot
