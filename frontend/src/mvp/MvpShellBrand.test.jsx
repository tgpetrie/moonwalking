import React from "react";
import { render, screen, cleanup, within, waitFor } from "@testing-library/react";
import { vi, beforeEach, afterEach, expect, test } from "vitest";
import MvpApp from "./MvpApp.jsx";

vi.mock("../context/DataContext.jsx", () => ({
  DataProvider: ({ children }) => children,
  useData: () => ({ connectionStatus: "LIVE", loading: false, data: {} }),
}));

beforeEach(() => {
  window.history.replaceState({}, "", "/login");
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
    ok: true, status: 200, json: async () => ({ authenticated: false }),
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

test("the login page uses the dashboard's BHABIT top bar, not the old Moonwalking header", async () => {
  const { container } = render(<MvpApp />);
  await waitFor(() => expect(screen.getByRole("heading", { level: 1 })).toBeTruthy());

  const bar = container.querySelector("header.bh-topbar.bh-topbar--unified");
  expect(bar).not.toBeNull();
  expect(within(bar).getByRole("link", { name: "BHABIT home" }).getAttribute("href")).toBe("/");
  const nav = within(bar).getByRole("navigation", { name: "Primary" });
  expect(within(nav).getByRole("link", { name: "Live Tape" }).getAttribute("href")).toBe("/");
  expect(within(bar).getByRole("link", { name: "Log in" }).getAttribute("aria-current")).toBe("page");

  expect(container.textContent).not.toMatch(/moonwalking/i);
  expect(container.querySelector(".mw-logo-mark")).toBeNull();
});
