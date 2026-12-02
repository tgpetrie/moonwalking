import { describe, expect, it } from "vitest";
import { render } from "@testing-library/react";
import { TokenRowUnified } from "./TokenRowUnified.jsx";

const token = { symbol: "SOL", price: 150, previous_price: 148, price_change_percentage_1min: 1.3 };

describe("TokenRowUnified rank-change lane", () => {
  it("puts the delta in the rank stack, not the symbol markers", () => {
    const { container } = render(<TokenRowUnified token={token} side="gainer" rank={2} rankDelta={2} />);
    const delta = container.querySelector(".bh-rank-stack .bh-rank-delta");
    expect(delta).toHaveTextContent("▲2");
    expect(delta).toHaveAttribute("aria-label", "Moved up 2 on this board");
    expect(container.querySelector(".bh-symbol-markers .bh-rank-delta, .bh-symbol-move")).toBeNull();
  });

  it("uses the same glyph format on gainer and loser boards", () => {
    const g = render(<TokenRowUnified token={token} side="gainer" rank={4} rankDelta={-1} />);
    const l = render(
      <TokenRowUnified token={{ ...token, price_change_percentage_3min: -2 }} side="loser" rank={4} rankDelta={-1} />
    );
    expect(g.container.querySelector(".bh-rank-delta")).toHaveTextContent("▼1");
    expect(l.container.querySelector(".bh-rank-delta")).toHaveTextContent("▼1");
    expect(l.container.querySelector(".bh-rank-delta")).toHaveAttribute("aria-label", "Moved down 1 on this board");
  });

  it("keeps an empty, hidden slot when the rank did not move", () => {
    const { container } = render(<TokenRowUnified token={token} side="gainer" rank={1} rankDelta={0} />);
    const delta = container.querySelector(".bh-rank-stack .bh-rank-delta");
    expect(delta).toBeInTheDocument();
    expect(delta).toBeEmptyDOMElement();
    expect(delta).toHaveAttribute("aria-hidden", "true");
  });
});
