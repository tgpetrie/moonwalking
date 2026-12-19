// Browser side of passkey (WebAuthn) sign-in.
//
// The backend sends WebAuthn options as JSON with base64url strings for every
// binary field, and expects the resulting credential back in the same shape.
// Modern browsers convert both ways natively (parse*OptionsFromJSON and
// credential.toJSON()); the manual conversions below cover the rest.

export function passkeysSupported() {
  return (
    typeof window !== "undefined" &&
    typeof window.PublicKeyCredential === "function" &&
    typeof navigator !== "undefined" &&
    typeof navigator.credentials?.get === "function" &&
    typeof navigator.credentials?.create === "function"
  );
}

export async function conditionalMediationAvailable() {
  if (!passkeysSupported()) return false;
  const check = window.PublicKeyCredential.isConditionalMediationAvailable;
  if (typeof check !== "function") return false;
  try {
    return Boolean(await check.call(window.PublicKeyCredential));
  } catch (_error) {
    return false;
  }
}

export function base64urlToBuffer(value) {
  const base64 = String(value || "").replace(/-/g, "+").replace(/_/g, "/");
  const padded = base64 + "=".repeat((4 - (base64.length % 4)) % 4);
  const binary = atob(padded);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return bytes.buffer;
}

export function bufferToBase64url(buffer) {
  const bytes = buffer instanceof ArrayBuffer ? new Uint8Array(buffer) : new Uint8Array(buffer.buffer, buffer.byteOffset, buffer.byteLength);
  let binary = "";
  for (let i = 0; i < bytes.length; i += 1) binary += String.fromCharCode(bytes[i]);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function descriptorsFromJSON(list) {
  return (list || []).map((item) => ({ ...item, id: base64urlToBuffer(item.id) }));
}

export function creationOptionsFromJSON(json) {
  const parse = window.PublicKeyCredential?.parseCreationOptionsFromJSON;
  if (typeof parse === "function") return parse.call(window.PublicKeyCredential, json);
  return {
    ...json,
    challenge: base64urlToBuffer(json.challenge),
    user: { ...json.user, id: base64urlToBuffer(json.user.id) },
    excludeCredentials: descriptorsFromJSON(json.excludeCredentials),
  };
}

export function requestOptionsFromJSON(json) {
  const parse = window.PublicKeyCredential?.parseRequestOptionsFromJSON;
  if (typeof parse === "function") return parse.call(window.PublicKeyCredential, json);
  const options = { ...json, challenge: base64urlToBuffer(json.challenge) };
  if (json.allowCredentials) options.allowCredentials = descriptorsFromJSON(json.allowCredentials);
  return options;
}

export function credentialToJSON(credential) {
  if (typeof credential?.toJSON === "function") {
    try {
      return credential.toJSON();
    } catch (_error) {
      // Some password-manager shims expose a toJSON that throws; fall through.
    }
  }
  const response = credential.response;
  const json = {
    id: credential.id,
    rawId: bufferToBase64url(credential.rawId),
    type: credential.type,
    authenticatorAttachment: credential.authenticatorAttachment || undefined,
    clientExtensionResults: credential.getClientExtensionResults?.() || {},
    response: { clientDataJSON: bufferToBase64url(response.clientDataJSON) },
  };
  if (response.attestationObject) {
    json.response.attestationObject = bufferToBase64url(response.attestationObject);
    json.response.transports = response.getTransports?.() || [];
  } else {
    json.response.authenticatorData = bufferToBase64url(response.authenticatorData);
    json.response.signature = bufferToBase64url(response.signature);
    if (response.userHandle) json.response.userHandle = bufferToBase64url(response.userHandle);
  }
  return json;
}

// Turn the DOMExceptions WebAuthn throws into something worth showing.
export function describePasskeyError(error, fallback = "Passkey sign-in failed.") {
  switch (error?.name) {
    case "NotAllowedError":
      return "The passkey request was cancelled or timed out.";
    case "InvalidStateError":
      return "This device already has a passkey for your account.";
    case "SecurityError":
      return "Passkeys are not allowed on this address. Use the site's normal web address.";
    case "NotSupportedError":
      return "This device cannot create a passkey.";
    default:
      return error?.message || fallback;
  }
}

// `request` is the app's JSON fetch helper: request(path, { method, body }).

export async function signInWithPasskey(request, { mediation, signal } = {}) {
  const optionsJSON = await request("/api/auth/passkeys/login/begin", { method: "POST" });
  const getOptions = { publicKey: requestOptionsFromJSON(optionsJSON) };
  if (mediation) getOptions.mediation = mediation;
  if (signal) getOptions.signal = signal;
  const credential = await navigator.credentials.get(getOptions);
  if (!credential) throw new Error("No passkey was selected.");
  return request("/api/auth/passkeys/login/finish", {
    method: "POST",
    body: { credential: credentialToJSON(credential) },
  });
}

export async function registerPasskey(request, name) {
  const optionsJSON = await request("/api/auth/passkeys/register/begin", { method: "POST" });
  const credential = await navigator.credentials.create({
    publicKey: creationOptionsFromJSON(optionsJSON),
  });
  if (!credential) throw new Error("No passkey was created.");
  const payload = await request("/api/auth/passkeys/register/finish", {
    method: "POST",
    body: { credential: credentialToJSON(credential), name },
  });
  return payload.passkey;
}

export function guessDeviceName() {
  if (typeof navigator === "undefined") return "";
  const ua = navigator.userAgent || "";
  if (/iPhone/.test(ua)) return "iPhone";
  if (/iPad/.test(ua)) return "iPad";
  if (/Android/.test(ua)) return "Android phone";
  if (/Macintosh|Mac OS X/.test(ua)) return "Mac";
  if (/Windows/.test(ua)) return "Windows PC";
  if (/Linux/.test(ua)) return "Linux computer";
  return "";
}
