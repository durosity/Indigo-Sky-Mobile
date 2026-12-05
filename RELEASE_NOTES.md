# Sky Mobile v0.1.74 — Initial Public Release

Monitor your Sky Mobile account from Indigo Domotics. Track data usage across all your SIMs, watch your piggybank balance, and roll data directly from Indigo actions or automation schedules.

## What's included

- **Sky Account device** — piggybank balance, bill amount and due date, days until allowance resets, combined status display
- **Sky Mobile SIM devices** — data remaining/used as strings and integer MB values, percentage used/remaining, low data warning flag, SIM status
- **Roll Piggybank Data action** — roll any GB amount from your piggybank to any SIM on the account directly from an Indigo action group or schedule
- **Automatic authentication** — headless browser handles Sky's SSO login invisibly and re-authenticates automatically when sessions expire, including `session.timed.out` recovery
- **Four log levels** — Error, Minimal, Normal, and Debug, configurable per account device
- **Multiple accounts** — each Sky Account device is independent

## First-time setup

After installing, go to **Plugins → Sky Mobile → Install Headless Browser** before creating any devices. This is a one-time step that downloads Chromium (~150MB). Once complete the plugin logs in and refreshes automatically — no manual cookie management required.

## Requirements

- Indigo 2022.1 or later
- macOS 12+
- Active Sky Mobile subscription (UK)

## Notes

Sky's API is undocumented and reverse-engineered — future Sky changes may require plugin updates. Roll data amounts must be whole GB values. Tested with a UK multi-SIM account.
