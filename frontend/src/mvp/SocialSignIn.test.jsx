import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LinkedSignInMethods, SocialSignIn, oauthErrorMessage } from "./SocialSignIn.jsx";

vi.mock("../config/api.js", () => ({ getBackendBase: () => "" }));

function jsonResponse(body, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: () => "application/json" },
    json: async () => body,
  };
}

let routes;
let calls;

beforeEach(() => {
  routes = {};
  calls = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url, init = {}) => {
      const method = init.method || "GET";
      calls.push({ url, method, body: init.body ? JSON.parse(init.body) : undefined });
      const handler = routes[`${method} ${url}`];
      if (!handler) throw new Error(`unexpected ${method} ${url}`);
      return typeof handler === "function" ? handler() : handler;
    })
  );
  window.history.replaceState({}, "", "/login");
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("SocialSignIn", () => {
  it("shows a button only for configured providers, in a fixed order", async () => {
    routes["GET /api/auth/oauth/providers"] = jsonResponse({
      providers: [
        { id: "apple", label: "Apple" },
        { id: "google", label: "Google" },
      ],
    });
    render(<SocialSignIn mode="login" />);

    const buttons = await screen.findAllByRole("button");
    expect(buttons.map((b) => b.textContent)).toEqual([
      "Sign in with Google",
      "Sign in with Apple",
    ]);
    expect(screen.queryByText(/GitHub/)).toBeNull();
    expect(buttons[0].querySelector("svg")).not.toBeNull();
  });

  it("renders nothing when no provider is configured", async () => {
    routes["GET /api/auth/oauth/providers"] = jsonResponse({ providers: [] });
    const { container } = render(<SocialSignIn mode="login" />);
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(container.innerHTML).toBe("");
  });

  it("uses sign-up wording on the sign-up page", async () => {
    routes["GET /api/auth/oauth/providers"] = jsonResponse({
      providers: [{ id: "github", label: "GitHub" }],
    });
    render(<SocialSignIn mode="signup" />);
    expect(await screen.findByRole("button", { name: "Sign up with GitHub" })).toBeTruthy();
  });

  it("starts the flow with a POST and goes to the provider", async () => {
    routes["GET /api/auth/oauth/providers"] = jsonResponse({
      providers: [{ id: "google", label: "Google" }],
    });
    routes["POST /api/auth/oauth/google/start"] = jsonResponse({
      url: "https://accounts.google.com/o/oauth2/v2/auth?state=abc",
    });
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign, search: "", href: "http://localhost/login" });

    render(<SocialSignIn mode="login" />);
    fireEvent.click(await screen.findByRole("button", { name: "Sign in with Google" }));

    await waitFor(() =>
      expect(assign).toHaveBeenCalledWith("https://accounts.google.com/o/oauth2/v2/auth?state=abc")
    );
    const start = calls.find((c) => c.method === "POST");
    expect(start.body).toEqual({ intent: "login" });
  });

  it("shows the error the callback sent back, then clears it from the address", async () => {
    window.history.replaceState({}, "", "/login?oauth_error=email_not_verified");
    routes["GET /api/auth/oauth/providers"] = jsonResponse({
      providers: [{ id: "google", label: "Google" }],
    });
    render(<SocialSignIn mode="login" />);

    expect(await screen.findByRole("alert")).toHaveTextContent(/no verified email/);
    expect(window.location.search).toBe("");
  });

  it("maps unknown error codes to a generic message", () => {
    expect(oauthErrorMessage("weird")).toMatch(/did not complete/);
    expect(oauthErrorMessage("")).toBe("");
  });
});

describe("LinkedSignInMethods", () => {
  const identities = (list, extra = {}) =>
    jsonResponse({
      identities: list,
      hasPassword: true,
      passkeys: 0,
      available: [
        { id: "google", label: "Google" },
        { id: "github", label: "GitHub" },
      ],
      ...extra,
    });

  it("lists linked and linkable providers", async () => {
    window.history.replaceState({}, "", "/app/settings");
    routes["GET /api/auth/identities"] = identities([
      { provider: "github", label: "GitHub", email: "octo@example.com" },
    ]);
    render(<LinkedSignInMethods />);

    expect(await screen.findByText("octo@example.com")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove GitHub" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Link Google" })).toBeTruthy();
  });

  it("starts a link flow", async () => {
    window.history.replaceState({}, "", "/app/settings");
    routes["GET /api/auth/identities"] = identities([]);
    routes["POST /api/auth/oauth/google/start"] = jsonResponse({ url: "https://accounts.google.com/x" });
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign, search: "", href: "http://localhost/app/settings" });

    render(<LinkedSignInMethods />);
    fireEvent.click(await screen.findByRole("button", { name: "Link Google" }));

    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://accounts.google.com/x"));
    expect(calls.find((c) => c.method === "POST").body).toEqual({ intent: "link" });
  });

  it("removes a provider and reloads the list", async () => {
    window.history.replaceState({}, "", "/app/settings");
    let linked = [{ provider: "google", label: "Google", email: "pat@example.com" }];
    routes["GET /api/auth/identities"] = () => identities(linked);
    routes["DELETE /api/auth/identities/google"] = () => {
      linked = [];
      return jsonResponse({ ok: true, identities: [] });
    };
    render(<LinkedSignInMethods />);

    fireEvent.click(await screen.findByRole("button", { name: "Remove Google" }));

    expect(await screen.findByRole("button", { name: "Link Google" })).toBeTruthy();
  });

  it("shows the server's refusal when removing the last way in", async () => {
    window.history.replaceState({}, "", "/app/settings");
    routes["GET /api/auth/identities"] = identities(
      [{ provider: "google", label: "Google", email: "pat@example.com" }],
      { hasPassword: false }
    );
    routes["DELETE /api/auth/identities/google"] = jsonResponse(
      { error: "This is your only way to sign in." },
      409
    );
    render(<LinkedSignInMethods />);

    expect(await screen.findByText(/No password set/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Remove Google" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This is your only way to sign in.");
    expect(screen.getByRole("button", { name: "Remove Google" })).toBeTruthy();
  });

  it("confirms a link that just finished", async () => {
    window.history.replaceState({}, "", "/app/settings?linked=github");
    routes["GET /api/auth/identities"] = identities([
      { provider: "github", label: "GitHub", email: "octo@example.com" },
    ]);
    render(<LinkedSignInMethods />);
    expect(await screen.findByText("GitHub is linked.")).toBeTruthy();
    expect(window.location.search).toBe("");
  });

  it("renders nothing when no provider is configured or linked", async () => {
    window.history.replaceState({}, "", "/app/settings");
    routes["GET /api/auth/identities"] = jsonResponse({
      identities: [],
      hasPassword: true,
      passkeys: 0,
      available: [],
    });
    const { container } = render(<LinkedSignInMethods />);
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(container.innerHTML).toBe("");
  });
});
