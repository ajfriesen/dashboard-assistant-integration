![GitHub commit activity](https://img.shields.io/github/commit-activity/m/ajfriesen/dashboard-assistant-integration)

# Dashboard Assistant Integration

A Home Assistant integration for [Dashboard Assistant](https://dashboardassistant.org/) kiosks operating system.
This lets you discover and provision tablets with just one click in Home Assistant.
No complex setups, just a click.

## What you get

The easiest Home Assistant Kiosk setup.
The tablet appears as a Home Assistant device and can be controlled:

- The display is a light. Turn it on/off or dim it.
- Adjust the zoom
- Switch between dark and light mode.
- Hide the button bar at the bottom of the screen, so the dashboard gets the whole screen.
- Configure pages you want to show. Not only Home Assistant, just any URL.
  - allows you to show pages at specific times
  - or just cycle through them
- Set the time zone and language. The on-screen keyboard follows the language (German, French and Swedish layouts).
- Get OS updates via Home Assistant.
- Take a screenshot from the panel.
- Use a screen saver, with its own brightness.
- Limit battery charging on a device that is always plugged in.
- Pick the audio output (HDMI, headphone jack, a USB speaker) for music and dashboard sound, and the audio input (a USB microphone) for a voice assistant.
- Talk to Assist: the device becomes a voice assistant that listens for a wake word (or a tap) and plays the reply. Pick the wake word in Home Assistant's voice settings, and the Assist pipeline and wake word sensitivity on the device page. Needs a [license](https://dashboardassistant.org/sponsor/), entered under **Configure → License**.
- Switch on **Remote desktop** (VNC), to use the device from your computer (e.g. to sign in to Google Calendar). Encrypted, a new password every session, closes itself after a timeout.
- Last touch sensor, when you want to turn off the tablet after the last touch or go back to a specific screen

## Installation

### 1. Install via Marketplace (formerly known as HACS).

[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=ajfriesen&repository=dashboard-assistant-integration)

Open it and click **Install**

### Flash the device

Check the Dashboard Assistant OS documentation for that:

https://dashboardassistant.org/getting-started/

### 2. Add the device

Home Assistant **discovers** the device automatically when it joins the network.

You should see it here:

[![Open your Home Assistant instance and show your integrations.](https://my.home-assistant.io/badges/integrations.svg)](https://my.home-assistant.io/redirect/integrations/?search=Dashboard+Assistant)

A device on another network segment, such as a separate VLAN, is not discovered: mDNS does not cross between them. Add it by address instead: **Add integration → Dashboard Assistant**, and enter the IP address shown on the device's ⓘ screen.

### 3. Join the device

Click **Add**, give it a name and area if needed and then **Add** again.
A separate user for the Dashboard Assistant will be created and it will log in by itself.

### 4. Configure pages to show on the device

Open the Dashboard Assistant settings:

[![Open your Home Assistant instance and show your integrations.](https://my.home-assistant.io/badges/integrations.svg)](https://my.home-assistant.io/redirect/integrations/?search=Dashboard+Assistant)

![dashboard-assistant-configure.png](images/dashboard-assistant-configure.png)

Once the device's OS supports it, **Configure** first asks what to change: **Pages**, **Time zone and language**, or **License**.

### 5. Enter a license key (optional)

A [license](https://dashboardassistant.org/sponsor/) keeps Dashboard Assistant maintained and developed, and unlocks the supporter features, like the voice assistant. Paste the key from your purchase email under **Configure → License**. The device checks it with the license server right away; the **License** sensor shows whether it is active.

## Author

This project was created by Andrej Friesen in 2026.

<a href="https://github.com/ajfriesen">
  <img src="https://wsrv.nl/?url=github.com/ajfriesen.png&w=200&h=200&fit=cover&mask=circle" width="100" alt="Andrej Friesen">
</a>