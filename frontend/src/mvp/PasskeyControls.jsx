import { useCallback, useEffect, useRef, useState } from "react";
import {
  conditionalMediationAvailable,
  describePasskeyError,
  guessDeviceName,
  passkeysSupported,
  registerPasskey,
  signInWithPasskey,
} from "./passkeys.js";

function formatWhen(value) {
  if (!value) return "Never";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "Unknown";
  return parsed.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

/**
 * "Sign in with a passkey" for the login page.
 *
 * Where the browser supports it, a conditional (autofill) request starts on
 * mount, so saved passkeys appear in the email field's suggestions. The
 * button aborts that request and runs a normal modal one. Renders nothing in
 * browsers without WebAuthn.
 */
export function PasskeySignIn({ request, onSignedIn }) {
  const [supported] = useState(() => passkeysSupported());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const conditionalRef = useRef(null);
  const onSignedInRef = useRef(onSignedIn);
  onSignedInRef.current = onSignedIn;

  useEffect(() => {
    if (!supported) return undefined;
    let cancelled = false;
    const controller = new AbortController();
    conditionalRef.current = controller;
    (async () => {
      if (!(await conditionalMediationAvailable()) || cancelled) return;
      try {
        const payload = await signInWithPasskey(request, {
          mediation: "conditional",
          signal: controller.signal,
        });
        if (!cancelled) onSignedInRef.current?.(payload);
      } catch (err) {
        // Aborted by the button or by leaving the page; nothing to report.
        // Anything else is surfaced only when the person acts.
        if (!cancelled && err?.name !== "AbortError" && err?.name !== "NotAllowedError") {
          setError(describePasskeyError(err));
        }
      }
    })();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [request, supported]);

  const handleClick = async () => {
    conditionalRef.current?.abort();
    setBusy(true);
    setError("");
    try {
      const payload = await signInWithPasskey(request);
      onSignedInRef.current?.(payload);
    } catch (err) {
      setError(describePasskeyError(err));
    } finally {
      setBusy(false);
    }
  };

  if (!supported) return null;
  return (
    <div className="mw-passkey-signin">
      <div className="mw-auth-divider" role="separator">
        <span>or</span>
      </div>
      <button
        type="button"
        className="mw-button mw-button--ghost mw-button--block"
        onClick={handleClick}
        disabled={busy}
      >
        {busy ? "Waiting for passkey..." : "Sign in with a passkey"}
      </button>
      {error ? <p className="mw-auth-feedback mw-auth-feedback--error">{error}</p> : null}
    </div>
  );
}

/** Settings panel: list, add and remove the signed-in user's passkeys. */
export function PasskeyPanel({ request }) {
  const [supported] = useState(() => passkeysSupported());
  const [items, setItems] = useState([]);
  const [loaded, setLoaded] = useState(false);
  const [name, setName] = useState(() => guessDeviceName());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    try {
      const payload = await request("/api/auth/passkeys");
      setItems(Array.isArray(payload?.passkeys) ? payload.passkeys : []);
    } catch (err) {
      setError(err?.message || "Could not load passkeys.");
    } finally {
      setLoaded(true);
    }
  }, [request]);

  useEffect(() => {
    load();
  }, [load]);

  const handleAdd = async () => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const created = await registerPasskey(request, name.trim());
      setItems((current) => [...current, created]);
      setNotice(`Added "${created.name}". You can now sign in with it.`);
    } catch (err) {
      setError(describePasskeyError(err, "Could not add the passkey."));
    } finally {
      setBusy(false);
    }
  };

  const handleRemove = async (item) => {
    if (typeof window !== "undefined" && !window.confirm(`Remove the passkey "${item.name}"?`)) {
      return;
    }
    setError("");
    setNotice("");
    try {
      await request(`/api/auth/passkeys/${encodeURIComponent(item.id)}`, { method: "DELETE" });
      setItems((current) => current.filter((entry) => entry.id !== item.id));
      setNotice(
        `Removed "${item.name}". Also delete it from your device or password manager so it stops being offered.`
      );
    } catch (err) {
      setError(err?.message || "Could not remove the passkey.");
    }
  };

  return (
    <article className="mw-panel">
      <div className="mw-panel__header">
        <div>
          <h3>Passkeys</h3>
          <span>Sign in with your fingerprint, face or device PIN, without a password.</span>
        </div>
      </div>

      <div className="mw-session-list">
        {loaded && !items.length ? (
          <p className="mw-auth-feedback">No passkeys yet.</p>
        ) : null}
        {items.map((item) => (
          <div key={item.id} className="mw-session-row">
            <div>
              <strong>{item.name}</strong>
              <span>
                Added {formatWhen(item.createdAt)} · Last used {formatWhen(item.lastUsedAt)}
              </span>
            </div>
            <button
              type="button"
              className="mw-button mw-button--ghost"
              onClick={() => handleRemove(item)}
            >
              Remove
            </button>
          </div>
        ))}
      </div>

      {supported ? (
        <div className="mw-passkey-add">
          <label className="mw-field">
            <span>Passkey name</span>
            <input
              type="text"
              maxLength={60}
              placeholder="e.g. MacBook, iPhone"
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          </label>
          <button
            type="button"
            className="mw-button mw-button--primary mw-button--block"
            onClick={handleAdd}
            disabled={busy}
          >
            {busy ? "Waiting for your device..." : "Add a passkey"}
          </button>
        </div>
      ) : (
        <p className="mw-auth-feedback">This browser does not support passkeys.</p>
      )}
      {notice ? <p className="mw-auth-feedback">{notice}</p> : null}
      {error ? <p className="mw-auth-feedback mw-auth-feedback--error">{error}</p> : null}
    </article>
  );
}
