<p align="center">
  <img src="https://brands.home-assistant.io/nexecur/logo.png" alt="Nexecur" height="80">
</p>

# Nexecur - Home Assistant Integration (HACS)

[Français](README.md) · **English**

![GitHub release](https://img.shields.io/github/release/Loule95450/homeassistant-nexecur.svg)
![Downloads](https://img.shields.io/github/downloads/Loule95450/homeassistant-nexecur/total.svg?label=downloads)
![Installations](https://img.shields.io/badge/dynamic/json?label=installations&query=%24.nexecur.total&url=https%3A%2F%2Fanalytics.home-assistant.io%2Fcustom_integrations.json)
![GitHub repo size](https://img.shields.io/github/repo-size/Loule95450/homeassistant-nexecur.svg)
![GitHub License](https://img.shields.io/github/license/Loule95450/homeassistant-nexecur.svg)
[![Tests](https://github.com/Loule95450/homeassistant-nexecur/actions/workflows/tests.yml/badge.svg)](https://github.com/Loule95450/homeassistant-nexecur/actions/workflows/tests.yml)
[![Hassfest](https://github.com/Loule95450/homeassistant-nexecur/actions/workflows/hassfest.yml/badge.svg)](https://github.com/Loule95450/homeassistant-nexecur/actions/workflows/hassfest.yml)
[![Validate](https://github.com/Loule95450/homeassistant-nexecur/actions/workflows/validate.yml/badge.svg)](https://github.com/Loule95450/homeassistant-nexecur/actions/workflows/validate.yml)

[![Add to HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Loule95450&repository=homeassistant-nexecur&category=integration)
[![Add the integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=nexecur)

Control your **Nexecur** alarm from Home Assistant: arm, disarm, follow the live state and trigger your automations. The integration works with all three Nexecur apps:

- **Mon Nexecur** (Videofied alarms)
- **Nexecur Protection** (Hikvision AX PRO alarms)
- **Ma Protection Maison** (Crédit Agricole / Nexecur offer)

You sign in with the same credentials as your mobile app. Nothing else to install.

---

## What you can do

### Your alarm in Home Assistant
- Arm (away), arm in night or partial mode, and disarm
- See the live state: disarmed, armed, arming, **triggered (intrusion)**, or panel disconnected
- Trigger automations on every state change (notification, lights, etc.)
- The state refreshes automatically every 30 seconds

### Depending on your app
- **Mon Nexecur**: your cameras, with on-demand video stream
- **Ma Protection Maison**: the site temperature, the state of your detectors, sirens and badge readers (connected, low battery, inhibited, signal), and your cameras
- **Nexecur Protection**: the alarm panel (arm / disarm / state)

---

## Installation

### Via HACS (recommended)

**In one click**, if Home Assistant is open in this browser:

[![Add to HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Loule95450&repository=homeassistant-nexecur&category=integration)

This button opens the repository in HACS on **your** instance. Then click
**Download**, restart Home Assistant, and add the integration:

[![Add the integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=nexecur)

<details>
<summary>Manually, if the buttons don't work</summary>

1. In HACS, add this repository as a **Custom Repository**:
   - URL: `https://github.com/Loule95450/homeassistant-nexecur`
   - Category: `Integration`
2. Install the **Nexecur** integration
3. Restart Home Assistant
4. Go to **Settings > Devices & Services > Add Integration**
5. Search for **Nexecur**

</details>

> ⚠️ **One Nexecur integration at a time.** If another Nexecur integration is
> already installed, uninstall it and delete the `config/custom_components/nexecur`
> folder before installing this one. Otherwise the files mix and sign-in fails.

---

## Configuration

### Step 1: choose your app

When adding the integration, select the app you use on your phone:

| App | Credentials to enter |
|-----|----------------------|
| **Mon Nexecur** | Site ID + PIN of the Mon Nexecur app |
| **Nexecur Protection** | Phone or email + Cloud account password |
| **Ma Protection Maison** | Email + password of the Ma Protection Maison app |

> **The three apps share no account.** They are three different services.
> Credentials that are valid on one are *unknown* on the others: if sign-in fails
> with "This account is unknown", you picked the wrong app.

### Step 2: your credentials

Enter the same credentials as in your mobile app. The **Device name** field is
optional (defaults to "Home Assistant").

- **Nexecur Protection** also asks for your login method (phone or email) and your
  **WiFi network name (SSID)**, the one the panel is connected to.
- **Ma Protection Maison** signs in with email and password only: leave the
  **Client secret** field empty. If your phone is not yet recognised by the
  account, an **authorisation SMS** is sent to you; follow it, then confirm the
  step. If your account manages several sites, you are asked which one to control
  (add the integration once per site).

### Alarm codes (optional)

You can require a code to arm or disarm from Home Assistant, in the integration
options. Once set, the disarm code cannot be changed without removing the
integration; the arm code can be changed anytime (leave empty to remove it).

---

## Automation examples

### Arm the alarm when leaving

```yaml
automation:
  - alias: "Arm alarm when leaving"
    trigger:
      - platform: state
        entity_id: group.family
        to: "not_home"
    action:
      - service: alarm_control_panel.alarm_arm_away
        target:
          entity_id: alarm_control_panel.nexecur_alarm
```

### Disarm on arrival

```yaml
automation:
  - alias: "Disarm alarm on arrival"
    trigger:
      - platform: state
        entity_id: person.me
        to: "home"
    action:
      - service: alarm_control_panel.alarm_disarm
        target:
          entity_id: alarm_control_panel.nexecur_alarm
```

### Notify on state change

```yaml
automation:
  - alias: "Alarm state notification"
    trigger:
      - platform: state
        entity_id: alarm_control_panel.nexecur_alarm
    action:
      - service: notify.mobile_app
        data:
          title: "Nexecur alarm"
          message: "State: {{ states('alarm_control_panel.nexecur_alarm') }}"
```

---

## Troubleshooting

### "Authentication failed"

- Use exactly the same credentials as your mobile app.
- **Mon Nexecur**: site ID + PIN. **Nexecur Protection**: phone/email + Cloud
  account password (not the alarm PIN). **Ma Protection Maison**: email +
  app password.
- Above all, check you picked the **right app** in step 1.

### "This account is unknown to the Hikvision cloud"

This is not a password problem: the account does not exist on this service. In
almost every case, the **wrong app** was chosen. If you use **Mon Nexecur**, go
back to step 1 and select it.

### The alarm arms but shows "disarmed"

Update the integration. Since version 5.0.0, every panel state is recognised and
an unknown state is no longer shown as "disarmed".

### "Away" arms a partial mode instead of full

Your panel is wired the opposite way from the default. Enable the **"Invert
status"** option in **Settings > Devices & Services > Nexecur > Configure**. The
integration reloads itself.

### The cameras don't show up

Cameras exist for **Mon Nexecur** and **Ma Protection Maison**, not for
**Nexecur Protection**. On Mon Nexecur, enable the matching stream to see it; it
turns off after 30 seconds (Nexecur API limitation).

### The state doesn't update right away

The integration polls Nexecur every 30 seconds. Wait for the next cycle, or
reload the integration.

---

## What's new

The details of each version are on the
[Releases](https://github.com/Loule95450/homeassistant-nexecur/releases) page.

- **5.2.0** — All three apps: more reliable error handling. After a password or
  code change, the integration **stops retrying** and offers to sign in again,
  instead of looping and risking an account lock. During a service outage the
  alarm becomes **"unavailable"** rather than showing a stale or wrongly
  "disarmed" state. Fixes requested for the HACS marketplace listing.
- **5.1.8** — Ma Protection Maison: the integration now presents itself to the
  service exactly like the Android app (same device identifier and same
  requests), so the account keeps recognising it. Another attempt at removing the
  nightly disconnection (around 4 a.m.). The update needs **one last SMS
  authorisation** (the device identifier changes), then nothing more to redo.
- **5.1.7** — Ma Protection Maison: the integration now registers with the
  service the way the mobile app does, so the device keeps its authorisation.
  This targets the nightly disconnection (around 4 a.m.) that left the alarm
  "unavailable" and forced a new SMS authorisation, sometimes a delete and
  re-add of the integration.
- **5.1.6** — Ma Protection Maison: if the state stays "unavailable" for
  several minutes, the integration now starts from a fresh sign-in and
  re-checks the authorisation; if it is lost, it offers SMS re-authentication
  instead of staying stuck in retry, with no need to delete and re-add the
  integration.
- **5.1.5** — Ma Protection Maison: an empty site list is no longer treated
  as a deleted site — the integration keeps retrying, then offers SMS
  re-authentication if the device lost its authorisation.
- **5.1.4** — Ma Protection Maison: fixed the server address. Calls went to the
  wrong host, which stopped the authorisation SMS from being sent and left
  sign-in stuck on "service unavailable".
- **5.1.3** — Ma Protection Maison: sends the brand header the backend expects,
  which fixes the "service unavailable" right after sign-in.
- **5.1.2** — Ma Protection Maison: fixed sign-in, SMS authorisation (2FA), and
  more reliable arm / disarm commands.
- **5.1.0** — Added support for **Ma Protection Maison** (3rd app).
- **5.0.0** — Every panel state is finally recognised: an intrusion now shows as
  "triggered" instead of "disarmed".

---

## License

This project is distributed under the **GNU Affero General Public License v3.0**
(see [LICENSE](LICENSE)).

```
Copyright (C) 2025 Loule95450

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU Affero General Public License as published by the Free
Software Foundation, either version 3 of the License, or (at your option) any
later version.

This program is distributed in the hope that it will be useful, but WITHOUT ANY
WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
PARTICULAR PURPOSE. See the GNU Affero General Public License for more details.

You should have received a copy of the GNU Affero General Public License along
with this program. If not, see <https://www.gnu.org/licenses/>.
```

---

## Legal notice

This code is in no way affiliated with, authorised, maintained, sponsored or
endorsed by Nexecur or any of its subsidiaries. It is an independent and
unofficial API. **Use at your own risk.**
