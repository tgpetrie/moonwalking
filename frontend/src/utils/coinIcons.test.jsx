import { render, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { useCoinIconMap } from "./coinIcons.js";

vi.mock("../config/api.js", () => ({ getBackendBase: () => "" }));
afterEach(() => vi.unstubAllGlobals());

function Probe({ symbols }) {
  const icons = useCoinIconMap(symbols);
  return <span data-testid="icons">{symbols.map((symbol) => `${symbol}=${icons.get(symbol) || ""}`).join(" ")}</span>;
}

test("a re-sort does not cancel the logo lookup or drop its late answer", async () => {
  let answer;
  const fetcher = vi.fn(() => new Promise((resolve) => { answer = resolve; }));
  vi.stubGlobal("fetch", fetcher);
  const view = render(<Probe symbols={["ZZA", "ZZB"]} />);
  view.rerender(<Probe symbols={["ZZB", "ZZA"]} />);
  expect(fetcher).toHaveBeenCalledTimes(1);
  answer({ ok: true, json: async () => ({ icons: { ZZA: "https://x.test/a.png", ZZB: "https://x.test/b.png" }, pending: [] }) });
  await waitFor(() => expect(view.getByTestId("icons").textContent).toBe("ZZB=https://x.test/b.png ZZA=https://x.test/a.png"));
});
