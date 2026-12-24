import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { CoinDetailProvider, CoinOpen, normalizeCoinSymbol } from "./CoinDetail.jsx";
import "../components/SentimentPopupAdvanced.jsx"; // The app loads it on demand. Loaded here, no test waits for it.

vi.mock("../context/DataContext.jsx", () => ({ DataProvider: ({ children }) => children }));
vi.mock("../context/WatchlistContext.jsx", () => ({ WatchlistProvider: ({ children }) => children }));
vi.mock("../components/SentimentPopupAdvanced.jsx", () => ({
  default: ({ symbol, launchContext, onClose }) => (
    <div role="dialog" aria-label={`${symbol} coin detail`}>
      {launchContext?.source}
      <button type="button" onClick={onClose}>Close</button>
    </div>
  ),
}));

describe("shared coin drawer", () => {
  it("opens the live board's coin drawer with where it was opened from", async () => {
    render(<CoinDetailProvider><CoinOpen symbol="btc-usd" source="watchlists">BTC</CoinOpen></CoinDetailProvider>);
    fireEvent.click(screen.getByRole("button", { name: "BTC" }));
    const dialog = await screen.findByRole("dialog", { name: "BTC coin detail" });
    expect(dialog).toHaveTextContent("watchlists");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("never lets a coin click reach the row around it", () => {
    const rowClick = vi.fn();
    render(<CoinDetailProvider renderDrawer={() => null}>
      <div onClick={rowClick}><CoinOpen symbol="ETH">ETH</CoinOpen></div>
    </CoinDetailProvider>);
    fireEvent.click(screen.getByRole("button", { name: "ETH" }));
    expect(rowClick).not.toHaveBeenCalled();
  });

  it("keeps the logo as a mouse-only duplicate of the name", () => {
    render(<CoinDetailProvider renderDrawer={() => null}>
      <CoinOpen symbol="SOL" mark><img alt="" /></CoinOpen>
    </CoinDetailProvider>);
    const mark = document.querySelector(".cp-coin-open--mark");
    expect(mark).toHaveAttribute("tabindex", "-1");
    expect(mark).toHaveAttribute("aria-hidden", "true");
  });

  it("renders plain content where no drawer is mounted", () => {
    render(<CoinOpen symbol="BTC">BTC</CoinOpen>);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.getByText("BTC")).toBeInTheDocument();
  });

  it("normalizes product ids to the coin symbol", () => {
    expect(normalizeCoinSymbol(" eth-usd ")).toBe("ETH");
    expect(normalizeCoinSymbol("USDC-USDC")).toBe("USDC");
  });
});
