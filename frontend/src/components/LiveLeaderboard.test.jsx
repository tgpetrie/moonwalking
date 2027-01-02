import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import LiveLeaderboard from "./LiveLeaderboard.jsx";

const coin = (over) => ({
  symbol: "AAA", live_rank: 1, universe_size: 300, live_score: 84, live_label: "Leading",
  data_quality: 90, observed_inputs: 6, expected_inputs: 6, live_reasons: [], live_risks: [], ...over,
});

describe("LiveLeaderboard", () => {
  it("calls the top of the ranking extended, unproven, folded and open", () => {
    render(<LiveLeaderboard items={[coin(), coin({ symbol: "BBB", live_rank: 2, live_score: 70, live_label: "Strong" })]} />);
    const row = screen.getByText("AAA").closest("button");
    expect(row).toHaveTextContent("Extended, unproven");
    expect(screen.getByText("BBB").closest("button")).toHaveTextContent("Strong");

    fireEvent.click(row);
    expect(screen.getAllByText(/Extended, unproven/)).toHaveLength(2);
    expect(screen.queryByText(/Leading|Hot right now/i)).not.toBeInTheDocument();
  });
});
