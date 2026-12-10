# Ship box quick start: Ubuntu Server LTS + SHARP Tracker

From a blank mini PC (e.g. an Intel N150 box with an NVMe SSD) to a running
tracker. Uses the current Ubuntu Server LTS (26.04 at the time of writing; any
LTS with `python3` >= 3.10 works). The tracker side is covered in more detail in
the README "Ship box" section.

## 1. Make the installer USB

Download the **Ubuntu Server** LTS ISO (amd64) from
https://ubuntu.com/download/server and write it to a USB stick (8 GB+).
On macOS:

```bash
diskutil list                                   # find the stick, e.g. /dev/disk4
diskutil unmountDisk /dev/disk4
sudo dd if=ubuntu-26.04-live-server-amd64.iso of=/dev/rdisk4 bs=4m status=progress
diskutil eject /dev/disk4
```

(Or use balenaEtcher / Raspberry Pi Imager.) Double-check the disk number: `dd`
overwrites whatever you point it at.

## 2. BIOS settings

Plug in a keyboard and display, power on, and enter setup (usually `Del` or
`F2`; MeLE/Beelink: `Del`):

- **Restore on AC power loss / Auto Power On: Power On.** The box must come back
  by itself after a power cut.
- Boot order: USB first for the install (one-time boot menu is often `F7`/`F11`).
- Leave Secure Boot on; Ubuntu supports it.

## 3. Install Ubuntu Server

Boot the USB and choose *Try or Install Ubuntu Server*. Through the installer:

- **Base:** Ubuntu Server (not minimized).
- **Network:** plug in Ethernet before booting so it gets DHCP. A static address
  can be set later (step 5).
- **Storage:** *Use an entire disk* and pick the **NVMe SSD**, not the eMMC.
  If you keep *Set up this disk as an LVM group*, edit the `ubuntu-lv` volume on
  the summary screen and grow it to the full size: the installer leaves much of
  the disk unallocated by default. (Or untick LVM for a plain partition.)
- **Profile:** hostname e.g. `sharp-box`, an admin user and password.
- **SSH:** tick *Install OpenSSH server* (import your GitHub keys if you like).
- **Snaps:** select none.

Reboot, remove the USB, and log in (locally or `ssh <user>@<ip>`; `ip -br a`
shows the address).

## 4. Base configuration

```bash
sudo apt update && sudo apt full-upgrade -y
sudo apt install -y avahi-daemon          # <hostname>.local on the ship LAN
sudo timedatectl set-timezone UTC         # logs match the stored UTC times
```

**Clock.** Received times and averaging windows use the system clock. If the
ship has an NTP server, point timesyncd at it:

```bash
sudo mkdir -p /etc/systemd/timesyncd.conf.d
printf '[Time]\nNTP=192.168.20.1\nFallbackNTP=ntp.ubuntu.com\n' |
  sudo tee /etc/systemd/timesyncd.conf.d/ship.conf      # use the ship's NTP address
sudo systemctl restart systemd-timesyncd
timedatectl                                             # "System clock synchronized: yes"
```

**Journal size.** Cap logs so they can't fill the disk:

```bash
sudo mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nSystemMaxUse=200M\n' | sudo tee /etc/systemd/journald.conf.d/size.conf
sudo systemctl restart systemd-journald
```

**Updates.** Security updates install automatically (`unattended-upgrades` is on
by default). Keep automatic reboots off (the default) so the box doesn't restart
mid-cruise; reboot by hand in port.

**Firewall** (optional, recommended on a shared ship LAN):

```bash
sudo ufw allow OpenSSH
sudo ufw allow 8090/tcp                   # map + local ingest
sudo ufw enable
```

## 5. Static IP (optional)

If the ship network needs a fixed address, find the interface with `ip -br a`
and create `/etc/netplan/60-ship.yaml` (adjust names and addresses):

```yaml
network:
  version: 2
  ethernets:
    enp1s0:
      dhcp4: false
      addresses: [192.168.20.50/24]
      routes: [{to: default, via: 192.168.20.1}]
      nameservers: {addresses: [192.168.20.1]}
```

```bash
sudo chmod 600 /etc/netplan/60-ship.yaml
sudo netplan try                          # reverts after 120 s unless confirmed
```

## 6. Install the tracker

```bash
git clone https://github.com/blongworth/sharp-tracker.git /tmp/sharp-tracker
sudo /tmp/sharp-tracker/deploy/sbc/install.sh            # REF=<branch|tag> to pin
sudoedit /etc/sharp-tracker.env
sudo systemctl restart sharp-tracker
```

In `/etc/sharp-tracker.env` set:

- the NMEA source: `NMEA_SOURCE=tcp` with `NMEA_HOST`/`NMEA_PORT` for the ship's
  feed, or `NMEA_SOURCE=serial` with `NMEA_SERIAL_PORT` and `NMEA_SERIAL_BAUD`;
- `TRACKER_API_URL` (the shore server) and `TRACKER_INGEST_TOKEN` (same value as
  the shore server).

**USB-serial GPS.** Give it a stable name with
`/opt/sharp-tracker/deploy/sbc/99-sharp-gps.rules` (instructions inside), then
set `NMEA_SERIAL_PORT=/dev/sharp-gps`.

**Offline basemap.** Copy a `basemap.pmtiles` extract (README "Offline
basemap") to `/var/lib/sharp-tracker/tiles/` and
`sudo chown sharp: /var/lib/sharp-tracker/tiles/basemap.pmtiles`.

**HTTPS** (needed by the Garmin watch app). With the box's certificate from
WHOI in `/etc/letsencrypt/live/<hostname>/`, set `TLS_HOSTNAME` (and
`CLOUDFLARE_API_TOKEN` if its DNS is on Cloudflare) in
`/etc/sharp-tracker.env`, then run
`sudo /opt/sharp-tracker/deploy/sbc/setup_tls.sh`. README "HTTPS on the ship
box" explains how one name follows the box from ship to ship. Afterwards use
`https://` in the checks below.

## 7. Check it

```bash
systemctl status sharp-tracker
journalctl -u sharp-tracker -f            # fixes being logged and forwarded
curl http://localhost:8090/health
systemctl list-timers sharp-tracker-backup.timer
```

Open `http://sharp-box.local:8090` (or the box's IP) from a laptop on the ship
LAN. Pull the power cord once and confirm the box boots and the tracker comes
back without help.

## Updating

```bash
sudo /opt/sharp-tracker/deploy/sbc/install.sh
```

It pulls the latest code, re-syncs the venv and restarts the service; it never
touches `/etc/sharp-tracker.env` or the data in `/var/lib/sharp-tracker`.
