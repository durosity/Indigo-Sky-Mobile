# Sky Mobile — Indigo Plugin

Monitor your Sky Mobile account from [Indigo Domotics](https://www.indigodomo.com/), including per-SIM data usage, piggybank balance, billing information, and the ability to roll piggybank data to any SIM directly from an Indigo action.

---

## Features

- **Sky Account device** — piggybank balance, bill amount and due date, days until allowance resets, account status
- **Sky Mobile SIM devices** — per-SIM data remaining, data used, total available, percentage used/remaining, low data flag, SIM status
- **Integer MB states** — `dataRemainingMB` and `dataUsedMB` for use in calculations and triggers
- **Roll piggybank data** — action to roll any amount from 1–5GB to any SIM on the account
- **Automatic re-authentication** — headless browser login handles Sky's SSO flow invisibly; re-authenticates automatically when sessions expire
- **Multiple accounts** — each Sky Account device is independent, supporting multiple Sky accounts

---

## Requirements

- Indigo 2022.1 or later
- macOS (tested on macOS 14+)
- Python 3.10+ (provided by Indigo)
- Internet connection to sky.com

---

## Installation

1. Download the latest `.zip` from the [Releases](../../releases) page
2. Rename to `SkyMobile.indigoPlugin` (remove `.zip`)
3. Double-click to install in Indigo

### First-time browser setup (required)

Sky's login uses a JavaScript-heavy SSO flow that requires a real browser. On first install:

1. In Indigo, go to **Plugins → Sky Mobile → Install Headless Browser (first time setup)**
2. Watch the Indigo log — wait for **"Chromium installed successfully"**
3. This is a one-time step; the browser (~150MB) is stored in `~/Library/Caches/ms-playwright/`

---

## Setting up devices

### Sky Account device

1. In Indigo, create a new device → **Sky Mobile** → **Sky Account**
2. Enter your Sky username (email) and password
3. Set the update frequency (default: 15 minutes)
4. Save — the plugin will log in automatically and begin refreshing

### Sky Mobile SIM devices

Create one device per SIM on your account:

1. Wait for the Sky Account to refresh at least once (look for `Claire | Piggybank: ...` in the log)
2. Create a new device → **Sky Mobile** → **Sky Mobile SIM**
3. Select your Sky Account from the dropdown
4. Select the SIM from the **SIM Plan** dropdown — this populates automatically from your account
5. Save

---

## Actions

### Roll Piggybank Data to SIM

Available on **Sky Account** devices. Rolls a specified amount of data from your piggybank to any SIM on the account.

| Field | Description |
|-------|-------------|
| Target SIM | The Sky Mobile SIM device to roll data to |
| Amount (GB) | Amount to roll — whole GB values (e.g. `1`, `2`, `5`) |

The action triggers an automatic refresh 5 seconds after rolling to reflect the updated balances.

---

## Device states

### Sky Account

| State | Type | Description |
|-------|------|-------------|
| `accountStatus` | String | Account status and piggybank balance (e.g. `Active / 62.41GB`) |
| `firstName` | String | Account holder first name |
| `piggyBankBalance` | String | Current piggybank balance (e.g. `62.41GB`) |
| `piggyBankHasData` | Boolean | Whether there is enough data to roll |
| `daysUntilReset` | Integer | Days until monthly allowance resets |
| `billAmount` | String | Next bill amount (e.g. `£46.80`) |
| `billDueDate` | String | Next bill due date (e.g. `04 Jul 2026`) |
| `accountId` | String | Sky account number |
| `lastUpdated` | String | Timestamp of last successful refresh |
| `sessionValid` | Boolean | Whether the Sky session is currently authenticated |

### Sky Mobile SIM

| State | Type | Description |
|-------|------|-------------|
| `dataRemaining` | String | Data remaining this month (e.g. `2GB`) |
| `dataRemainingMB` | Integer | Data remaining in megabytes (e.g. `2048`) |
| `dataUsed` | String | Data used this month (e.g. `5.58GB`) |
| `dataUsedMB` | Integer | Data used in megabytes (e.g. `5714`) |
| `totalDataAvailable` | String | Total data available (base + rolled) |
| `baseAllowance` | String | Monthly base allowance (e.g. `5GB`) |
| `percentageUsed` | Number | Percentage of allowance used |
| `percentageRemaining` | Number | Percentage of allowance remaining |
| `hasLowData` | Boolean | Sky low data warning flag |
| `simStatus` | String | SIM status (e.g. `Active`) |
| `friendlyName` | String | SIM label (e.g. `Mike`) |
| `phoneNumber` | String | SIM phone number |
| `lastUpdated` | String | Timestamp of last successful refresh |

---

## Menu items

| Menu item | Description |
|-----------|-------------|
| Install Headless Browser | One-time Chromium download for automatic login |
| Update Session Cookies Manually | Paste cookies from DevTools as a fallback if auto-login fails |
| Refresh All Accounts Now | Force an immediate refresh of all Sky Account devices |

---

## Troubleshooting

**Login fails on startup** — Go to Plugins → Sky Mobile → Install Headless Browser if you haven't done so. If already installed, the plugin will retry automatically.

**SIM Plan dropdown is empty** — The account must have refreshed at least once before SIM plans are available. Wait for a `Claire | Piggybank: ...` log line, then open the SIM device config again.

**Roll data returns success=False** — Ensure the piggybank has enough data. Check `piggyBankHasData` state on the account device.

**States not updating** — Check the Indigo log for session errors. If cookies have expired the plugin re-authenticates automatically, but this takes 30–60 seconds.

---

## Technical notes

Sky Mobile uses a GraphQL API at `https://skyport.sky.com/`. Authentication is via Sky's `id.sky.com` SSO flow, handled by a headless Chromium browser (playwright). The `GetHubData` query must be batched with three `experiments` queries or Sky's server returns an error. All mutations (including piggybank rolls) are executed via an in-page `fetch()` call within the authenticated browser context, as Sky ties sessions to browser TLS fingerprints.

---

## Licence

MIT — see [LICENSE](LICENSE)

## Author

[Durosity](https://github.com/durosity)
