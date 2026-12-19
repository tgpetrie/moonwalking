import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  base64urlToBuffer,
  bufferToBase64url,
  credentialToJSON,
  describePasskeyError,
  passkeysSupported,
  requestOptionsFromJSON,
  signInWithPasskey,
} from "./passkeys.js";
import { PasskeyPanel, PasskeySignIn } from "./PasskeyControls.jsx";

const bytes = (...values) => new Uint8Array(values).buffer;

function installWebAuthn({ get, create } = {}) {
  const PublicKeyCredential = function PublicKeyCredential() {};
  PublicKeyCredential.isConditionalMediationAvailable = async () => false;
  window.PublicKeyCredential = PublicKeyCredential;
  Object.defineProperty(navigator, "credentials", {
    configurable: true,
    value: { get: get || vi.fn(), create: create || vi.fn() },
  });
}

afterEach(() => {
  delete window.PublicKeyCredential;
  delete navigator.credentials;
  vi.restoreAllMocks();
});

describe("base64url", () => {
  it("round-trips bytes without padding", () => {
    const encoded = bufferToBase64url(bytes(251, 255, 0, 1));
    expect(encoded).toBe("-_8AAQ");
    expect(Array.from(new Uint8Array(base64urlToBuffer(encoded)))).toEqual([251, 255, 0, 1]);
  });
});

describe("option and credential conversion", () => {
  it("decodes the challenge and allowed credential ids", () => {
    const options = requestOptionsFromJSON({
      challenge: "AQID",
      rpId: "bhabit.net",
      allowCredentials: [{ id: "BAU", type: "public-key" }],
    });
    expect(Array.from(new Uint8Array(options.challenge))).toEqual([1, 2, 3]);
    expect(Array.from(new Uint8Array(options.allowCredentials[0].id))).toEqual([4, 5]);
    expect(options.rpId).toBe("bhabit.net");
  });

  it("serialises an assertion when the browser has no toJSON", () => {
    const json = credentialToJSON({
      id: "AQ",
      rawId: bytes(1),
      type: "public-key",
      getClientExtensionResults: () => ({}),
      response: {
        clientDataJSON: bytes(2),
        authenticatorData: bytes(3),
        signature: bytes(4),
        userHandle: bytes(5),
      },
    });
    expect(json).toMatchObject({
      id: "AQ",
      rawId: "AQ",
      response: { clientDataJSON: "Ag", authenticatorData: "Aw", signature: "BA", userHandle: "BQ" },
    });
  });

  it("explains a cancelled prompt", () => {
    expect(describePasskeyError({ name: "NotAllowedError" })).toMatch(/cancelled/);
  });
});

describe("signInWithPasskey", () => {
  it("begins, asks the browser, and finishes with the credential", async () => {
    const credential = { toJSON: () => ({ id: "AQ", rawId: "AQ" }) };
    const get = vi.fn().mockResolvedValue(credential);
    installWebAuthn({ get });
    const request = vi
      .fn()
      .mockResolvedValueOnce({ challenge: "AQID", rpId: "localhost" })
      .mockResolvedValueOnce({ authenticated: true });

    const result = await signInWithPasskey(request);

    expect(result).toEqual({ authenticated: true });
    expect(request).toHaveBeenNthCalledWith(1, "/api/auth/passkeys/login/begin", { method: "POST" });
    expect(request).toHaveBeenNthCalledWith(2, "/api/auth/passkeys/login/finish", {
      method: "POST",
      body: { credential: { id: "AQ", rawId: "AQ" } },
    });
    expect(get.mock.calls[0][0].publicKey.rpId).toBe("localhost");
  });
});

describe("PasskeySignIn", () => {
  it("renders nothing when the browser has no WebAuthn", () => {
    expect(passkeysSupported()).toBe(false);
    const { container } = render(<PasskeySignIn request={vi.fn()} onSignedIn={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("signs in from the button", async () => {
    installWebAuthn({ get: vi.fn().mockResolvedValue({ toJSON: () => ({ id: "AQ" }) }) });
    const request = vi
      .fn()
      .mockResolvedValueOnce({ challenge: "AQID" })
      .mockResolvedValueOnce({ authenticated: true, user: { email: "a@example.com" } });
    const onSignedIn = vi.fn();
    render(<PasskeySignIn request={request} onSignedIn={onSignedIn} />);

    fireEvent.click(screen.getByRole("button", { name: "Sign in with a passkey" }));
    await waitFor(() =>
      expect(onSignedIn).toHaveBeenCalledWith({ authenticated: true, user: { email: "a@example.com" } })
    );
  });
});

describe("PasskeyPanel", () => {
  it("lists passkeys and removes one", async () => {
    installWebAuthn();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const request = vi.fn(async (path, options) => {
      if (path === "/api/auth/passkeys") {
        return {
          passkeys: [{ id: 3, name: "MacBook", createdAt: "2026-12-19T00:00:00Z", lastUsedAt: null }],
        };
      }
      if (options?.method === "DELETE") return { ok: true };
      throw new Error(`unexpected ${path}`);
    });
    render(<PasskeyPanel request={request} />);

    expect(await screen.findByText("MacBook")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add a passkey" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(screen.queryByText("MacBook")).not.toBeInTheDocument());
    expect(request).toHaveBeenCalledWith("/api/auth/passkeys/3", { method: "DELETE" });
  });

  it("hides Add when the browser has no WebAuthn", async () => {
    render(<PasskeyPanel request={vi.fn().mockResolvedValue({ passkeys: [] })} />);
    expect(await screen.findByText("No passkeys yet.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add a passkey" })).not.toBeInTheDocument();
    expect(screen.getByText("This browser does not support passkeys.")).toBeInTheDocument();
  });
});
