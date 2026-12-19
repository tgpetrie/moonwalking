import bhabitWordmark from "../assets/brand/bhabit-wordmark.svg";
import moonRabbitMark from "../assets/brand/moon-rabbit-mark.svg";

/**
 * The BHABIT lockup used in the dashboard header: moon-rabbit mark, vector
 * wordmark and tagline. Styles live in styles/bhabit-alignment.css (.bh-brand).
 * Links with a full page load by default, because "/" is the live dashboard.
 */
export default function BhabitBrand({ href = "/", tagline = "Profit Buying Impulse" }) {
  return (
    <a className="bh-brand" href={href} aria-label="BHABIT home">
      <img className="bh-brand__mark" src={moonRabbitMark} alt="" width="28" height="28" />
      <span className="bh-brand__lockup">
        <img className="bh-brand__wordmark" src={bhabitWordmark} alt="" />
        {tagline ? <span className="bh-brand__tagline">{tagline}</span> : null}
      </span>
    </a>
  );
}
