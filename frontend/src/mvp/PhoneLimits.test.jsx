import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import PhoneLimits from "./PhoneLimits.jsx";
import { fetchAlertLimits, saveAlertLimits } from "./portfolioApi.js";

vi.mock("./portfolioApi.js", () => ({ fetchAlertLimits: vi.fn(), saveAlertLimits: vi.fn() }));

const RANGE = "Use a whole number from 0 to 200.";
const answer = (rise = 3, drop = 8, { saved = true, sent = [2, 5], ...extra } = {}) => ({
  limits: {
    sharp_rise: { per_day: rise, saved, sent_24h: sent[0] },
    sharp_drop: { per_day: drop, saved, sent_24h: sent[1] },
  },
  most: 200,
  unreadable: false,
  ...extra,
});
const failure = (status, words) => Object.assign(new Error(words), { status });
/** A request that waits until the test answers it. */
const waiting = () => {
  let settle;
  const promise = new Promise((resolve, reject) => { settle = { resolve, reject }; });
  return { promise, ...settle };
};
const show = async (value = answer()) => {
  fetchAlertLimits.mockResolvedValue(value);
  const page = render(<PhoneLimits />);
  await screen.findByRole("button", { name: "Save", hidden: true });
  return page;
};
const folded = () => document.querySelector("summary small").textContent;
const field = (name) => screen.getByLabelText(name);
const noteOf = (name) => document.getElementById(field(name).getAttribute("aria-describedby")).textContent;
const type = (name, value) => fireEvent.change(field(name), { target: { value } });
const submit = () => fireEvent.submit(document.querySelector("form"));
const status = () => screen.getByRole("status", { hidden: true }).textContent;
const reopen = async () => {
  const details = document.querySelector("details");
  await act(async () => {
    const opened = new Promise((done) => { details.addEventListener("toggle", done, { once: true }); });
    details.open = true;
    await opened;
  });
};

beforeEach(() => {
  fetchAlertLimits.mockReset();
  saveAlertLimits.mockReset();
});

describe("the folded line", () => {
  it.each([
    [3, 8, "3 sharp rises, 8 sharp drops a day on your phone"],
    [1, 1, "1 sharp rise, 1 sharp drop a day on your phone"],
    [0, 8, "no sharp rises, 8 sharp drops a day on your phone"],
    [0, 0, "no sharp rises, no sharp drops a day on your phone"],
    [null, null, "can't be read right now"],
  ])("says what is in use for %s and %s", async (rise, drop, words) => {
    await show(answer(rise, drop));
    expect(folded()).toBe(words);
    expect(document.querySelector("details").open).toBe(false);
  });

  it("claims nothing before the numbers are here", () => {
    fetchAlertLimits.mockReturnValue(new Promise(() => {}));
    render(<PhoneLimits />);
    expect(folded()).toBe("");
    expect(document.querySelector("form")).toBeNull();
  });
});

describe("what it shows", () => {
  it("shows the numbers in use and how many messages they let through", async () => {
    await show();
    expect(field("Sharp rises").value).toBe("3");
    expect(field("Sharp drops").value).toBe("8");
    expect(noteOf("Sharp rises")).toBe("2 used in the last 24 hours");
    expect(noteOf("Sharp drops")).toBe("5 used in the last 24 hours");
    expect(status()).toBe("");
  });

  it("says what the limits do not touch", async () => {
    await show();
    expect(screen.getByText(/Every alert still shows here, even if your phone doesn't get it\.$/)).toBeTruthy();
    expect(screen.getByText("A sharp drop on a large holding always goes to your phone and doesn't use up your limit.")).toBeTruthy();
  });

  it("says when nothing is saved yet, and only then", async () => {
    const first = answer(3, 8, { saved: false });
    const { unmount } = await show(first);
    expect(status()).toBe("These are the starting numbers, in use until you save your own.");
    unmount();
    first.limits.sharp_drop.saved = true;
    await show(first);
    expect(status()).toBe("");
  });

  it("leaves out a count it does not have", async () => {
    await show(answer(3, 8, { sent: [null, 0] }));
    expect(noteOf("Sharp rises")).toBe("");
    expect(noteOf("Sharp drops")).toBe("0 used in the last 24 hours");
  });

  it("says when the saved numbers can't be read", async () => {
    const { unmount } = await show(answer(4, 7, { unreadable: true }));
    expect(status()).toBe("Your saved limits can't be read right now. The last ones read are still in use.");
    expect(field("Sharp rises").value).toBe("4");
    unmount();
    await show(answer(null, null, { saved: false, unreadable: true }));
    expect(status()).toBe("Your saved limits can't be read right now, so these messages are held back until they can be.");
    expect(field("Sharp rises").value).toBe("");
    expect(screen.queryByText(/starting numbers/)).toBeNull();
  });
});

describe("saving", () => {
  it("sends both numbers and shows what came back", async () => {
    await show();
    saveAlertLimits.mockResolvedValue(answer(5, 0));
    type("Sharp rises", " 05 ");
    type("Sharp drops", "0");
    submit();
    await waitFor(() => expect(status()).toBe("Saved. It works from the next alert."));
    expect(saveAlertLimits.mock.calls).toEqual([[{ sharp_rise: 5, sharp_drop: 0 }]]);
    expect(field("Sharp rises").value).toBe("5");
    expect(field("Sharp drops").value).toBe("0");
    expect(folded()).toBe("5 sharp rises, no sharp drops a day on your phone");
    type("Sharp rises", "6");
    expect(status()).toBe("");
  });

  it.each(["", " ", "3.5", "-1", "201", "abc", "1e2", "٣", "99999999999999999999"])("sends nothing for %j and keeps it", async (bad) => {
    for (const [name, other] of [["Sharp rises", "Sharp drops"], ["Sharp drops", "Sharp rises"]]) {
      const { unmount } = await show();
      type(name, bad);
      submit();
      expect(noteOf(name)).toBe(RANGE);
      expect(field(name).getAttribute("aria-invalid")).toBe("true");
      expect(field(name).value).toBe(bad);
      expect(document.activeElement).toBe(field(name));
      expect(field(other).hasAttribute("aria-invalid")).toBe(false);
      unmount();
    }
    expect(saveAlertLimits).not.toHaveBeenCalled();
  });

  it("checks both fields at once, and typing clears only its own message", async () => {
    await show();
    type("Sharp rises", "x");
    type("Sharp drops", "y");
    submit();
    expect([noteOf("Sharp rises"), noteOf("Sharp drops")]).toEqual([RANGE, RANGE]);
    type("Sharp rises", "4");
    expect([noteOf("Sharp rises"), noteOf("Sharp drops")]).toEqual(["2 used in the last 24 hours", RANGE]);
  });

  it("takes the highest number from the server", async () => {
    await show(answer(3, 8, { most: 20 }));
    type("Sharp rises", "21");
    submit();
    expect(noteOf("Sharp rises")).toBe("Use a whole number from 0 to 20.");
  });

  it("sends one request for two presses", async () => {
    await show();
    const slow = waiting();
    saveAlertLimits.mockReturnValue(slow.promise);
    type("Sharp rises", "4");
    submit();
    submit();
    expect(saveAlertLimits).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Save", hidden: true }).disabled).toBe(true);
    expect(field("Sharp rises").readOnly).toBe(true);
    await act(async () => slow.resolve(answer(4, 8)));
    expect(screen.getByRole("button", { name: "Save", hidden: true }).disabled).toBe(false);
  });

  it.each([400, 401, 403, 503])("shows the server's own words for a %s and keeps what was typed", async (code) => {
    await show();
    saveAlertLimits.mockRejectedValue(failure(code, `words for ${code}`));
    type("Sharp rises", "9");
    submit();
    expect((await screen.findByRole("alert", { hidden: true })).textContent).toBe(`words for ${code}`);
    expect(status()).toBe("");
    expect(field("Sharp rises").value).toBe("9");
    expect(folded()).toMatch(/^3 sharp rises/);
  });

  it.each([["no answer", new TypeError("Failed to fetch")], ["a 500", failure(500, "Request failed")]])(
    "does not claim to know after %s", async (_, error) => {
      await show();
      saveAlertLimits.mockRejectedValueOnce(error);
      type("Sharp rises", "9");
      submit();
      const words = "No clear answer from the server, so this may not be saved. Try again.";
      expect((await screen.findByRole("alert", { hidden: true })).textContent).toBe(words);
      expect(field("Sharp rises").value).toBe("9");
      saveAlertLimits.mockResolvedValueOnce(answer(9, 8));
      submit();
      await waitFor(() => expect(status()).toMatch(/^Saved/));
      expect(screen.queryByRole("alert", { hidden: true })).toBeNull();
    });
});

describe("refreshing", () => {
  it("asks again when opened, and never overwrites what was typed", async () => {
    await show();
    type("Sharp rises", "7");
    fetchAlertLimits.mockResolvedValue(answer(3, 6, { sent: [3, 6] }));
    await reopen();
    expect(fetchAlertLimits).toHaveBeenCalledTimes(2);
    expect(field("Sharp rises").value).toBe("7");
    expect(field("Sharp drops").value).toBe("6");
    expect(noteOf("Sharp rises")).toBe("3 used in the last 24 hours");
  });

  it("drops an older answer that arrives after a save", async () => {
    await show();
    const late = waiting();
    fetchAlertLimits.mockReturnValue(late.promise);
    await reopen();
    saveAlertLimits.mockResolvedValue(answer(5, 8));
    type("Sharp rises", "5");
    submit();
    await waitFor(() => expect(status()).toMatch(/^Saved/));
    await act(async () => late.resolve(answer(3, 8)));
    expect(field("Sharp rises").value).toBe("5");
    expect(folded()).toMatch(/^5 sharp rises/);
  });

  it("still says saved when it is opened again during the save", async () => {
    await show();
    const slow = waiting();
    saveAlertLimits.mockReturnValue(slow.promise);
    type("Sharp rises", "5");
    submit();
    await reopen(); // Answers with the old numbers, before the save is done.
    await act(async () => slow.resolve(answer(5, 8)));
    expect(status()).toBe("Saved. It works from the next alert.");
    expect(field("Sharp rises").value).toBe("5");
  });

  it("keeps the numbers on screen when a refresh fails", async () => {
    await show();
    fetchAlertLimits.mockRejectedValue(new Error("down"));
    await reopen();
    expect(field("Sharp rises").value).toBe("3");
    expect(folded()).toMatch(/^3 sharp rises/);
  });
});

describe("when it can't be shown", () => {
  it.each([401, 403])("leaves it out for a %s", async (code) => {
    fetchAlertLimits.mockRejectedValue(failure(code, "no"));
    const { container } = render(<PhoneLimits />);
    await waitFor(() => expect(container.innerHTML).toBe(""));
  });

  it("says so when the first answer fails, and tries again", async () => {
    fetchAlertLimits.mockRejectedValueOnce(new Error("down"));
    render(<PhoneLimits />);
    await waitFor(() => expect(folded()).toBe("can't be loaded right now"));
    expect(document.querySelector("form")).toBeNull();
    fetchAlertLimits.mockResolvedValue(answer());
    fireEvent.click(screen.getByRole("button", { name: "Try again", hidden: true }));
    await waitFor(() => expect(folded()).toMatch(/^3 sharp rises/));
    expect(field("Sharp rises").value).toBe("3");
  });
});

describe("the requests", () => {
  afterEach(() => { vi.unstubAllGlobals(); });
  const reply = (code, body) => new Response(JSON.stringify(body), { status: code, headers: { "Content-Type": "application/json" } });

  it("reads and saves through the owner's address", async () => {
    const real = await vi.importActual("./portfolioApi.js");
    const fetch = vi.fn(async () => reply(200, answer()));
    vi.stubGlobal("fetch", fetch);
    expect(await real.fetchAlertLimits()).toEqual(answer());
    await real.saveAlertLimits({ sharp_rise: 0, sharp_drop: 8 });
    const [[readAt, read], [savedAt, saved]] = fetch.mock.calls;
    expect(readAt).toMatch(/\/api\/holdings-brief\/alert-limits$/);
    expect(read).toEqual({ credentials: "include", headers: { Accept: "application/json" } });
    expect(savedAt).toBe(readAt);
    expect(saved).toEqual({
      method: "PATCH", credentials: "include",
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      body: '{"sharp_rise":0,"sharp_drop":8}',
    });
  });

  it("does not take a web page for an answer", async () => {
    const real = await vi.importActual("./portfolioApi.js");
    vi.stubGlobal("fetch", vi.fn(async () => new Response("<!doctype html>", { headers: { "Content-Type": "text/html" } })));
    await expect(real.fetchAlertLimits()).rejects.toMatchObject({ status: 0 });
    await expect(real.saveAlertLimits({ sharp_rise: 3, sharp_drop: 8 })).rejects.toMatchObject({ status: 0 });
  });

  it("passes on the server's words when it says no", async () => {
    const real = await vi.importActual("./portfolioApi.js");
    vi.stubGlobal("fetch", vi.fn(async () => reply(400, { error: `Sharp rises: ${RANGE}` })));
    await expect(real.saveAlertLimits({ sharp_rise: -1 })).rejects.toMatchObject({ status: 400, message: `Sharp rises: ${RANGE}` });
  });
});
