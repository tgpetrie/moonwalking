import { useCallback, useEffect, useId, useRef, useState } from "react";
import { fetchAlertLimits, saveAlertLimits } from "./portfolioApi.js";

// The owner's two limits on phone messages. They never hide an alert on the page.

const KINDS = [
  { key: "sharp_rise", label: "Sharp rises", one: "sharp rise" },
  { key: "sharp_drop", label: "Sharp drops", one: "sharp drop" },
];

/** The folded line: both numbers in use, when they are known. */
function inShort(limits) {
  if (KINDS.some(({ key }) => limits[key].per_day === null)) return "can't be read right now";
  const amounts = KINDS.map(({ key, one }) => {
    const most = limits[key].per_day;
    return `${most || "no"} ${one}${most === 1 ? "" : "s"}`;
  });
  return `${amounts.join(", ")} a day on your phone`;
}

/** What is true about the numbers on screen, when there is something to say. */
function standing({ limits, unreadable }) {
  if (unreadable) {
    return KINDS.some(({ key }) => limits[key].per_day === null)
      ? "Your saved limits can't be read right now, so these messages are held back until they can be."
      : "Your saved limits can't be read right now. The last ones read are still in use.";
  }
  return KINDS.some(({ key }) => limits[key].saved) ? "" : "These are the starting numbers, in use until you save your own.";
}

export default function PhoneLimits() {
  const id = useId();
  const [state, setState] = useState({ status: "loading" });
  const [typed, setTyped] = useState({}); // Only what was changed, so a refresh can't overwrite it.
  const [wrong, setWrong] = useState([]);
  const [outcome, setOutcome] = useState(null);
  const [saving, setSaving] = useState(false);
  const turn = useRef(0); // A late answer to an older question is dropped.

  const load = useCallback(async () => {
    const mine = ++turn.current;
    try {
      const answer = await fetchAlertLimits();
      if (mine === turn.current) setState({ ...answer, status: "ready" });
    } catch (error) {
      if (mine !== turn.current) return;
      const locked = [401, 403].includes(error?.status);
      // A failed refresh keeps the numbers already on screen.
      setState((kept) => (locked ? { status: "locked" } : kept.status === "ready" ? kept : { status: "failed" }));
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const { status, limits, most } = state;
  const shown = (key) => typed[key] ?? String(limits[key].per_day ?? "");
  const type = (key, text) => {
    setTyped((kept) => ({ ...kept, [key]: text }));
    setWrong((kept) => kept.filter((item) => item !== key));
    setOutcome(null);
  };

  const save = async (event) => {
    event.preventDefault();
    if (saving) return;
    const numbers = Object.fromEntries(KINDS.map(({ key }) => [key, shown(key).trim()]));
    const bad = KINDS.map(({ key }) => key).filter((key) => !/^\d+$/.test(numbers[key]) || Number(numbers[key]) > most);
    setOutcome(null);
    setWrong(bad);
    if (bad.length) {
      event.currentTarget.elements[bad[0]].focus();
      return;
    }
    setSaving(true);
    try {
      const answer = await saveAlertLimits({ sharp_rise: Number(numbers.sharp_rise), sharp_drop: Number(numbers.sharp_drop) });
      turn.current += 1; // Whatever was asked before this is out of date.
      setState({ ...answer, status: "ready" });
      setTyped({});
      setOutcome({ saved: true });
    } catch (error) {
      setOutcome({
        problem: [400, 401, 403, 503].includes(error?.status)
          ? error.message
          : "No clear answer from the server, so this may not be saved. Try again.",
      });
    } finally {
      setSaving(false);
    }
  };

  if (status === "locked") return null;
  return (
    <details className="mw-alerts__more mw-alerts__limits" onToggle={(event) => { if (event.currentTarget.open && status !== "loading") load(); }}>
      <summary>
        My limits <small>{status === "ready" ? inShort(limits) : status === "failed" ? "can't be loaded right now" : ""}</small>
      </summary>
      <div>
        {status === "failed" ? (
          <p>Your limits can't be loaded right now. <button type="button" className="mw-alerts__link" onClick={load}>Try again</button></p>
        ) : null}
        {status === "ready" ? (
          <form noValidate onSubmit={save}>
            <p>The most messages your phone gets in any 24 hours. 0 means none. Every alert still shows here, even if your phone doesn't get it.</p>
            {KINDS.map(({ key, label }) => (
              <div key={key} className="mw-alerts__limit">
                <label htmlFor={`${id}${key}`}>{label}</label>
                <input id={`${id}${key}`} name={key} type="text" inputMode="numeric" autoComplete="off" value={shown(key)} readOnly={saving}
                  aria-invalid={wrong.includes(key) || undefined} aria-describedby={`${id}${key}-note`}
                  onChange={(event) => type(key, event.target.value)} />
                <small id={`${id}${key}-note`}>
                  {wrong.includes(key) ? `Use a whole number from 0 to ${most}.`
                    : limits[key].sent_24h === null ? "" : `${limits[key].sent_24h} used in the last 24 hours`}
                </small>
              </div>
            ))}
            <p>A sharp drop on a large holding always goes to your phone and doesn't use up your limit.</p>
            <div className="mw-alerts__save">
              <button type="submit" className="mw-button mw-button--ghost" disabled={saving}>Save</button>
              <p role="status">{outcome?.saved ? "Saved. It works from the next alert." : outcome ? "" : standing(state)}</p>
              {outcome?.problem ? <p role="alert">{outcome.problem}</p> : null}
            </div>
          </form>
        ) : null}
      </div>
    </details>
  );
}
