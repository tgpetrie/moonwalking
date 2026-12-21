# Social sign-in setup (Google, GitHub, Apple)

BHABIT's login and sign-up pages can offer "Sign in with Google", "Sign in
with GitHub" and "Sign in with Apple" next to email and password. Each
button appears only once its settings are in `deploy/homeserver/.env` on the
Mac. You can set up one provider, two or all three.

You create the client IDs and secrets yourself. Keep them in the `.env` file
only. Don't paste them into chat, commits or screenshots.

## Callback URLs

Register these exactly, with no trailing slash:

| Provider | Callback URL |
| --- | --- |
| Google | `https://bhabit.net/api/auth/oauth/google/callback` |
| GitHub | `https://bhabit.net/api/auth/oauth/github/callback` |
| Apple | `https://bhabit.net/api/auth/oauth/apple/callback` |

The server builds these from `MW_APP_BASE_URL`, which password-reset links
already use. It must be `https://bhabit.net`. If the provider reports a
"redirect_uri mismatch", that value is wrong.

## Google (Google Cloud Console)

1. Go to <https://console.cloud.google.com/> and create a project, for
   example "BHABIT".
2. **APIs & Services → OAuth consent screen** (Google Auth Platform →
   Branding / Audience):
   - User type: **External**.
   - App name "BHABIT", your support email, home page `https://bhabit.net`,
     authorized domain `bhabit.net`.
   - Scopes: only `openid`, `email` and `profile`. These are non-sensitive,
     so Google doesn't need to review the app.
   - Set the publishing status to **In production**. In "Testing", only the
     test users you list can sign in.
3. **APIs & Services → Credentials → Create credentials → OAuth client ID**:
   - Application type: **Web application**.
   - Authorized JavaScript origins: `https://bhabit.net`.
   - Authorized redirect URIs: `https://bhabit.net/api/auth/oauth/google/callback`.
4. Copy the client ID and client secret into `.env`:

   ```
   MW_OAUTH_GOOGLE_CLIENT_ID=
   MW_OAUTH_GOOGLE_CLIENT_SECRET=
   ```

## GitHub (Developer Settings)

1. Go to <https://github.com/settings/developers> → **OAuth Apps → New OAuth
   App**. Use an OAuth App, not a GitHub App.
2. Application name "BHABIT", homepage URL `https://bhabit.net`,
   authorization callback URL `https://bhabit.net/api/auth/oauth/github/callback`.
   Leave "Enable Device Flow" off.
3. Click **Generate a new client secret**. GitHub shows it only once.
4. Add both values to `.env`:

   ```
   MW_OAUTH_GITHUB_CLIENT_ID=
   MW_OAUTH_GITHUB_CLIENT_SECRET=
   ```

The app asks GitHub for `read:user` and `user:email`, so it can read the
account's primary email and whether GitHub has verified it.

## Apple (Apple Developer, paid membership)

Sign in with Apple on a website needs a paid Apple Developer Program
membership ($99 a year). Everything below is under **Certificates,
Identifiers & Profiles** at <https://developer.apple.com/account/>.

1. **Team ID**: shown under Membership details (10 characters).
2. **App ID** (Identifiers → +, App IDs → App): description "BHABIT",
   bundle ID for example `net.bhabit.app`. Tick **Sign in with Apple** and
   save. No app has to exist; this is only the primary ID that the web
   login groups under.
3. **Services ID** (Identifiers → +, Services IDs): description "BHABIT web
   sign-in", identifier for example `net.bhabit.signin`. This identifier is
   `MW_OAUTH_APPLE_CLIENT_ID`. Then tick **Sign in with Apple → Configure**:
   - Primary App ID: the one from step 2.
   - Domains and subdomains: `bhabit.net`.
   - Return URLs: `https://bhabit.net/api/auth/oauth/apple/callback`.
4. **Key** (Keys → +): name "BHABIT Sign in with Apple", tick **Sign in with
   Apple → Configure**, choose the App ID from step 2, then register.
   **Download the `.p8` file. Apple lets you download it only once.** The
   Key ID is shown on the same page.
5. Put the `.p8` on the Mac outside the git checkout, readable only by you:

   ```
   mkdir -p ~/.moonwalking
   mv ~/Downloads/AuthKey_XXXXXXXXXX.p8 ~/.moonwalking/
   chmod 600 ~/.moonwalking/AuthKey_XXXXXXXXXX.p8
   ```

6. Add to `.env`. Point at the file rather than pasting the key: multi-line
   values in this `.env` have caused trouble before.

   ```
   MW_OAUTH_APPLE_CLIENT_ID=net.bhabit.signin
   MW_OAUTH_APPLE_TEAM_ID=
   MW_OAUTH_APPLE_KEY_ID=
   MW_OAUTH_APPLE_PRIVATE_KEY_PATH=/Users/<you>/.moonwalking/AuthKey_XXXXXXXXXX.p8
   ```

7. **Hide My Email.** People can give Apple a private relay address
   (`…@privaterelay.appleid.com`). Mail to those addresses, such as password
   resets and "provider linked" notices, is delivered only from senders you
   register. Under **Services → Sign in with Apple for Email Communication**,
   add the Gmail address the site sends from (`MW_AUTH_EMAIL_FROM`, or
   `MW_ALERT_EMAIL_FROM`).

Apple sends a person's name only the first time they sign in to BHABIT.
After that, only their Apple user ID and email come back.

## Turning it on (each step only with your yes)

1. Merge the branch to `main`.
2. On the Mac, in `~/moonwalking-server`: `git merge --ff-only origin/main`.
3. Install the backend requirements again. Apple's client secret is signed
   with `cryptography`, which is now listed in `backend/requirements.deploy.txt`.
   It is probably installed already, because `cdp-sdk` depends on it.
4. Add the variables above to `deploy/homeserver/.env`.
5. Rebuild the frontend (`npm run build` in `frontend`), then restart the
   backend (`launchctl kickstart -k gui/$(id -u)/net.bhabit.moonwalking-backend`).
6. Open `https://bhabit.net/login`. Only the configured providers show
   buttons. `GET /api/auth/oauth/providers` lists them too.

The database changes happen automatically at startup: a `user_identities`
table, an `oauth_pending_flows` table and a `has_password` column on `users`.
Existing accounts keep working as before.

## How accounts are matched

- A provider login that is already linked signs in to its account.
- Otherwise, if the provider says the email is **verified** and it matches
  an existing BHABIT account, the provider is linked to that account. The
  account gets an email saying so.
- Otherwise, with a verified email, a new account is created. It has no
  password until the person uses "Forgot password".
- A provider email that is not verified is never linked and never creates
  an account.
- The portfolio owner's account (`COINBASE_PORTFOLIO_OWNER_EMAIL`) is never
  linked automatically. Sign in with your password, then use **Settings →
  Sign-in options → Link**.

Under **Settings → Sign-in options**, signed-in people can link and remove
providers. Removing one is refused if it would leave the account with no
way to sign in: no password, no other provider and no passkey.

## Notes

- **Do not merge or switch this on until email sign-up verifies the
  address.** Today anyone can sign up with someone else's email. If the real
  owner later uses Google with that email, Google says it is verified, so it
  links to the account the first person created, and that person knows its
  password. The link notice email warns the owner but does not stop it.
- When the passkey branch (`Allen/cranky-chaum-26a614`) is merged, passkeys
  already count as a way to sign in for the unlink check. Its "delete
  passkey" route should also call `sign_in_method_count` before deleting,
  for accounts that have no password.
- PKCE is used for Google and GitHub. Apple doesn't advertise PKCE, so
  Apple relies on the state check plus an id_token nonce.
