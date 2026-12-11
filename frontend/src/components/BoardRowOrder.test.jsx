import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import GainersTable1Min from "./GainersTable1Min.jsx";
import GainersTable3Min from "./GainersTable3Min.jsx";
import LosersTable3Min from "./LosersTable3Min.jsx";

vi.mock("framer-motion", async (importOriginal) => ({
  ...await importOriginal(),
  AnimatePresence: ({ children }) => children,
}));
vi.mock("../hooks/useDataFeed", () => ({ useDataFeed: () => ({ data: {}, isLoading: false }) }));
vi.mock("../hooks/useHybridLive", () => ({ useHybridLive: () => ({ data: {} }) }));
vi.mock("../context/WatchlistContext.jsx", () => ({ useWatchlist: () => ({ has: () => false }) }));
vi.mock("../hooks/useStructurePosture.js", () => ({
  useStructurePosture: () => null,
  postureFor: () => null,
}));
vi.mock("./TokenRowUnified", () => ({
  TokenRowUnified: ({ token, changeField }) => (
    <div data-testid="board-row">{token.symbol} {token[changeField]} {token.current_price}</div>
  ),
}));

const row = (symbol, percent, price) => ({
  symbol,
  price,
  current_price: price,
  change_1m: percent,
  change_3m: percent,
});
const displayedRows = () => screen.getAllByTestId("board-row").map((element) => element.textContent);
const waitForCadence = () => act(() => vi.advanceTimersByTime(1000));

describe.each([
  { board: "1M ignition", Table: GainersTable1Min, direction: 1 },
  { board: "3M gainers", Table: GainersTable3Min, direction: 1 },
  { board: "3M losers", Table: LosersTable3Min, direction: -1 },
])("$board row order", ({ Table, direction }) => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it("holds the committed order and updates row values while frozen, then sorts the latest rows on thaw", () => {
    const initial = [row("SOL", 4 * direction, 10), row("LINK", 2 * direction, 20)];
    const reordered = [row("LINK", 6 * direction, 21), row("SOL", 3 * direction, 11)];
    const { rerender } = render(<Table tokens={initial} />);
    expect(displayedRows()).toEqual([`SOL ${4 * direction} 10`, `LINK ${2 * direction} 20`]);

    // A pending cadence timer from the live render must also stop.
    rerender(<Table tokens={reordered} frozen />);
    waitForCadence();
    expect(displayedRows()).toEqual([`SOL ${3 * direction} 11`, `LINK ${6 * direction} 21`]);

    rerender(<Table tokens={reordered} frozen={false} />);
    waitForCadence();
    expect(displayedRows()).toEqual([`LINK ${6 * direction} 21`, `SOL ${3 * direction} 11`]);
  });

  it("keeps the last displayed rows through changes in membership while frozen", () => {
    const initial = [row("SOL", 4 * direction, 10), row("LINK", 2 * direction, 20)];
    const { rerender } = render(<Table tokens={initial} />);
    rerender(<Table tokens={[row("LINK", 3 * direction, 21)]} frozen />);
    waitForCadence();
    expect(displayedRows()).toEqual([`SOL ${4 * direction} 10`, `LINK ${3 * direction} 21`]);

    rerender(<Table tokens={[]} frozen />);
    expect(displayedRows()).toEqual([`SOL ${4 * direction} 10`, `LINK ${3 * direction} 21`]);

    const fresh = [row("ARB", 5 * direction, 30)];
    rerender(<Table tokens={fresh} frozen={false} />);
    expect(displayedRows()).toEqual([`ARB ${5 * direction} 30`]);
  });

  it("shows the first rows when they arrive already stale, then holds them", () => {
    const { rerender } = render(<Table tokens={[]} frozen />);
    rerender(<Table tokens={[row("SOL", 4 * direction, 10), row("LINK", 2 * direction, 20)]} frozen />);
    expect(displayedRows()).toEqual([`SOL ${4 * direction} 10`, `LINK ${2 * direction} 20`]);

    rerender(<Table tokens={[row("ARB", 9 * direction, 30)]} frozen />);
    waitForCadence();
    expect(displayedRows()).toEqual([`SOL ${4 * direction} 10`, `LINK ${2 * direction} 20`]);
  });

  it("shows replacement rows at once on thaw when the row count is unchanged", () => {
    const { rerender } = render(<Table tokens={[row("SOL", 4 * direction, 10)]} />);
    const next = [row("ARB", 5 * direction, 30)];
    rerender(<Table tokens={next} frozen />);
    rerender(<Table tokens={next} frozen={false} />);
    expect(displayedRows()).toEqual([`ARB ${5 * direction} 30`]);
  });

  it("restores the held order after the table is remounted while frozen", () => {
    const orderMemory = { current: null };
    const initial = [row("SOL", 4 * direction, 10), row("LINK", 2 * direction, 20)];
    const first = render(<Table tokens={initial} orderMemory={orderMemory} />);
    first.unmount();
    render(<Table tokens={[row("ARB", 9 * direction, 30)]} frozen orderMemory={orderMemory} />);
    expect(displayedRows()).toEqual([`SOL ${4 * direction} 10`, `LINK ${2 * direction} 20`]);
  });
});

describe("1M ignition expansion while frozen", () => {
  afterEach(cleanup);

  it("keeps Show more for retained rows when the stale input shrinks", () => {
    const many = Array.from({ length: 12 }, (_, i) => row(`C${i}`, 20 - i, i + 1));
    const { rerender } = render(<GainersTable1Min tokens={many} />);
    rerender(<GainersTable1Min tokens={[many[0]]} frozen />);
    expect(screen.getByRole("button", { name: "Show more (4 more)" })).toBeTruthy();
  });
});
