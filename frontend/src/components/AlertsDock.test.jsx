import { render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mockData = vi.hoisted(() => ({ notifyEvents: [] }));
vi.mock("../context/DataContext", () => ({ useData: () => mockData }));

import AlertsDock from "./AlertsDock.jsx";

describe("AlertsDock browser pop-ups", () => {
  let sent;

  beforeEach(() => {
    sent = [];
    const store = new Map([["mw_browser_notifications_enabled", "1"]]);
    vi.stubGlobal("localStorage", {
      getItem: (key) => store.get(key) ?? null,
      setItem: (key, value) => store.set(key, String(value)),
    });
    class FakeNotification {
      static permission = "granted";
      constructor(title, options) { sent.push({ title, body: options.body }); }
    }
    vi.stubGlobal("Notification", FakeNotification);
  });

  afterEach(() => {
    mockData.notifyEvents = [];
    vi.unstubAllGlobals();
  });

  it("calls an event's points its priority, not a confidence", () => {
    mockData.notifyEvents = [{
      id: "e1", symbol: "AAA-USD", primary_state: "Breakout", confidence: 81, latest_transition_ts_ms: Date.now(),
    }];
    render(<AlertsDock />);
    expect(sent).toEqual([{ title: "Moonwalkings signal: AAA", body: "Breakout · priority 81" }]);
  });

  it("sends nothing when no event is allowed to notify", () => {
    render(<AlertsDock />);
    expect(sent).toEqual([]);
  });
});
