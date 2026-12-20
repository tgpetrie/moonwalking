# Holdings brief and WhatsApp delivery

## What it does

Every 30 minutes, on the hour and half hour, the backend builds a brief of the
coins that are **both on one of the owner's watchlists and held in the owner's
Coinbase account**. For each coin it records:

- price
- stop trigger and stop limit
- distance to the stop
- first trim and distance to it
- support zone

The levels are the same `sell_levels_v1` plan the Risk Board shows. They are
descriptive, not outcome-validated, and never placed as orders.

Each cycle is compared with the previous one. Only these **changes** count:

| Change | When it is reported |
| --- | --- |
| `stop_breached` | price at or below the stop trigger (once, not every cycle) |
| `trim_reached` | price at or above the first trim (once) |
| `near_stop` | price comes within `MW_HOLDINGS_BRIEF_NEAR_PCT` (default 2%) above the stop |
| `near_trim` | price comes within the same distance below the first trim |
| `stop_moved` / `trim_moved` | the level moved by at least `MW_HOLDINGS_BRIEF_MOVE_PCT` (default 1%) |
| `added` / `removed` | a coin joins or leaves the brief |

The Portfolio page (`/app/portfolio`) is the source of truth. It shows the
latest levels, the time of the next run, recent changes and the WhatsApp status.

The panel says when the brief ran and how long ago ("Brief as of 10:30 ·
12 min ago · next 11:00"). It also checks freshness every minute. It dims every
value and explains why when either:

- a half-hourly run was missed (the brief is older than two intervals plus five
  minutes), or
- the live price feed on port 5003 has not updated for 2 minutes, the same rule
  the Risk Board uses for quotes.

WhatsApp messages go out only when a cycle has one of these changes:

- `stop_breached`
- `trim_reached`
- `near_stop`
- `near_trim`
- `stop_moved`

`trim_moved`, `added` and `removed` appear on the page only. This keeps a large
brief from using up the daily cap on minor news; set
`MW_HOLDINGS_BRIEF_NOTIFY_KINDS` (comma-separated) to change the list.

At most `MW_HOLDINGS_BRIEF_MAX_PER_DAY` messages go out per rolling 24 hours
(default 6), and test messages count toward that limit. A long message lists
the most urgent changes first and ends with "(+N more on the page)".

Other behaviour:

- If a cycle cannot compute a coin's levels (candle or quote outage), the last
  levels are kept and marked "levels from hh:mm". That way a recovery does not
  replay old alerts.
- If the portfolio is unavailable, the cycle is skipped, so coins are not
  reported as removed.

Code:

- `backend/holdings_brief.py`: selection, change detection, store
- `backend/whatsapp_delivery.py`: sender
- `_holdings_brief_*` in `backend/app.py`: job and routes
- `frontend/src/mvp/HoldingsBriefPanel.jsx`: Portfolio page panel

Routes (portfolio owner only; everyone else gets 401 or 403):

- `GET /api/holdings-brief`
- `POST /api/holdings-brief/test` sends one test message to the configured number.

## Recommended route: Meta's WhatsApp Cloud API, directly

The WhatsApp Business **phone app** cannot be driven from code. Sending needs
the WhatsApp Business **Platform**: Meta's Cloud API, or a provider in front of
it such as Twilio.

**Use the Cloud API directly.** It is the same Meta service Twilio resells.
Twilio adds its own per-message fee and a second account, and you still need
Meta's business account and template approval. For one recipient, Twilio adds
nothing you need.

### One-time setup (done by Tom, not by code)

1. **Meta Business account.** At business.facebook.com, use or create a business
   portfolio.
2. **Developer app.** At developers.facebook.com:
   1. Choose My Apps → Create app.
   2. Pick the business type and add the **WhatsApp** product.
   3. Connect it to your business portfolio. This creates a WhatsApp Business
      Account (WABA).
3. **Sending number.** In WhatsApp Manager → Phone numbers, add your spare
   WhatsApp Business number.
   - If Meta offers to connect it while keeping the WhatsApp Business app, you
     can keep using the app.
   - Otherwise the number must first be removed from the phone app, and its chat
     history there goes with it.
   - Copy the number's **Phone number ID**: a long number, not the phone number
     itself.
   - The developer page also offers a free **test number** that can message a
     few verified numbers. It is a quick way to try everything before moving
     your own number over.
4. **Payment method.** Add one in WhatsApp Manager → Payment settings. Meta
   charges per template message.
5. **Message template.** In WhatsApp Manager → Message templates → Create:
   - Category: **Utility**
   - Name: `holdings_brief_update`
   - Language: English (US), code `en_US`
   - Body, exactly:

     ```text
     BHABIT holdings update: {{1}}. Full levels are on your Portfolio page.
     ```

   - Sample for `{{1}}`: `SOL 96.00 is 1.0% above its stop 95.00`
   - Submit and wait for approval. Approval is usually quick but can take up to a
     day.
   - Keep the wording plain. Meta can move promotional-looking templates to the
     more expensive Marketing category.
6. **Permanent access token.** In Business settings → Users → **System users**:
   1. Add a system user with the Admin role.
   2. Choose **Assign assets**: give it the app and the WhatsApp account, with
      full control.
   3. Choose **Generate token**: pick the app, set expiry to **Never**, and tick
      `whatsapp_business_messaging` and `whatsapp_business_management`.
   4. Copy the token once and keep it out of chats and screenshots. The token on
      the developer quick-start page expires within a day, so don't use it.
7. **Business verification.** Not needed to message one person. Unverified
   accounts have a daily cap on how many different people they can message,
   far above one.

### Cost

- Meta prices template messages per message, by category and the recipient's
  country.
- Utility messages are the cheapest paid category. They are also free when sent
  inside an open customer-service window, meaning within 24 hours of you
  messaging the business number.
- Check Meta's current WhatsApp pricing page for the exact rate.
- With the default cap of 6 per day, the monthly cost stays small.

### Server settings (Mac, `~/moonwalking-server/deploy/homeserver/.env`)

Tom adds these himself. Never paste the token into a chat.

```sh
MW_WHATSAPP_ENABLED=1
MW_WHATSAPP_PHONE_NUMBER_ID=<phone number id from WhatsApp Manager>
MW_WHATSAPP_TO=<your personal WhatsApp number, digits with country code, e.g. 1555...>
MW_WHATSAPP_ACCESS_TOKEN=<system user token>
# Optional, shown with their defaults:
# MW_WHATSAPP_TEMPLATE=holdings_brief_update
# MW_WHATSAPP_TEMPLATE_LANG=en_US
# MW_WHATSAPP_GRAPH_VERSION=v23.0
# MW_HOLDINGS_BRIEF_MAX_PER_DAY=6
# MW_HOLDINGS_BRIEF_NEAR_PCT=2
# MW_HOLDINGS_BRIEF_MOVE_PCT=1
# MW_HOLDINGS_BRIEF_NOTIFY_KINDS=stop_breached,trim_reached,near_stop,near_trim,stop_moved
# MW_HOLDINGS_BRIEF_ENABLED=1        # set 0 to stop the half-hourly job
```

To enter the token without it appearing on screen or in shell history, run
this in the Mac's own Terminal:

```sh
read -rs "t?WhatsApp access token: "; echo; printf "MW_WHATSAPP_ACCESS_TOKEN=%s\n" "$t" >> ~/moonwalking-server/deploy/homeserver/.env; unset t
```

Then restart the backend:

```sh
launchctl kickstart -k gui/$(id -u)/net.bhabit.moonwalking-backend
```

### Checks after setup

- Open `/app/portfolio` signed in as the owner.
- The panel should show "WhatsApp on · …last 4 digits".
- Press **Send test message**.
- If it fails, the panel shows a short code such as `http401:190`. That code
  means the token is wrong or expired. The backend log has the matching line,
  without the token.

The recipient is read only from `MW_WHATSAPP_TO`. No route, setting in the app
or database row can add or change a recipient.
