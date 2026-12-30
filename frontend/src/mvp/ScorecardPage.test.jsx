import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ScorecardPage from "./ScorecardPage.jsx";
import { fetchScorecardAlerts } from "./portfolioApi.js";

vi.mock("./portfolioApi.js", () => ({ fetchScorecardAlerts: vi.fn(), fetchPastAlerts: vi.fn() }));

const at = (day, hour) => new Date(2027, 0, day, hour).getTime() / 1000;
const alerts = Array.from({ length: 30 }, (_, i) => ({
  ts: at(1 + (i % 5), 1 + Math.floor(i / 5)), symbol: "AAA", kind: "sharp_rise", count: 1, small: false,
  price: 100, price_after: i < 6 ? 101 : 99, move_pct: i < 6 ? 1 : -1,
})).reverse();

// The braces matter: a returned function would be run as a cleanup.
beforeEach(() => { fetchScorecardAlerts.mockReset(); });

describe("ScorecardPage", () => {
  it("says which way each kind leans, with its numbers beside an ordinary hour", async () => {
    fetchScorecardAlerts.mockResolvedValue({ alerts, usual: { AAA: { up: 50, down: 50, size: 0.4 } }, waiting: 0 });
    render(<ScorecardPage />);

    const row = within(await screen.findByRole("listitem"));
    expect(row.getByRole("heading", { name: "Sharp rise" })).toBeInTheDocument();
    expect(row.getByText("30 alerts")).toBeInTheDocument();
    expect(row.getByText("Tends to give it back")).toBeInTheDocument();
    expect(row.getByText("Swings 2.5× an ordinary hour")).toBeInTheDocument();
    expect(row.getByText("20%")).toBeInTheDocument();
    expect(row.getByText("ordinary hour 50%")).toBeInTheDocument();
    expect(row.getByText("-1.00%")).toBeInTheDocument();
    expect(fetchScorecardAlerts).toHaveBeenCalledWith(14);
  });

  it("names kinds with too little to judge in one line, not a row each", async () => {
    const rare = { ts: at(1, 12), symbol: "AAA", kind: "support_held", count: 1, small: false, price: 100, price_after: 101, move_pct: 1 };
    fetchScorecardAlerts.mockResolvedValue({ alerts: [rare, ...alerts], usual: { AAA: { up: 50, down: 50, size: 1 } }, waiting: 0 });
    render(<ScorecardPage />);

    expect(await screen.findByText("Too few to say yet:")).toBeInTheDocument();
    expect(screen.getByText(/Reclaimed support \(1 on 1 day\)/)).toBeInTheDocument();
    expect(screen.getAllByRole("listitem")).toHaveLength(1);
  });

  it("says it is still comparing while ordinary hours are on the way", async () => {
    fetchScorecardAlerts.mockResolvedValue({ alerts, usual: {}, waiting: 1 });
    render(<ScorecardPage />);

    expect(await screen.findByText("Comparing…")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Still getting ordinary hours for 1 coin…");
  });

  it("is the owner's only", async () => {
    fetchScorecardAlerts.mockRejectedValue(Object.assign(new Error("forbidden"), { status: 403 }));
    render(<ScorecardPage />);

    expect(await screen.findByText(/only the owner sees it/)).toBeInTheDocument();
  });
});
