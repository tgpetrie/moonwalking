import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Telemetry } from "./Desk.jsx";

describe("Telemetry", () => {
  it("calls a just-built portfolio answer live even though it carries age_seconds", () => {
    render(<Telemetry snapshot={{ status: "live", cache: "fresh", age_seconds: 0 }} />);
    expect(screen.getByText(/LIVE/)).toBeInTheDocument();
  });

  it("calls an answer from the server's saved copy cached", () => {
    render(<Telemetry snapshot={{ status: "live", cache: "background", age_seconds: 90 }} />);
    expect(screen.getByText(/Cached/)).toBeInTheDocument();
    expect(screen.queryByText(/LIVE/)).not.toBeInTheDocument();
  });
});
