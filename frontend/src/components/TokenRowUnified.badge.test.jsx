import { describe, expect, it } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { TokenRowUnified } from "./TokenRowUnified.jsx";

/**
 * The badge shows a display label ("Tape confirmed") while its CSS class is
 * built from the underlying status key ("confirmed"). Those two must not be
 * allowed to drift back together: `bh-live-rank--${label.toLowerCase()}` on a
 * label containing a space renders as two classes and silently loses the
 * badge styling. These tests assert the text and the class independently.
 */

const confirmedToken = {
  symbol: "BTC",
  price: 65000,
  live_score: 72,
  live_rank: 1,
  universe_size: 120,
  data_quality: 83,
  observed_inputs: 5,
  expected_inputs: 6,
  live_label: "Strong",
  live_reasons: ["3m +1.80%"],
  live_risks: [],
};

function renderRow(token, side = "gainer") {
  return render(<TokenRowUnified token={token} side={side} rank={1} />);
}

describe("TokenRowUnified live-rank badge", () => {
  it.each(["RENDER", "RENDER-USD", "RENDER/USDC"])(
    "links the dashboard/watchlist Trade action to %s USD spot without opening the modal",
    (symbol) => {
      let bubbled = false;
      const { container } = render(
        <div onClick={() => { bubbled = true; }}>
          <TokenRowUnified token={{ ...confirmedToken, symbol }} side="gainer" rank={1} />
        </div>,
      );
      const link = container.querySelector('a[aria-label="Open Coinbase Advanced Trade"]');
      expect(link.getAttribute("href")).toBe("https://www.coinbase.com/advanced-trade/spot/RENDER-USD");
      expect(link.getAttribute("target")).toBe("_blank");
      expect(link.getAttribute("rel")).toBe("noopener noreferrer");
      fireEvent.click(link);
      expect(bubbled).toBe(false);
    },
  );

  it("shows the narrowed 'Tape confirmed' label", () => {
    renderRow(confirmedToken);
    expect(screen.getByText("Tape confirmed")).toBeTruthy();
  });

  it("explains the top of the live ranking as extended, unproven", () => {
    const { container } = renderRow({ ...confirmedToken, live_score: 83, live_label: "Leading" });
    const title = container.querySelector(".bh-live-rank").getAttribute("title");
    expect(title).toContain("83/100 Extended, unproven");
    expect(title).not.toContain("Leading");
  });

  it("shows 'Tape confirmed down' for losers while retaining the confirmed class", () => {
    const { container } = renderRow({ ...confirmedToken, live_score: 28 }, "loser");
    expect(screen.getByText("Tape confirmed down")).toBeTruthy();
    expect([...container.querySelector(".bh-live-rank").classList]).toEqual([
      "bh-live-rank",
      "bh-live-rank--confirmed",
    ]);
  });

  it("never shows the bare 'Confirmed' label that collided with popup posture", () => {
    renderRow(confirmedToken);
    expect(screen.queryByText("Confirmed")).toBeNull();
  });

  it("keeps the confirmed tone class intact after the rename", () => {
    const { container } = renderRow(confirmedToken);
    const badge = container.querySelector(".bh-live-rank");
    expect(badge).toBeTruthy();
    expect(badge.classList.contains("bh-live-rank--confirmed")).toBe(true);
  });

  it("builds exactly two classes, so no whitespace leaked into the class name", () => {
    const { container } = renderRow(confirmedToken);
    const badge = container.querySelector(".bh-live-rank");
    expect([...badge.classList]).toEqual(["bh-live-rank", "bh-live-rank--confirmed"]);
  });

  it("leaves unconfirmed rows unchanged in both label and class", () => {
    const { container } = renderRow({ ...confirmedToken, live_score: 58 });
    const badge = container.querySelector(".bh-live-rank");
    expect(screen.getByText("Unconfirmed")).toBeTruthy();
    expect([...badge.classList]).toEqual(["bh-live-rank", "bh-live-rank--unconfirmed"]);
  });

  it("leaves thin rows unchanged in both label and class", () => {
    const { container } = renderRow({ ...confirmedToken, data_quality: 33 });
    const badge = container.querySelector(".bh-live-rank");
    expect(screen.getByText("Thin")).toBeTruthy();
    expect([...badge.classList]).toEqual(["bh-live-rank", "bh-live-rank--thin"]);
  });

  it("describes the badge with the display label in its tooltip", () => {
    const { container } = renderRow(confirmedToken);
    const badge = container.querySelector(".bh-live-rank");
    expect(badge.getAttribute("title")).toMatch(/^Tape confirmed move · live strength #1/);
  });
});
