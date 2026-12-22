import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Telemetry, feedStatus } from "./Desk.jsx";

describe("Telemetry", () => {
  it("calls a just-built portfolio answer live even though it carries age_seconds", () => {
    render(<Telemetry snapshot={{ status: "live", cache: "fresh", age_seconds: 0 }} />);
    expect(screen.getByText(/LIVE/)).toBeInTheDocument();
  });

  it("calls an answer from the server's saved copy cached", () => {
    render(<Telemetry snapshot={{ status: "live", cache: "background", age_seconds: 90 }} />);
    expect(screen.getByText("CACHED 1m")).toBeInTheDocument();
    expect(screen.queryByText(/LIVE/)).not.toBeInTheDocument();
  });

  it("drops off LIVE to DEGRADED while refreshes are failing", () => {
    render(<Telemetry snapshot={{ status: "live", cache: "fresh", age_seconds: 0 }} failing />);
    expect(screen.getByText(/^DEGRADED/)).toBeInTheDocument();
    expect(screen.queryByText(/LIVE/)).not.toBeInTheDocument();
  });

  it("calls an answer past fifteen minutes stale and no answer unavailable", () => {
    const { unmount } = render(<Telemetry snapshot={{ status: "live", cache: "fresh", age_seconds: 1200 }} />);
    expect(screen.getByText("STALE 20m")).toBeInTheDocument();
    unmount();
    render(<Telemetry snapshot={null} />);
    expect(screen.getByText("UNAVAILABLE")).toBeInTheDocument();
  });
});

describe("feedStatus", () => {
  it("lets the strongest true claim win", () => {
    expect(feedStatus({ hasData: false, failing: true })).toBe("UNAVAILABLE");
    expect(feedStatus({ hasData: true, failing: true, cached: true, ageSeconds: 5000 })).toBe("DEGRADED");
    expect(feedStatus({ hasData: true, cached: true, ageSeconds: 901 })).toBe("STALE");
    expect(feedStatus({ hasData: true, stale: true })).toBe("STALE");
    expect(feedStatus({ hasData: true, cached: true, ageSeconds: 60 })).toBe("CACHED");
    expect(feedStatus({ hasData: true, ageSeconds: 0 })).toBe("LIVE");
  });
});
