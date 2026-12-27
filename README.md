<p align="center"><img src="app/web/icon.png" width="112" alt="Voltlark logo: a blue bird with a lightning bolt for a wing"></p>

<h1 align="center">Voltlark</h1>

<p align="center">A small, dark dashboard that listens to your UPS and speaks up when the mains misbehaves.</p>

![Voltlark live page, with made-up readings](docs/live.png)

Voltlark reads a UPS through [NUT](https://networkupstools.org/) and records mains voltage, power cuts and load. It is plain Python with no other packages, and used about 18 MB of memory on the server it was built for. It only reads the UPS and never sends it a command.

## Features

- **Live page** with voltage, battery, load, and charts from 3 hours to 30 days.
- **Reports** for a week, month, quarter or your own dates, compared with the period before.
- **Export** as PDF, or as CSV by day, hour, minute or event.
- **Discord alerts** for power cuts, high or low voltage, repeated jumps, low battery, high load, a silent UPS and server downtime. Quiet hours and repeat limits are built in. Messages that can't be sent are tried again for a day.
- **Watch schedules** with their own limits for certain days and hours, a summary at the end, and a comparison with all other hours.
- **Automatic reports** to Discord every week, month and quarter.

![Voltlark report page, with made-up readings](docs/report.png)

## Try it without a UPS

You need Python 3.12 or newer. This uses made-up readings and deletes them when you stop it.

```bash
python demo.py
```

Then open `http://localhost:8090`.

## Install

Voltlark needs a running NUT server. Use the name your UPS has there, usually `ups`.

### Docker Compose

```bash
git clone --branch v0.1.0 https://github.com/Stiphr/voltlark.git && cd voltlark
```

Set your time zone in `compose.yaml`, then:

```bash
docker compose up -d --build
```

### Unraid

This needs the NUT plugin. In the Unraid terminal:

```bash
mkdir -p /mnt/user/appdata/voltlark/data && cd /mnt/user/appdata/voltlark && curl -fL https://github.com/Stiphr/voltlark/archive/refs/tags/v0.1.0.tar.gz | tar -xz --strip-components=1 && chown -R 99:100 . && chmod 700 data && cp unraid-template.xml /boot/config/plugins/dockerMan/templates-user/my-voltlark.xml
```

Then open **Docker > Add Container**, choose **voltlark** under Template, set your time zone and click **Apply**.

To update later, run this with the new version number, then restart the container. Your readings and settings are kept:

```bash
cd /mnt/user/appdata/voltlark && curl -fL https://github.com/Stiphr/voltlark/archive/refs/tags/v0.1.0.tar.gz | tar -xz --strip-components=1 && chown -R 99:100 .
```

Open `http://YOUR-SERVER:8090`, and add a Discord webhook under **Settings** if you want alerts.

## Settings

Alerts, limits and schedules are set on the page. These are container variables:

| Variable | Default | Meaning |
|---|---|---|
| `TZ` | UTC | Time zone for days, weeks and schedules |
| `NUT_HOST`, `NUT_PORT`, `NUT_UPS` | `127.0.0.1`, `3493`, `ups` | Where to find the UPS |
| `PORT` | `8090` | Web page port |
| `BIND` | `0.0.0.0` | Address to listen on. The health check uses `127.0.0.1`, so with another address the container shows as unhealthy |
| `MINUTE_DAYS` | `400` | Days to keep minute readings, at least 31. Hourly ones are kept for good |
| `ALLOWED_HOSTS` | empty | Extra names the page may be opened with, separated by commas |

## Good to know

- **There is no login.** Keep it on your home network, and don't open the port to the internet.
- The data folder holds your readings and your Discord webhook. Keep it private.
- Limits are made for 220 to 240 V mains. 110 to 120 V isn't supported yet.
- NUT servers that need a login to read values aren't supported.
- A UPS is not a calibrated meter. Readings can be a few volts off, and very short spikes can be missed.
- During a power cut, alerts only go out if your router still has power. Otherwise they are sent later.

## Security

Please report security problems privately, through **Security > Report a vulnerability** on GitHub.

## Tests

```bash
python tests/test_monitor.py
```

## Disclaimer

Voltlark was written with the help of an AI assistant (Claude) and comes **as is, without warranty**. Don't rely on it for safety. If your voltage swings a lot, ask an electrician to check your wiring.

## Licence

[Apache 2.0](LICENSE)
