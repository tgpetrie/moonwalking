import { useEffect, useState } from "react";
import { getBackendBase } from "../config/api.js";

// Sign in with Google, GitHub and Apple. The server lists only the providers
// it has credentials for, so an unconfigured provider never shows a button.

const PROVIDER_ORDER = ["google", "github", "apple"];
const PROVIDER_LABELS = { google: "Google", github: "GitHub", apple: "Apple" };

const ERROR_MESSAGES = {
  state_mismatch: "That sign-in took too long or was opened in another browser. Try again.",
  cancelled: "Sign-in was cancelled.",
  email_not_verified:
    "That account has no verified email address. Verify it with the provider, or use email and password.",
  link_from_settings:
    "For this account, sign in with your password first, then link it under Settings.",
  provider_already_linked:
    "Your account is already linked to a different login at that provider.",
  identity_in_use: "That login is already linked to another BHABIT account.",
  session_changed: "You were signed out before linking finished. Sign in and try again.",
  provider_error: "The provider could not complete the sign-in. Try again.",
  not_configured: "That sign-in option is not available.",
  rate_limited: "Too many attempts. Try again in a few minutes.",
};

export function oauthErrorMessage(code) {
  if (!code) return "";
  return ERROR_MESSAGES[code] || "Sign-in did not complete. Try again.";
}

async function request(path, options = {}) {
  const { method = "GET", body } = options;
  const init = { method, credentials: "include", headers: {} };
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const response = await fetch(`${getBackendBase()}${path}`, init);
  const contentType = response.headers.get("content-type") || "";
  const payload = contentType.includes("application/json") ? await response.json() : {};
  if (!response.ok) {
    throw new Error(payload?.error || `Request failed with status ${response.status}`);
  }
  return payload;
}

function sortProviders(list) {
  return [...(list || [])].sort(
    (a, b) => PROVIDER_ORDER.indexOf(a.id) - PROVIDER_ORDER.indexOf(b.id)
  );
}

function readQueryParam(name) {
  try {
    return new URLSearchParams(window.location.search).get(name) || "";
  } catch {
    return "";
  }
}

function clearQueryParams(names) {
  try {
    const url = new URL(window.location.href);
    let changed = false;
    names.forEach((name) => {
      if (url.searchParams.has(name)) {
        url.searchParams.delete(name);
        changed = true;
      }
    });
    if (changed) window.history.replaceState({}, "", `${url.pathname}${url.search}${url.hash}`);
  } catch {
    // Non-browser environments: nothing to clear.
  }
}

async function startProviderFlow(provider, intent) {
  const payload = await request(`/api/auth/oauth/${provider}/start`, {
    method: "POST",
    body: { intent },
  });
  if (!payload?.url) throw new Error("Sign-in could not start.");
  window.location.assign(payload.url);
}

export function ProviderLogo({ provider }) {
  if (provider === "google") {
    return (
      <svg className="mw-social-logo" viewBox="0 0 48 48" aria-hidden="true" focusable="false">
        <path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z" />
        <path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z" />
        <path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z" />
        <path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z" />
      </svg>
    );
  }
  if (provider === "github") {
    return (
      <svg className="mw-social-logo" viewBox="0 0 16 16" aria-hidden="true" focusable="false">
        <path
          fill="currentColor"
          d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"
        />
      </svg>
    );
  }
  if (provider === "apple") {
    return (
      <svg className="mw-social-logo" viewBox="0 0 814 1000" aria-hidden="true" focusable="false">
        <path
          fill="currentColor"
          d="M788.1 340.9c-5.8 4.5-108.2 62.2-108.2 190.5 0 148.4 130.3 200.9 134.2 202.2-.6 3.2-20.7 71.9-68.7 141.9-42.8 61.6-87.5 123.1-155.5 123.1s-85.5-39.5-164-39.5c-76.5 0-103.7 40.8-165.9 40.8s-105.6-57-155.5-127C46.7 790.7 0 663 0 541.8c0-194.4 126.4-297.5 250.8-297.5 66.1 0 121.2 43.4 162.7 43.4 39.5 0 101.1-46 176.3-46 28.5 0 130.9 2.6 198.3 99.2zm-234-181.5c31.1-36.9 53.1-88.1 53.1-139.3 0-7.1-.6-14.3-1.9-20.1-50.6 1.9-110.8 33.7-147.1 75.8-28.5 32.4-55.1 83.6-55.1 135.5 0 7.8 1.3 15.6 1.9 18.1 3.2.6 8.4 1.3 13.6 1.3 45.4 0 102.5-30.4 135.5-71.3z"
        />
      </svg>
    );
  }
  return null;
}

/**
 * Provider buttons for the login and sign-up pages. Renders nothing until the
 * server reports at least one configured provider.
 */
export function SocialSignIn({ mode = "login" }) {
  const [providers, setProviders] = useState([]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState(() => oauthErrorMessage(readQueryParam("oauth_error")));

  useEffect(() => {
    clearQueryParams(["oauth_error"]);
    let cancelled = false;
    request("/api/auth/oauth/providers")
      .then((payload) => {
        if (!cancelled) setProviders(sortProviders(payload?.providers));
      })
      .catch(() => {
        if (!cancelled) setProviders([]);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const verb = mode === "signup" ? "Sign up with" : "Sign in with";

  const handleClick = async (provider) => {
    setBusy(provider);
    setError("");
    try {
      await startProviderFlow(provider, "login");
    } catch (err) {
      setError(err.message || "Sign-in could not start.");
      setBusy("");
    }
  };

  if (!providers.length) {
    return error ? (
      <p className="mw-auth-feedback mw-auth-feedback--error" role="alert">
        {error}
      </p>
    ) : null;
  }

  return (
    <div className="mw-social-signin">
      <div className="mw-social-divider" role="separator">
        <span>or</span>
      </div>
      <div className="mw-social-list">
        {providers.map((provider) => (
          <button
            key={provider.id}
            type="button"
            className={`mw-social-button mw-social-button--${provider.id}`}
            onClick={() => handleClick(provider.id)}
            disabled={Boolean(busy)}
          >
            <ProviderLogo provider={provider.id} />
            <span>
              {busy === provider.id ? "Opening..." : `${verb} ${provider.label}`}
            </span>
          </button>
        ))}
      </div>
      {error ? (
        <p className="mw-auth-feedback mw-auth-feedback--error" role="alert">
          {error}
        </p>
      ) : null}
    </div>
  );
}

/**
 * Settings panel: linked providers, with Link and Remove. Removing is refused
 * by the server when it would leave the account with no way to sign in.
 */
export function LinkedSignInMethods() {
  const [state, setState] = useState({
    loading: true,
    identities: [],
    available: [],
    hasPassword: true,
  });
  const [busy, setBusy] = useState("");
  const [error, setError] = useState(() => oauthErrorMessage(readQueryParam("oauth_error")));
  const [notice, setNotice] = useState(() => {
    const linked = readQueryParam("linked");
    return PROVIDER_LABELS[linked] ? `${PROVIDER_LABELS[linked]} is linked.` : "";
  });

  const load = async () => {
    try {
      const payload = await request("/api/auth/identities");
      setState({
        loading: false,
        identities: payload?.identities || [],
        available: sortProviders(payload?.available),
        hasPassword: Boolean(payload?.hasPassword),
      });
    } catch (err) {
      setState((current) => ({ ...current, loading: false }));
      setError(err.message || "Could not load sign-in options.");
    }
  };

  useEffect(() => {
    clearQueryParams(["oauth_error", "linked"]);
    load();
  }, []);

  const linkedByProvider = Object.fromEntries(
    state.identities.map((identity) => [identity.provider, identity])
  );
  // Linked providers stay listed (so they can be removed) even if the server
  // has since lost that provider's credentials.
  const rows = sortProviders([
    ...state.available,
    ...state.identities
      .filter((identity) => !state.available.some((p) => p.id === identity.provider))
      .map((identity) => ({ id: identity.provider, label: identity.label })),
  ]);

  const handleLink = async (provider) => {
    setBusy(provider);
    setError("");
    setNotice("");
    try {
      await startProviderFlow(provider, "link");
    } catch (err) {
      setError(err.message || "Linking could not start.");
      setBusy("");
    }
  };

  const handleUnlink = async (provider) => {
    setBusy(provider);
    setError("");
    setNotice("");
    try {
      await request(`/api/auth/identities/${provider}`, { method: "DELETE" });
      await load();
    } catch (err) {
      setError(err.message || "Could not remove that sign-in option.");
    } finally {
      setBusy("");
    }
  };

  if (state.loading) return null;
  if (!rows.length && !error) return null;

  return (
    <article className="mw-panel mw-linked-signin">
      <div className="mw-panel__header">
        <div>
          <h3>Sign-in options</h3>
          <span>
            {state.hasPassword
              ? "Email and password, plus any provider you link."
              : "No password set. Use Forgot password on the login page to add one."}
          </span>
        </div>
      </div>
      <div className="mw-session-list">
        {rows.map((provider) => {
          const linked = linkedByProvider[provider.id];
          return (
            <div key={provider.id} className="mw-session-row mw-linked-signin__row">
              <div className="mw-linked-signin__name">
                <ProviderLogo provider={provider.id} />
                <div>
                  <strong>{provider.label}</strong>
                  <span>{linked ? linked.email || "Linked" : "Not linked"}</span>
                </div>
              </div>
              {linked ? (
                <button
                  type="button"
                  className="mw-button mw-button--sm mw-button--ghost"
                  onClick={() => handleUnlink(provider.id)}
                  disabled={Boolean(busy)}
                  aria-label={`Remove ${provider.label}`}
                >
                  {busy === provider.id ? "Removing..." : "Remove"}
                </button>
              ) : (
                <button
                  type="button"
                  className="mw-social-button mw-social-button--compact"
                  onClick={() => handleLink(provider.id)}
                  disabled={Boolean(busy)}
                  aria-label={`Link ${provider.label}`}
                >
                  {busy === provider.id ? "Opening..." : "Link"}
                </button>
              )}
            </div>
          );
        })}
      </div>
      {notice ? <p className="mw-auth-feedback">{notice}</p> : null}
      {error ? (
        <p className="mw-auth-feedback mw-auth-feedback--error" role="alert">
          {error}
        </p>
      ) : null}
    </article>
  );
}

export default SocialSignIn;
