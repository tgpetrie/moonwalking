import { afterEach, expect, it, vi } from "vitest";
import { glide } from "./glide.js";

afterEach(() => { delete document.startViewTransition; vi.unstubAllGlobals(); });

it("makes the change at once where the browser cannot glide", async () => {
  const steps = [];
  const arrived = glide(() => steps.push("change"), () => steps.push("settle"));
  expect(steps).toEqual(["change", "settle"]);
  await expect(arrived).resolves.toBeUndefined();
});

it("lets the browser make the change, and settles before the new places are measured", async () => {
  const steps = [];
  document.startViewTransition = (update) => {
    steps.push("old places");
    update();
    steps.push("new places");
    return { ready: Promise.resolve(), finished: Promise.resolve() };
  };
  await glide(() => steps.push("change"), () => steps.push("settle"));
  expect(steps).toEqual(["old places", "change", "settle", "new places"]);
});

it("is quiet when a second click cuts the glide short", async () => {
  // The browser rejects `ready` then. Left alone, that fails this run as an unhandled error.
  document.startViewTransition = (update) => {
    update();
    return { ready: Promise.reject(new DOMException("Skipped", "AbortError")), finished: Promise.resolve() };
  };
  const change = vi.fn();
  await glide(change);
  expect(change).toHaveBeenCalledTimes(1);
});
