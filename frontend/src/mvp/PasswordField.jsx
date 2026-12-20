import { useId, useState } from "react";

/**
 * A labelled password input with a Show/Hide button.
 *
 * The button sits outside the <label>, so the input's accessible name stays
 * just the label text, and it is type="button" so it never submits the form.
 */
export default function PasswordField({ label, autoComplete = "current-password", ...inputProps }) {
  const id = useId();
  const [visible, setVisible] = useState(false);
  const what = label.toLowerCase();

  return (
    <div className="mw-field">
      <label htmlFor={id}>
        <span>{label}</span>
      </label>
      <div className="mw-password">
        <input
          {...inputProps}
          id={id}
          type={visible ? "text" : "password"}
          autoComplete={autoComplete}
          autoCapitalize="off"
          autoCorrect="off"
          spellCheck={false}
        />
        <button
          type="button"
          className="mw-password__toggle"
          aria-controls={id}
          aria-pressed={visible}
          aria-label={visible ? `Hide ${what}` : `Show ${what}`}
          onClick={() => setVisible((value) => !value)}
        >
          {visible ? "Hide" : "Show"}
        </button>
      </div>
    </div>
  );
}
