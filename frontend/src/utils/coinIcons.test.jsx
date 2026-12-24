import { act, render, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { useCoinIconMap } from "./coinIcons.js";

vi.mock("../config/api.js", () => ({ getBackendBase: () => "" }));
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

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

test("a symbol skipped as in flight still arrives when the first lookup retries it", async () => {
  vi.useFakeTimers(); // Moves only when told to, so a slow machine cannot run out of time.
  const answers = [];
  const fetcher = vi.fn(() => new Promise((resolve) => answers.push(resolve)));
  vi.stubGlobal("fetch", fetcher);
  const first = render(<Probe symbols={["QQA", "QQB"]} />);
  // A second consumer asks for QQB while the first batch is in flight.
  const second = render(<Probe symbols={["QQB"]} />);
  expect(fetcher).toHaveBeenCalledTimes(1);
  first.unmount();
  answers[0]({ ok: true, json: async () => ({ icons: { QQA: "https://x.test/a.png" }, pending: ["QQB"] }) });
  await act(() => vi.advanceTimersByTimeAsync(1499));
  expect(fetcher).toHaveBeenCalledTimes(1);
  await act(() => vi.advanceTimersByTimeAsync(1));
  expect(fetcher).toHaveBeenCalledTimes(2);
  answers[1]({ ok: true, json: async () => ({ icons: { QQB: "https://x.test/b.png" }, pending: [] }) });
  await act(() => vi.advanceTimersByTimeAsync(0));
  expect(second.getByTestId("icons").textContent).toBe("QQB=https://x.test/b.png");
});
