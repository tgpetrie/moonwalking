import { useEffect, useId, useRef, useState } from "react";
import { coins as count } from "./portfolioFormat.js";
import { decimal } from "./portfolioPlan.js";

// What the two order windows share: one order (OrderPreviewModal.jsx) and many
// stops at once (StopSweepModal.jsx). Styles are in styles/order-preview.css.

const NOTES = {
  WIDE_SPREAD: "The gap between buyers and sellers is wide right now, over 1%.",
  WIDE_LIMIT_BUFFER: "This coin's price steps are coarse, so the limit sits more than 5% under the stop.",
  LIMIT_LOWERED_TO_KEEP_GAP: "The limit was lowered to stay 2 price steps under the stop.",
};
export const note = (code) => NOTES[code] || `Coinbase says: ${String(code).replace(/_/g, " ").toLowerCase()}`;

/** Every digit that will be sent, grouped for reading. Rounding here could hide a wrong price. */
export function exact(value, minPlaces = 0) {
  const number = decimal(value);
  if (!number) return "Unavailable";
  const [whole, part] = number.toFixed(Math.max(minPlaces, number.decimalPlaces())).split(".");
  return whole.replace(/\B(?=(\d{3})+$)/g, ",") + (part ? `.${part}` : "");
}
export const price = (value) => (decimal(value) ? `$${exact(value, 2)}` : "Unavailable");
export function cash(value) {
  const number = decimal(value);
  if (!number) return "Unavailable";
  return number.gt(0) && number.lt(0.01) ? "Under $0.01" : `$${exact(number.toFixed(2), 2)}`;
}

/** How many coins an order sells, out of how many there are. */
export const sells = (size, total) => (
  `${Number(size) < Number(total) * 0.995 ? `${count(size)} of ` : ""}${count(total)} ${Number(total) === 1 ? "coin" : "coins"}`
);

/** One question to answer, with its number. `aside` is what the answer comes to. */
export function Step({ number, title, aside, children }) {
  const id = useId();
  return (
    <section className="order-step" aria-labelledby={id}>
      <div className="order-step__head">
        <h3 id={id}><i aria-hidden="true">{number}</i>{title}</h3>
        {aside ? <div className="order-step__aside">{aside}</div> : null}
      </div>
      {children}
    </section>
  );
}

export function Notice({ tone = "caution", title, children, ...rest }) {
  return (
    <section className="order-preview__notice" data-tone={tone} role={tone === "danger" ? "alert" : undefined} {...rest}>
      {title ? <strong>{title}</strong> : null}
      {children}
    </section>
  );
}

/** Whole seconds until `deadline`, or null without one. Read from the clock, so a throttled tab is never wrong. */
export function useSecondsLeft(deadline) {
  const [, tick] = useState(0);
  useEffect(() => {
    if (!deadline) return undefined;
    const timer = setInterval(() => tick((n) => n + 1), 250);
    return () => clearInterval(timer);
  }, [deadline]);
  return deadline ? Math.max(0, Math.ceil((deadline - Date.now()) / 1000)) : null;
}

const FOCUSABLE = ":is(button, input, select, summary):not(:disabled)";

/** Focus starts in the dialog, stays there, and goes back where it was. */
export function useDialogKeys(panel, close) {
  const closing = useRef(close);
  closing.current = close;
  useEffect(() => {
    const before = document.activeElement;
    panel.current?.focus();
    const onKey = (event) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        closing.current();
      } else if (event.key === "Tab") {
        const stops = [...(panel.current?.querySelectorAll(FOCUSABLE) ?? [])];
        const [from, to] = event.shiftKey ? [stops[0], stops.at(-1)] : [stops.at(-1), stops[0]];
        const active = document.activeElement;
        // A button that was just disabled drops focus to the page behind.
        if (!panel.current?.contains(active) || active === from || (active === panel.current && event.shiftKey)) {
          event.preventDefault();
          to?.focus();
        }
      }
    };
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("keydown", onKey, true);
      before?.focus?.();
    };
  }, [panel]);
}

export function Picker({ label, options, value, onChange, disabled }) {
  return (
    <div className="order-preview__picker" role="group" aria-label={label} data-count={options.length}>
      {options.map(([key, text]) => (
        <button key={key} type="button" aria-pressed={key === value} disabled={disabled} onClick={() => onChange(key)}>{text}</button>
      ))}
    </div>
  );
}
