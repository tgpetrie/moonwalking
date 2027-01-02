import {
  startTransition,
  useDeferredValue,
  useEffect,
  useMemo,
  useState,
} from "react";
import { DataProvider, useData } from "../context/DataContext.jsx";
import { getBackendBase } from "../config/api.js";
import { useCoinIconMap } from "../utils/coinIcons.js";
import { DeskProvider, StatusChip, feedStatus } from "./Desk.jsx";
import PortfolioModePage from "./PortfolioModePage.jsx";
import PortfolioRiskBoard, { clearRiskBoardSnapshots } from "../components/PortfolioRiskBoard.jsx";
import ScorecardPage from "./ScorecardPage.jsx";
import AlertsPage from "./AlertsPage.jsx";
import { fetchPortfolio } from "./portfolioApi.js";
import { percent, signClass, signedMoney } from "./portfolioFormat.js";
import { coinResult, groupByHeat, heatOf } from "./watchlistHeat.js";
import ScorecardRedesignPage from "../components/ScorecardRedesignPage.jsx";
import bhabitWordmark from "../assets/brand/bhabit-wordmark.svg";
import moonRabbitMark from "../assets/brand/moon-rabbit-mark.svg";
import bhabitRabbitStencil from "../assets/brand/moon-rabbit-silhouette.svg";
import PasswordField from "./PasswordField.jsx";
import { Activity, Bell, ClipboardCheck, LayoutDashboard, ListChecks, LogOut, Pin, PinOff, Settings, ShieldAlert, UserRound, Wallet } from "lucide-react";
import { CoinDetailProvider, CoinOpen } from "./CoinDetail.jsx";
import { liveLabelWords } from "../utils/signalWords.js";
import "../styles/mvp-shell.css";
// Cockpit design layer for every member route; last so it wins the cascade.
import "../styles/cockpit.css";

const APP_DASHBOARD_PATH = "/app/dashboard";
const APP_WATCHLISTS_PATH = "/app/watchlists";
const APP_PORTFOLIO_PATH = "/app/portfolio";
const APP_RISK_PATH = "/app/risk-board";
const PUBLIC_RISK_PATH = "/risk-board";
const APP_SCORECARD_PATH = "/app/scorecard";
const APP_SCORECARD_REDESIGN_PATH = "/app/scorecard-redesign";
const APP_SCORECARD_COMPARE_PATH = "/app/scorecard-compare";
const APP_AGENTS_PATH = "/app/agents";
const APP_ALERTS_PATH = "/app/alerts";
const APP_SETTINGS_PATH = "/app/settings";
const PUBLIC_SCORECARD_PATH = "/scorecard";
const PUBLIC_SCORECARD_REDESIGN_PATH = "/scorecard-redesign";
const PUBLIC_SCORECARD_COMPARE_PATH = "/scorecard-compare";

const protectedPaths = new Set([
  APP_DASHBOARD_PATH,
  APP_WATCHLISTS_PATH,
  APP_PORTFOLIO_PATH,
  APP_RISK_PATH,
  APP_SCORECARD_PATH,
  APP_SCORECARD_REDESIGN_PATH,
  APP_SCORECARD_COMPARE_PATH,
  APP_AGENTS_PATH,
  APP_ALERTS_PATH,
  APP_SETTINGS_PATH,
]);

const publicScorecardPaths = new Set([
  PUBLIC_SCORECARD_PATH,
  PUBLIC_SCORECARD_REDESIGN_PATH,
  PUBLIC_SCORECARD_COMPARE_PATH,
]);


const legacyMemberRouteMap = {
  "/watchlists": APP_WATCHLISTS_PATH,
  "/portfolio": APP_PORTFOLIO_PATH,
  "/settings": APP_SETTINGS_PATH,
  // The Agents page was removed; old links land on the dashboard.
  [APP_AGENTS_PATH]: APP_DASHBOARD_PATH,
  // The redesign is now the only scorecard (original and side-by-side
  // compare retired 2026-09-23). Old variant links land on it.
  [APP_SCORECARD_REDESIGN_PATH]: APP_SCORECARD_PATH,
  [APP_SCORECARD_COMPARE_PATH]: APP_SCORECARD_PATH,
  [PUBLIC_SCORECARD_REDESIGN_PATH]: PUBLIC_SCORECARD_PATH,
  [PUBLIC_SCORECARD_COMPARE_PATH]: PUBLIC_SCORECARD_PATH,
};

const publicShowcase = [
  {
    title: "Growth Radar",
    subtitle: "A public sample watchlist for high-conviction tech names.",
    tags: ["Public", "Tech", "Momentum"],
  },
  {
    title: "Macro Pulse",
    subtitle: "Track the major indicators you want available on every device.",
    tags: ["Public", "Macro", "Daily"],
  },
  {
    title: "Creator Tools",
    subtitle: "A teaser list for founders following the AI tooling landscape.",
    tags: ["Public", "AI", "Tools"],
  },
];

const tierCards = [
  {
    name: "Public Tier",
    summary: "Browse the product, explore examples, and view public portfolios.",
    bullets: ["Homepage access", "Public examples", "Profile discovery"],
  },
  {
    name: "Free Account",
    summary: "Create, manage, and sync your watchlists across devices.",
    bullets: ["Saved watchlists", "Dashboard access", "Portfolio basics"],
  },
  {
    name: "Premium Later",
    summary: "Unlock deeper controls once the core workflow is stable.",
    bullets: ["More watchlists", "Private sharing", "Analytics"],
  },
];

const initialWatchlists = [
  {
    id: "tech-stocks",
    name: "Tech Stocks",
    description: "High-conviction names tied to AI infrastructure and software.",
    notes:
      "Prioritize companies with durable margins, obvious platform leverage, and room for multiple expansion.",
    updatedAt: "2026-03-11T15:02:00.000Z",
    items: [
      {
        id: "tsla",
        itemKey: "TSLA",
        itemType: "Stock",
        title: "Tesla",
        notes: "EV leader, watch delivery cadence and autonomy commentary.",
        position: 1,
      },
      {
        id: "nvda",
        itemKey: "NVDA",
        itemType: "Stock",
        title: "Nvidia",
        notes: "AI demand proxy with hyperscaler exposure.",
        position: 2,
      },
      {
        id: "msft",
        itemKey: "MSFT",
        itemType: "Stock",
        title: "Microsoft",
        notes: "Cloud + copilots; track enterprise AI monetization.",
        position: 3,
      },
    ],
  },
  {
    id: "crypto-core",
    name: "Crypto",
    description: "Liquid core assets and infrastructure names.",
    notes:
      "Focus on liquidity, regulatory catalysts, and whether moves are broad or isolated.",
    updatedAt: "2026-03-11T13:24:00.000Z",
    items: [
      {
        id: "btc",
        itemKey: "BTC",
        itemType: "Crypto",
        title: "Bitcoin",
        notes: "Long-term benchmark asset.",
        position: 1,
      },
      {
        id: "eth",
        itemKey: "ETH",
        itemType: "Crypto",
        title: "Ethereum",
        notes: "Watch fee trends and ETF narrative.",
        position: 2,
      },
      {
        id: "sol",
        itemKey: "SOL",
        itemType: "Crypto",
        title: "Solana",
        notes: "Monitor developer momentum and outages.",
        position: 3,
      },
    ],
  },
  {
    id: "ai-tools",
    name: "AI Tools",
    description: "Private market and public-adjacent tools to revisit weekly.",
    notes:
      "Mix of public comps and private products worth tracking for competitive positioning.",
    updatedAt: "2026-03-10T21:48:00.000Z",
    items: [
      {
        id: "openai",
        itemKey: "OPENAI",
        itemType: "Private",
        title: "OpenAI",
        notes: "Follow platform launches and enterprise adoption.",
        position: 1,
      },
      {
        id: "anthropic",
        itemKey: "ANTHROPIC",
        itemType: "Private",
        title: "Anthropic",
        notes: "Track model releases and API traction.",
        position: 2,
      },
      {
        id: "adbe",
        itemKey: "ADBE",
        itemType: "Stock",
        title: "Adobe",
        notes: "Creative workflow moat with AI distribution leverage.",
        position: 3,
      },
    ],
  },
];

const initialPortfolio = {
  displayName: "Jane Doe",
  bio: "Investor tracking growth sectors, platform companies, and category-defining tools.",
  website: "https://example.com",
  visibility: "public",
  headline: "Building a portable research workflow",
  featuredWatchlistIds: ["tech-stocks", "crypto-core"],
};

const initialSettings = {
  notifications: true,
  marketAlerts: false,
  rememberSessions: true,
  theme: "midnight",
};

const initialSessions = [
  {
    id: "session-macbook",
    deviceName: "MacBook Pro",
    location: "San Francisco, CA",
    lastSeenAt: "2026-03-11T15:06:00.000Z",
  },
  {
    id: "session-phone",
    deviceName: "iPhone",
    location: "Austin, TX",
    lastSeenAt: "2026-03-11T12:44:00.000Z",
  },
  {
    id: "session-office",
    deviceName: "Work Chrome",
    location: "Remote",
    lastSeenAt: "2026-03-10T20:12:00.000Z",
  },
];

const defaultSession = {
  isAuthenticated: false,
  name: "Jane Doe",
  email: "jane@example.com",
  username: "janedoe",
  plan: "Free Account",
};

const API_BASE = getBackendBase();

function buildApiUrl(pathname) {
  const path = pathname.startsWith("/") ? pathname : `/${pathname}`;
  return `${API_BASE}${path}`;
}

async function apiRequest(pathname, options = {}) {
  const { method = "GET", body } = options;
  const requestOptions = {
    method,
    credentials: "include",
    headers: {},
  };
  if (body !== undefined) {
    requestOptions.headers["Content-Type"] = "application/json";
    requestOptions.body = JSON.stringify(body);
  }

  const response = await fetch(buildApiUrl(pathname), requestOptions);
  const contentType = response.headers.get("content-type") || "";
  let payload = {};
  if (contentType.includes("application/json")) {
    payload = await response.json();
  }
  if (!response.ok) {
    const message =
      payload?.error ||
      payload?.message ||
      `Request failed with status ${response.status}`;
    throw new Error(message);
  }
  return payload;
}

function classNames(...values) {
  return values.filter(Boolean).join(" ");
}

function createId(prefix) {
  const token = Math.random().toString(36).slice(2, 9);
  return `${prefix}-${token}`;
}

function slugifyUsername(value) {
  return String(value || "")
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "") || "watcher";
}

function titleize(value) {
  return String(value || "")
    .toLowerCase()
    .split(/[\s-]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

function normalizeSymbol(value) {
  return String(value || "")
    .trim()
    .toUpperCase()
    .replace(/[^A-Z0-9.]/g, "");
}

function formatItemTitle(symbol) {
  if (!symbol) return "New Item";
  if (symbol.length <= 5 && !symbol.includes(".")) return symbol;
  return titleize(symbol.replace(/\./g, " "));
}

function guessItemType(symbol) {
  if (!symbol) return "Asset";
  if (["TSLA", "NVDA", "MSFT", "AAPL", "GOOGL", "AMZN", "META"].includes(symbol)) {
    return "Stock";
  }
  return "Crypto";
}

const asFiniteNumber = (value) => {
  if (value == null || value === "" || typeof value === "boolean") return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
};

function formatMoney(value) {
  const number = asFiniteNumber(value);
  if (number === null) return "No live tick";
  if (number >= 1000) {
    return number.toLocaleString(undefined, {
      style: "currency",
      currency: "USD",
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });
  }
  if (number >= 1) {
    return number.toLocaleString(undefined, {
      style: "currency",
      currency: "USD",
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });
  }
  return `$${number.toLocaleString(undefined, { maximumSignificantDigits: 5 })}`;
}

function formatPercent(value) {
  const number = asFiniteNumber(value);
  if (number === null) return "—";
  const sign = number > 0 ? "+" : "";
  return `${sign}${number.toFixed(Math.abs(number) >= 10 ? 1 : 2)}%`;
}

function normalizeMarketSymbol(value) {
  return String(value || "").trim().toUpperCase().replace(/-USD$/, "");
}

export function buildMarketBySymbol(payload) {
  const root = payload?.data ?? payload ?? {};
  const map = new Map();
  const rows = { ...(root.latest_by_symbol || {}), ...(root.quotes || {}) };
  Object.entries(rows).forEach(([key, row]) => {
    const symbol = normalizeMarketSymbol(row?.symbol || key);
    if (!symbol) return;
    const previous = map.get(symbol) || {};
    map.set(symbol, {
      symbol,
      price: asFiniteNumber(row.price ?? row.current_price) ?? previous.price ?? null,
      previous: {
        "1m": asFiniteNumber(row.previous_price_1m) ?? previous.previous?.["1m"] ?? null,
        "3m": asFiniteNumber(row.previous_price_3m) ?? previous.previous?.["3m"] ?? null,
        "1h": asFiniteNumber(row.previous_price_1h) ?? previous.previous?.["1h"] ?? null,
        "24h": asFiniteNumber(row.previous_price_24h) ?? previous.previous?.["24h"] ?? null,
      },
      changes: {
        "1m": asFiniteNumber(row.pct_1m) ?? previous.changes?.["1m"] ?? null,
        "3m": asFiniteNumber(row.pct_3m) ?? previous.changes?.["3m"] ?? null,
        "1h": asFiniteNumber(row.pct_1h) ?? previous.changes?.["1h"] ?? null,
        "24h": asFiniteNumber(row.pct_24h) ?? previous.changes?.["24h"] ?? null,
      },
      sampleTs: asFiniteNumber(row.sample_ts) ?? previous.sampleTs,
      label: row.live_label ?? previous.label,
      score: asFiniteNumber(row.live_score) ?? previous.score,
    });
  });
  return map;
}

const CHANGE_WINDOWS = [{ key: "1m", label: "1 min" }, { key: "3m", label: "3 min" }, { key: "1h", label: "60 min" }, { key: "24h", label: "24 hr" }];

function AssetLogo({ symbol, stock, iconUrl }) {
  const [attempt, setAttempt] = useState(0);
  // The backend-resolved icon (real coverage, via CoinGecko) arrives after the
  // static CDN guesses have often already been tried and exhausted. When it
  // shows up, retry from the top so it gets first crack instead of being lost
  // behind an `attempt` index that no longer matches this new source list.
  useEffect(() => {
    if (iconUrl) setAttempt(0);
  }, [iconUrl]);
  const sources = stock
    ? [`https://financialmodelingprep.com/image-stock/${encodeURIComponent(symbol)}.png`]
    : [
        ...(iconUrl ? [iconUrl] : []),
        `https://cdn.jsdelivr.net/gh/vadimmalykhin/binance-icons@master/crypto/${encodeURIComponent(symbol.toLowerCase())}.svg`,
        `https://cdn.jsdelivr.net/gh/spothq/cryptocurrency-icons@master/128/color/${encodeURIComponent(symbol.toLowerCase())}.png`,
      ];
  return <div className="mw-coin-avatar">
    {attempt < sources.length ? <img src={sources[attempt]} alt={`${symbol} logo`} loading="lazy" onError={() => setAttempt((value) => value + 1)} /> : <span title="Logo unavailable">{symbol.slice(0, 2)}</span>}
  </div>;
}


function formatRelativeTime(value) {
  if (!value) return "Just now";
  const ts = new Date(value).getTime();
  const deltaMinutes = Math.max(1, Math.round((Date.now() - ts) / 60000));
  if (deltaMinutes < 60) return `${deltaMinutes} min${deltaMinutes === 1 ? "" : "s"} ago`;
  const deltaHours = Math.round(deltaMinutes / 60);
  if (deltaHours < 24) return `${deltaHours} hr${deltaHours === 1 ? "" : "s"} ago`;
  const deltaDays = Math.round(deltaHours / 24);
  return `${deltaDays} day${deltaDays === 1 ? "" : "s"} ago`;
}

function formatDateTime(value) {
  if (!value) return "Pending";
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  }).format(new Date(value));
}

function initials(name) {
  const parts = String(name || "")
    .split(" ")
    .filter(Boolean)
    .slice(0, 2);
  if (!parts.length) return "MW";
  return parts.map((part) => part.charAt(0).toUpperCase()).join("");
}

function matchRoute(pathname) {
  if (
    protectedPaths.has(pathname) ||
    pathname === "/" ||
    publicScorecardPaths.has(pathname) ||
    pathname === PUBLIC_RISK_PATH ||
    pathname === "/login" ||
    pathname === "/signup" ||
    pathname === "/forgot-password" ||
    pathname === "/reset-password" ||
    Object.prototype.hasOwnProperty.call(legacyMemberRouteMap, pathname)
  ) {
    return { name: pathname, params: {} };
  }
  if (pathname.startsWith("/u/")) {
    return {
      name: "/u/:username",
      params: { username: decodeURIComponent(pathname.replace("/u/", "") || "janedoe") },
    };
  }
  return { name: "404", params: {} };
}

function useRouter() {
  const [pathname, setPathname] = useState(() => window.location.pathname || "/");

  useEffect(() => {
    const handlePopState = () => setPathname(window.location.pathname || "/");
    window.addEventListener("popstate", handlePopState);
    return () => window.removeEventListener("popstate", handlePopState);
  }, []);

  const navigate = (nextPath, options = {}) => {
    if (!nextPath) return;
    const next = nextPath.startsWith("/") ? nextPath : `/${nextPath}`;
    if (next !== window.location.pathname) {
      if (options.replace) {
        window.history.replaceState({}, "", next);
      } else {
        window.history.pushState({}, "", next);
      }
    }
    startTransition(() => setPathname(next));
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  return { pathname, navigate };
}

function AppLink({ to, navigate, className, children, accent = false, external = false, ...rest }) {
  return (
    <a
      {...rest}
      href={to}
      className={classNames(className, accent && "mw-link-accent")}
      onClick={(event) => {
        if (
          external ||
          event.defaultPrevented ||
          event.button !== 0 ||
          event.metaKey ||
          event.ctrlKey ||
          event.shiftKey ||
          event.altKey
        ) {
          return;
        }
        event.preventDefault();
        navigate(to);
      }}
    >
      {children}
    </a>
  );
}

/* Same lockup as the live board header; styles live in bhabit-alignment.css. */
function BhabitBrand() {
  return (
    <a className="bh-brand" href="/" aria-label="BHABIT home">
      <img className="bh-brand__mark" src={moonRabbitMark} alt="" width="28" height="28" />
      <span className="bh-brand__lockup">
        <img className="bh-brand__wordmark" src={bhabitWordmark} alt="" />
        <span className="bh-brand__tagline">Profit Buying Impulse</span>
      </span>
    </a>
  );
}

function PublicHeader({ navigate, session, currentPath }) {
  const navItems = [
    { label: "Live Board", to: "/" },
    { label: "Scorecard Preview", to: PUBLIC_SCORECARD_PATH },
    { label: "Risk Board", to: PUBLIC_RISK_PATH },
  ];

  return (
    <header className="mw-public-header">
      <BhabitBrand />
      <nav className="mw-public-nav" aria-label="Primary">
        {navItems.map((item) => (
          <a
            key={item.label}
            href={item.to}
            className={classNames(
              "mw-public-nav__link",
              currentPath === item.to && "is-active"
            )}
            onClick={(event) => {
              if (item.to.startsWith("/#")) return;
              event.preventDefault();
              navigate(item.to);
            }}
          >
            {item.label}
          </a>
        ))}
      </nav>
      <div className="mw-public-actions">
        {session.isAuthenticated ? (
          <>
            <AppLink
              to={APP_WATCHLISTS_PATH}
              navigate={navigate}
              className="mw-button mw-button--sm mw-button--ghost"
            >
              Watchlists
            </AppLink>
            <button type="button" className="mw-button mw-button--sm mw-button--primary">
              {session.plan}
            </button>
          </>
        ) : (
          <>
            <AppLink
              to="/login"
              navigate={navigate}
              className="mw-button mw-button--sm mw-button--ghost"
            >
              Login
            </AppLink>
            <AppLink
              to="/signup"
              navigate={navigate}
              className="mw-button mw-button--sm mw-button--primary"
              accent
            >
              Sign Up
            </AppLink>
          </>
        )}
      </div>
    </header>
  );
}

function PublicFooter() {
  return (
    <footer className="mw-public-footer">
      <BhabitBrand />
      <div className="mw-footer-links">
        <a href="/">Live Board</a>
        <a href="/login">Login</a>
        <a href="/signup">Sign Up</a>
      </div>
    </footer>
  );
}

function HomePage({ navigate }) {
  return (
    <div className="mw-home">
      <section className="mw-hero-card">
        <div className="mw-hero-copy">
          <p className="mw-eyebrow">Account-backed watchlists for a live market workflow</p>
          <h1>Access your watchlists anywhere</h1>
          <p className="mw-hero-text">
            Create an account, save watchlists to your BHABIT account, and pick up
            where you left off from another connected browser.
          </p>
          <div className="mw-hero-actions">
            <AppLink to="/signup" navigate={navigate} className="mw-button mw-button--primary" accent>
              Get Started
            </AppLink>
            <AppLink to={PUBLIC_SCORECARD_PATH} navigate={navigate} className="mw-button mw-button--ghost">
              Open Scorecard Preview
            </AppLink>
            <a href="#public-tier" className="mw-button mw-button--ghost">
              Explore Public Tier
            </a>
          </div>
        </div>
        <div className="mw-hero-rail">
          <div className="mw-hero-stat">
            <span className="mw-hero-stat__label">Sync status</span>
            <strong>Cross-device ready</strong>
            <span>Backend-backed watchlists, not browser-only state.</span>
          </div>
          <div className="mw-hero-grid">
            <article className="mw-surface">
              <span className="mw-surface__eyebrow">Browse publicly</span>
              <h3>Explore before you commit</h3>
              <p>Let guests see the value before asking them to create an account.</p>
            </article>
            <article className="mw-surface">
              <span className="mw-surface__eyebrow">Save to your account</span>
              <h3>Every list follows the user</h3>
              <p>Load the same watchlists at home, on mobile, or on a new machine.</p>
            </article>
          </div>
        </div>
      </section>

      <section className="mw-section" id="features">
        <div className="mw-section-heading">
          <p className="mw-eyebrow">How it works</p>
          <h2>Move from public exploration to personal tracking fast.</h2>
        </div>
        <div className="mw-step-grid">
          {[
            { title: "Browse publicly", copy: "Preview public content, pricing tiers, and example lists." },
            { title: "Create an account", copy: "Use signup or login to unlock your personal workspace." },
            { title: "Save watchlists", copy: "Create lists, add items, and keep notes close to each asset." },
            { title: "Access them anywhere", copy: "Sign in from another device and load the same saved data." },
          ].map((step, index) => (
            <article key={step.title} className="mw-step-card">
              <span className="mw-step-number">0{index + 1}</span>
              <h3>{step.title}</h3>
              <p>{step.copy}</p>
            </article>
          ))}
        </div>
      </section>

      <section className="mw-section">
        <div className="mw-section-heading">
          <p className="mw-eyebrow">Feature highlights</p>
          <h2>The product basics are intentionally tight.</h2>
        </div>
        <div className="mw-feature-grid">
          {[
            {
              title: "Cloud-synced watchlists",
              copy: "Watchlists live in the backend so they can be fetched after login on any device.",
            },
            {
              title: "Secure login",
              copy: "Session-backed account access with room to add device controls later.",
            },
            {
              title: "Personal dashboard",
              copy: "Surface recent lists, counts, shortcuts, and completion signals in one place.",
            },
            {
              title: "Public or private presence",
              copy: "Keep a public-facing portfolio or switch to private until you want to share.",
            },
          ].map((feature) => (
            <article key={feature.title} className="mw-surface">
              <h3>{feature.title}</h3>
              <p>{feature.copy}</p>
            </article>
          ))}
        </div>
      </section>

      <section className="mw-section" id="public-tier">
        <div className="mw-section-heading">
          <p className="mw-eyebrow">Public preview</p>
          <h2>Let prospects see the service before they sign in.</h2>
        </div>
        <div className="mw-showcase-grid">
          {publicShowcase.map((card) => (
            <article key={card.title} className="mw-showcase-card">
              <div className="mw-tag-row">
                {card.tags.map((tag) => (
                  <span key={tag} className="mw-tag">
                    {tag}
                  </span>
                ))}
              </div>
              <h3>{card.title}</h3>
              <p>{card.subtitle}</p>
            </article>
          ))}
        </div>
      </section>

      <section className="mw-section" id="pricing">
        <div className="mw-section-heading">
          <p className="mw-eyebrow">Tier preview</p>
          <h2>Keep version 1 focused, then expand from a stable core.</h2>
        </div>
        <div className="mw-pricing-grid">
          {tierCards.map((tier) => (
            <article key={tier.name} className="mw-pricing-card">
              <h3>{tier.name}</h3>
              <p>{tier.summary}</p>
              <ul>
                {tier.bullets.map((bullet) => (
                  <li key={bullet}>{bullet}</li>
                ))}
              </ul>
            </article>
          ))}
        </div>
      </section>
    </div>
  );
}

function AuthPage({ mode, navigate, onSubmit, isSubmitting = false, errorMessage = "" }) {
  const [formState, setFormState] = useState({
    name: "",
    email: "",
    password: "",
    confirmPassword: "",
    remember: true,
    acceptTerms: true,
  });

  const isSignup = mode === "signup";

  const handleChange = (key) => (event) => {
    const value = event.target.type === "checkbox" ? event.target.checked : event.target.value;
    setFormState((current) => ({ ...current, [key]: value }));
  };

  const handleSubmit = (event) => {
    event.preventDefault();
    onSubmit(formState, mode);
  };

  return (
    <section className="mw-auth-layout">
      <div className="mw-auth-card">
        <h1>{isSignup ? "Create your account" : "Log in"}</h1>
        <p className="mw-auth-intro">
          {isSignup
            ? "Save your watchlists and open them on any device."
            : "Open your saved watchlists and portfolio."}
        </p>
        <form className="mw-auth-form" onSubmit={handleSubmit}>
          {isSignup ? (
            <label className="mw-field">
              <span>Full Name</span>
              <input
                type="text"
                placeholder="Jane Doe"
                value={formState.name}
                onChange={handleChange("name")}
                required
              />
            </label>
          ) : null}
          <label className="mw-field">
            <span>Email</span>
            <input
              type="email"
              placeholder="jane@example.com"
              autoComplete="email"
              value={formState.email}
              onChange={handleChange("email")}
              required
            />
          </label>
          <PasswordField
            label="Password"
            placeholder="Enter your password"
            autoComplete={isSignup ? "new-password" : "current-password"}
            value={formState.password}
            onChange={handleChange("password")}
            required
          />
          {isSignup ? (
            <PasswordField
              label="Confirm Password"
              placeholder="Confirm your password"
              autoComplete="new-password"
              value={formState.confirmPassword}
              onChange={handleChange("confirmPassword")}
              required
            />
          ) : null}

          <div className="mw-checkbox-group">
            {isSignup ? (
              <label className="mw-check">
                <input
                  type="checkbox"
                  checked={formState.acceptTerms}
                  onChange={handleChange("acceptTerms")}
                />
                <span>I agree to the terms and privacy policy.</span>
              </label>
            ) : (
              <label className="mw-check">
                <input
                  type="checkbox"
                  checked={formState.remember}
                  onChange={handleChange("remember")}
                />
                <span>Remember me on this device.</span>
              </label>
            )}
          </div>

          <button
            type="submit"
            className="mw-button mw-button--primary mw-button--block"
            disabled={isSubmitting}
          >
            {isSubmitting ? "Saving..." : isSignup ? "Create Account" : "Log In"}
          </button>
          {errorMessage ? <p className="mw-auth-feedback mw-auth-feedback--error">{errorMessage}</p> : null}
        </form>
        <div className="mw-auth-links">
          {isSignup ? (
            <p>
              Already have an account?{" "}
              <AppLink to="/login" navigate={navigate}>
                Log in
              </AppLink>
            </p>
          ) : (
            <>
              <AppLink to="/forgot-password" navigate={navigate}>
                Forgot password?
              </AppLink>
              <p>
                Need an account?{" "}
                <AppLink to="/signup" navigate={navigate}>
                  Sign up
                </AppLink>
              </p>
            </>
          )}
        </div>
      </div>
    </section>
  );
}

function ForgotPasswordPage({ navigate }) {
  const [email, setEmail] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [notice, setNotice] = useState("");
  const [devResetLink, setDevResetLink] = useState("");
  const [errorMessage, setErrorMessage] = useState("");

  const handleSubmit = async (event) => {
    event.preventDefault();
    setIsSubmitting(true);
    setErrorMessage("");
    setDevResetLink("");
    try {
      const payload = await apiRequest("/api/auth/forgot-password", {
        method: "POST",
        body: { email },
      });
      // The backend answers identically whether or not the address exists.
      setNotice(payload?.message || "If an account exists for that email, we sent reset instructions.");
      setDevResetLink(payload?.dev_reset_link || "");
    } catch (error) {
      setErrorMessage(error.message || "Could not send reset instructions.");
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <section className="mw-auth-layout">
      <div className="mw-auth-card">
        <h1>Reset your password</h1>
        <p className="mw-auth-intro">
          Enter the email on your account and we will send a link for choosing a new
          password. The link expires in 30 minutes.
        </p>
        {notice ? <p className="mw-auth-feedback">{notice}</p> : null}
        {devResetLink ? (
          <div className="mw-auth-feedback">
            <p>Local development email is not configured. Use this one-time reset link on this machine:</p>
            <p>
              <a className="mw-inline-link" href={devResetLink}>Open reset link</a>
            </p>
            <code>{devResetLink}</code>
          </div>
        ) : null}
        <form className="mw-auth-form" onSubmit={handleSubmit}>
          <label className="mw-field">
            <span>Email</span>
            <input
              type="email"
              placeholder="jane@example.com"
              autoComplete="email"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              required
            />
          </label>
          <button
            type="submit"
            className="mw-button mw-button--primary mw-button--block"
            disabled={isSubmitting}
          >
            {isSubmitting ? "Sending..." : "Send Reset Link"}
          </button>
          {errorMessage ? (
            <p className="mw-auth-feedback mw-auth-feedback--error">{errorMessage}</p>
          ) : null}
        </form>
        <div className="mw-auth-links">
          <p>
            Remembered it?{" "}
            <AppLink to="/login" navigate={navigate}>
              Log in
            </AppLink>
          </p>
        </div>
      </div>
    </section>
  );
}

function ResetPasswordPage({ navigate }) {
  const token = useMemo(() => {
    if (typeof window === "undefined") return "";
    return new URLSearchParams(window.location.search).get("token") || "";
  }, []);

  const [tokenState, setTokenState] = useState(token ? "checking" : "invalid");
  const [formState, setFormState] = useState({ password: "", confirmPassword: "" });
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    if (!token) return undefined;
    let cancelled = false;
    (async () => {
      try {
        const payload = await apiRequest(
          `/api/auth/reset-password/validate?token=${encodeURIComponent(token)}`
        );
        if (!cancelled) setTokenState(payload?.valid ? "valid" : "invalid");
      } catch {
        if (!cancelled) setTokenState("invalid");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [token]);

  const handleChange = (key) => (event) => {
    setFormState((current) => ({ ...current, [key]: event.target.value }));
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    setErrorMessage("");
    if (formState.password !== formState.confirmPassword) {
      setErrorMessage("Passwords do not match.");
      return;
    }
    setIsSubmitting(true);
    try {
      const payload = await apiRequest("/api/auth/reset-password", {
        method: "POST",
        body: { token, password: formState.password },
      });
      setNotice(payload?.message || "Password updated. You can log in now.");
      setTokenState("done");
    } catch (error) {
      setErrorMessage(error.message || "Could not reset your password.");
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <section className="mw-auth-layout">
      <div className="mw-auth-card">
        <h1>Choose a new password</h1>

        {tokenState === "checking" ? <p>Checking your reset link...</p> : null}

        {tokenState === "invalid" ? (
          <>
            <p>This reset link is invalid or has expired. Reset links last 30 minutes and work once.</p>
            <div className="mw-auth-links">
              <p>
                <AppLink to="/forgot-password" navigate={navigate}>
                  Request a new link
                </AppLink>
              </p>
            </div>
          </>
        ) : null}

        {tokenState === "done" ? (
          <>
            <p className="mw-auth-feedback">{notice}</p>
            <button
              type="button"
              className="mw-button mw-button--primary mw-button--block"
              onClick={() => navigate("/login")}
            >
              Go to Log In
            </button>
          </>
        ) : null}

        {tokenState === "valid" ? (
          <>
            <p>Pick something at least 8 characters long. Signing in again on your other devices will be required.</p>
            <form className="mw-auth-form" onSubmit={handleSubmit}>
              <PasswordField
                label="New Password"
                placeholder="Enter a new password"
                autoComplete="new-password"
                value={formState.password}
                onChange={handleChange("password")}
                minLength={8}
                required
              />
              <PasswordField
                label="Confirm New Password"
                placeholder="Re-enter the new password"
                autoComplete="new-password"
                value={formState.confirmPassword}
                onChange={handleChange("confirmPassword")}
                minLength={8}
                required
              />
              <button
                type="submit"
                className="mw-button mw-button--primary mw-button--block"
                disabled={isSubmitting}
              >
                {isSubmitting ? "Saving..." : "Update Password"}
              </button>
              {errorMessage ? (
                <p className="mw-auth-feedback mw-auth-feedback--error">{errorMessage}</p>
              ) : null}
            </form>
          </>
        ) : null}
      </div>
    </section>
  );
}

function MemberShell({
  session,
  navigate,
  currentPath,
  watchlists,
  children,
  onLogout,
}) {
  const navItems = [
    { label: "Live Board", to: "/", external: true, Icon: Activity },
    { label: "Dashboard", to: APP_DASHBOARD_PATH, Icon: LayoutDashboard },
    { label: "Watchlists", to: APP_WATCHLISTS_PATH, Icon: ListChecks },
    { label: "Portfolio", to: APP_PORTFOLIO_PATH, Icon: Wallet },
    { label: "Alerts", to: APP_ALERTS_PATH, Icon: Bell },
    { label: "Risk Board", to: APP_RISK_PATH, Icon: ShieldAlert },
    { label: "Scorecard", to: APP_SCORECARD_PATH, Icon: ClipboardCheck },
    { label: "Settings", to: APP_SETTINGS_PATH, Icon: Settings },
  ];
  // The sidebar is a slim icon rail that opens over the page on hover or
  // keyboard focus; pinning keeps it open and gives it its own column again.
  const [pinned, setPinned] = useState(() => {
    try { return localStorage.getItem("mw_sidebar_pinned") === "1"; } catch { return false; }
  });
  const togglePinned = () => setPinned((value) => {
    try { localStorage.setItem("mw_sidebar_pinned", value ? "0" : "1"); } catch { /* storage blocked */ }
    return !value;
  });

  const totalItems = watchlists.reduce((count, watchlist) => count + watchlist.items.length, 0);

  return (
    <div className={classNames("mw-member-shell", pinned ? "is-pinned" : "is-rail")}>
      <aside className="mw-sidebar">
        <div className="mw-sidebar__brand">
          <BhabitBrand />
        </div>

        <div className="mw-user-card">
          <div className="mw-avatar">{initials(session.name)}</div>
          <div className="mw-sidebar__label">
            <strong>{session.name}</strong>
            <span>@{session.username}</span>
          </div>
        </div>

        <nav className="mw-sidebar__nav" aria-label="Workspace">
          {navItems.map((item) => (
            <AppLink
              key={item.to}
              to={item.to}
              navigate={navigate}
              external={item.external}
              className={classNames(
                "mw-sidebar__link",
                currentPath === item.to && "is-active"
              )}
              title={item.label}
              aria-current={currentPath === item.to ? "page" : undefined}
            >
              <item.Icon className="mw-sidebar__icon" size={18} strokeWidth={1.75} aria-hidden="true" />
              <span className="mw-sidebar__label">{item.label}</span>
            </AppLink>
          ))}
        </nav>

        <div className="mw-sidebar__meta">
          <div>
            <span>Watchlists</span>
            <strong>{watchlists.length}</strong>
          </div>
          <div>
            <span>Saved items</span>
            <strong>{totalItems}</strong>
          </div>
        </div>

        <div className="mw-sidebar__footer">
          <AppLink to={`/u/${session.username}`} navigate={navigate} className="mw-sidebar__link" title="View public profile">
            <UserRound className="mw-sidebar__icon" size={18} strokeWidth={1.75} aria-hidden="true" />
            <span className="mw-sidebar__label">View public profile</span>
          </AppLink>
          <button type="button" className="mw-sidebar__link" title="Log out" onClick={onLogout}>
            <LogOut className="mw-sidebar__icon" size={18} strokeWidth={1.75} aria-hidden="true" />
            <span className="mw-sidebar__label">Log out</span>
          </button>
          <button type="button" className="mw-sidebar__link mw-sidebar__pin" aria-pressed={pinned} title={pinned ? "Collapse sidebar" : "Keep sidebar open"} onClick={togglePinned}>
            {pinned ? <PinOff className="mw-sidebar__icon" size={18} strokeWidth={1.75} aria-hidden="true" /> : <Pin className="mw-sidebar__icon" size={18} strokeWidth={1.75} aria-hidden="true" />}
            <span className="mw-sidebar__label">{pinned ? "Collapse sidebar" : "Keep sidebar open"}</span>
          </button>
        </div>
      </aside>

      <main className="mw-workspace" key={session.id || session.email || session.username}>
        {![APP_PORTFOLIO_PATH, APP_ALERTS_PATH, APP_SCORECARD_PATH].includes(currentPath) && <header className="mw-member-header">
          <div>
            <p className="mw-eyebrow">Member workspace</p>
            <h1>
              {navItems.find((item) => item.to === currentPath)?.label || "Workspace"}
            </h1>
          </div>
          <div className="mw-member-header__meta">
            <span className="mw-status-chip">
              {session.isAuthenticated ? "Authenticated session" : "Preview mode"}
            </span>
            <span className="mw-status-chip mw-status-chip--accent">{session.plan}</span>
          </div>
        </header>}
        <DeskProvider>{children}</DeskProvider>
      </main>
    </div>
  );
}

function DashboardPage({ session, watchlists, portfolio, navigate }) {
  const savedItems = watchlists.reduce((count, watchlist) => count + watchlist.items.length, 0);
  const profileCompletion = Math.round(
    ([
      portfolio.displayName,
      portfolio.bio,
      portfolio.website,
      portfolio.visibility,
      portfolio.featuredWatchlistIds.length > 0 ? "featured" : "",
    ].filter(Boolean).length /
      5) *
      100
  );

  const recentLists = [...watchlists]
    .sort((left, right) => new Date(right.updatedAt) - new Date(left.updatedAt))
    .slice(0, 3);

  return (
    <div className="mw-stack">
      <section className="mw-board">
        <article className="mw-panel mw-panel--hero">
          <div>
            <p className="mw-eyebrow">Welcome back</p>
            <h2>{session.name}</h2>
            <p>
              Your saved watchlists are ready to load anywhere you sign in. Keep the
              product loop tight: build lists, refine them, and share the public profile later.
            </p>
          </div>
          <div className="mw-inline-actions">
            <AppLink to={APP_WATCHLISTS_PATH} navigate={navigate} className="mw-button mw-button--primary">
              New Watchlist
            </AppLink>
            <AppLink to={APP_PORTFOLIO_PATH} navigate={navigate} className="mw-button mw-button--ghost">
              View Portfolio
            </AppLink>
          </div>
        </article>

        <div className="mw-stat-grid">
          <article className="mw-panel mw-stat-card">
            <span>Watchlists</span>
            <strong>{watchlists.length}</strong>
          </article>
          <article className="mw-panel mw-stat-card">
            <span>Saved Items</span>
            <strong>{savedItems}</strong>
          </article>
          <article className="mw-panel mw-stat-card">
            <span>Profile Complete</span>
            <strong>{profileCompletion}%</strong>
          </article>
        </div>
      </section>

      <section className="mw-dashboard-grid">
        <article className="mw-panel">
          <div className="mw-panel__header">
            <h3>Recent Watchlists</h3>
            <span>Updated recently</span>
          </div>
          <ul className="mw-list">
            {recentLists.map((watchlist) => (
              <li key={watchlist.id} className="mw-list__row">
                <div>
                  <strong>{watchlist.name}</strong>
                  <span>{watchlist.items.length} items</span>
                </div>
                <span>{formatRelativeTime(watchlist.updatedAt)}</span>
              </li>
            ))}
          </ul>
        </article>

        <article className="mw-panel">
          <div className="mw-panel__header">
            <h3>Quick Actions</h3>
            <span>Keep the workflow moving</span>
          </div>
          <div className="mw-action-grid">
            <AppLink to={APP_WATCHLISTS_PATH} navigate={navigate} className="mw-action-card">
              <strong>Manage watchlists</strong>
              <span>Create, rename, filter, and refine the core data.</span>
            </AppLink>
            <AppLink to={APP_PORTFOLIO_PATH} navigate={navigate} className="mw-action-card">
              <strong>Open Portfolio Mode</strong>
              <span>Review private Coinbase holdings, cost-basis coverage, and current BHABIT reads.</span>
            </AppLink>
            <AppLink to={APP_SETTINGS_PATH} navigate={navigate} className="mw-action-card">
              <strong>Review settings</strong>
              <span>Handle sessions, passwords, notifications, and account controls.</span>
            </AppLink>
          </div>
        </article>
      </section>
    </div>
  );
}

// View choices (sort, window, layout) are per account: one browser can be
// shared, and guest choices must not leak into a member's lists.
const WATCHLIST_VIEWS_KEY = "mw_watchlist_views_v1";
export const watchlistViewsKey = (owner) => `${WATCHLIST_VIEWS_KEY}:${owner || "guest"}`;

function ResultCell({ result }) {
  const { held, pnl, pct } = result;
  const tone = signClass(held ? pnl : pct);
  return <div className={classNames("mw-watchlist-pnl", tone)}>
    {held ? (pnl === null ? <small>Cost unknown</small> : <><strong>{signedMoney(pnl)}</strong>{pct === null ? null : <small>{percent(pct, { signed: true })}</small>}</>)
      : pct === null ? <small>Not held</small> : <><strong>{percent(pct, { signed: true })}</strong><small>since added · not held</small></>}
  </div>;
}

export function WatchlistsPage({
  owner = "guest",
  watchlists,
  selectedWatchlistId,
  setSelectedWatchlistId,
  onCreateWatchlist,
  onRenameWatchlist,
  onDeleteWatchlist,
  onAddItem,
  onRemoveItem,
  onUpdateWatchlistNotes,
  onUpdateItemNotes,
  syncMessage = "",
}) {
  const selectedWatchlist =
    watchlists.find((watchlist) => watchlist.id === selectedWatchlistId) || watchlists[0];
  const [nameDraft, setNameDraft] = useState(selectedWatchlist?.name || "");
  const [itemDraft, setItemDraft] = useState("");
  const [filterQuery, setFilterQuery] = useState("");
  const [listPreferences, setListPreferences] = useState(() => {
    try { return JSON.parse(localStorage.getItem(watchlistViewsKey(owner)) || "{}"); } catch { return {}; }
  });
  const preferences = listPreferences[selectedWatchlist?.id] || {};
  const sortBy = preferences.sort || "gainers";
  const changeWindow = preferences.window || "24h";
  const view = preferences.view || "list";
  const showScore = preferences.score !== false;
  const showNotes = preferences.notes === true;
  const [picking, setPicking] = useState(false); // whether each coin has a box, to copy some to another list
  const [selectedAssets, setSelectedAssets] = useState([]);
  const [copying, setCopying] = useState(false);
  const stopPicking = () => { setPicking(false); setSelectedAssets([]); };
  const copySelected = async (copy) => {
    setCopying(true);
    try { await copy(); stopPicking(); } finally { setCopying(false); }
  };
  const updatePreferences = (patch) => setListPreferences((current) => ({ ...current, [selectedWatchlist.id]: { ...current[selectedWatchlist.id], ...patch } }));
  useEffect(() => { try { localStorage.setItem(watchlistViewsKey(owner), JSON.stringify(listPreferences)); } catch {} }, [owner, listPreferences]);
  useEffect(() => { stopPicking(); }, [selectedWatchlist?.id]);
  const feed = useData();
  const [requestedQuotes, setRequestedQuotes] = useState(null);
  const marketBySymbol = useMemo(() => buildMarketBySymbol({
    data: { ...(feed?.data || {}), quotes: requestedQuotes?.quotes || {} },
  }), [feed?.data, requestedQuotes]);
  const [dayMarket, setDayMarket] = useState(null);
  const marketStatus = requestedQuotes
    ? requestedQuotes.stale ? "error" : "ready"
    : feed?.loading ? "loading" : feed?.connectionStatus === "LIVE" ? "ready" : "error";
  const deferredFilter = useDeferredValue(filterQuery);
  // The owner's Coinbase holdings, for profit and loss. Anyone else has none.
  const [holdings, setHoldings] = useState(null);
  useEffect(() => {
    let cancelled = false;
    const load = () => fetchPortfolio()
      .then((payload) => {
        if (!cancelled) setHoldings(new Map((payload?.holdings || []).filter((row) => !row.is_cash).map((row) => [row.symbol, row])));
      })
      .catch(() => {});
    load();
    const timer = window.setInterval(load, 60000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [owner]);

  useEffect(() => {
    setNameDraft(selectedWatchlist?.name || "");
  }, [selectedWatchlist?.id, selectedWatchlist?.name]);

  useEffect(() => {
    const symbols = (selectedWatchlist?.items || []).map((item) => normalizeMarketSymbol(item.itemKey)).filter(Boolean);
    if (!symbols.length) { setRequestedQuotes({ quotes: {}, matched: 0, requested: 0 }); return undefined; }
    const controller = new AbortController();
    let timer;
    const load = async () => {
      try {
        const response = await fetch(`${getBackendBase()}/api/watchlist-market/quotes?symbols=${encodeURIComponent(symbols.join(","))}`, { signal: controller.signal });
        if (!response.ok) throw new Error("unavailable");
        const payload = await response.json();
        if (!controller.signal.aborted) setRequestedQuotes(payload);
      } catch (_error) {
        if (!controller.signal.aborted) setRequestedQuotes((last) => last ? { ...last, stale: true } : null);
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(load, 60000);
      }
    };
    load();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [selectedWatchlist?.id, selectedWatchlist?.items]);

  useEffect(() => {
    let cancelled = false;
    const load24h = async () => {
      try {
        const response = await fetch(`${getBackendBase()}/api/watchlist-market/24h`);
        if (!response.ok) throw new Error("unavailable");
        const payload = await response.json();
        if (!cancelled) setDayMarket(payload);
      } catch (_error) {
        if (!cancelled) setDayMarket((last) => last ? { ...last, stale: true } : null);
      }
    };
    load24h();
    const timer = window.setInterval(load24h, 60000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, []);

  const visibleItems = useMemo(() => {
    const nextItems = [...(selectedWatchlist?.items || [])];
    const query = deferredFilter.trim().toLowerCase();
    const filtered = query
      ? nextItems.filter((item) => {
          return [item.title, item.itemKey, item.itemType, item.notes]
            .join(" ")
            .toLowerCase()
            .includes(query);
        })
      : nextItems;

    filtered.sort((left, right) => {
      if (sortBy === "title") return left.title.localeCompare(right.title);
      if (sortBy === "updated") return right.position - left.position;
      if (["gainers", "losers", "movers", "price", "score"].includes(sortBy)) {
        const metric = (item) => {
          const symbol = normalizeMarketSymbol(item.itemKey);
          if (guessItemType(symbol) === "Stock") return null;
          const market = marketBySymbol.get(symbol);
          const day = dayMarket?.products?.[`${symbol}-USD`];
          if (sortBy === "price") return market?.price ?? day?.price ?? null;
          if (sortBy === "score") return market?.score ?? null;
          const value = changeWindow === "24h" || changeWindow === "all" ? day?.pct_24h : market?.changes?.[changeWindow];
          return value == null ? null : sortBy === "movers" ? Math.abs(value) : value;
        };
        const a = metric(left), b = metric(right);
        if (a == null && b != null) return 1;
        if (b == null && a != null) return -1;
        if (a != null && b != null && a !== b) return sortBy === "losers" ? a - b : b - a;
      }
      return left.position - right.position;
    });

    return filtered;
  }, [deferredFilter, selectedWatchlist?.items, sortBy, marketBySymbol, dayMarket, changeWindow]);

  const iconableSymbols = useMemo(
    () =>
      visibleItems
        .map((item) => normalizeMarketSymbol(item.itemKey))
        .filter((symbol) => guessItemType(symbol) !== "Stock"),
    [visibleItems]
  );
  const coinIcons = useCoinIconMap(iconableSymbols);
  // "All" sorts by 24 hours, so that is the column the list highlights.
  const sortWindow = changeWindow === "all" ? "24h" : changeWindow;

  if (!selectedWatchlist) {
    return (
      <section className="mw-panel">
        <h2>No watchlists yet</h2>
        <p>Create the first watchlist to start shaping the member workflow.</p>
        <button type="button" className="mw-button mw-button--primary" onClick={onCreateWatchlist}>
          Create Watchlist
        </button>
      </section>
    );
  }

  const gridClass = classNames("mw-watchlist-grid", `mw-watchlist-grid--${view}`);

  const priceFor = (symbol) => marketBySymbol.get(symbol)?.price ?? dayMarket?.products?.[`${symbol}-USD`]?.price ?? null;
  const resultFor = (item) => {
    const symbol = normalizeMarketSymbol(item.itemKey);
    return coinResult(holdings?.get(symbol), priceFor(symbol), item.addedPrice);
  };
  const heatRows = visibleItems.map((item) => {
    const symbol = normalizeMarketSymbol(item.itemKey);
    const pct = asFiniteNumber(marketBySymbol.get(symbol)?.changes?.["24h"] ?? dayMarket?.products?.[`${symbol}-USD`]?.pct_24h);
    return { item, heat: heatOf(pct), result: holdings ? resultFor(item) : null };
  });
  // Until Coinbase answers there is nothing to group by.
  const groups = heatRows.some((row) => row.heat !== "unknown") ? groupByHeat(heatRows) : null;
  // Cold reads worst first unless another order was picked.
  if (groups && !preferences.sort) groups.find((group) => group.key === "cold")?.main.reverse();
  const searching = Boolean(deferredFilter.trim());

  const listHead = () => (
            <div className="mw-watchlist-listhead" aria-hidden="true">
              {picking ? <span /> : null}<span /><span>Asset</span><span className="is-num">Price</span>
              {CHANGE_WINDOWS.map((window) => <span key={window.key} className={classNames("is-num", sortWindow === window.key && "is-selected")}>{window.label}</span>)}
              {holdings ? <span className="is-num">Profit / loss</span> : null}
              <span>{showScore ? "Read" : ""}</span><span />
            </div>
  );
  const renderItem = (item) => {
              const symbol = normalizeMarketSymbol(item.itemKey);
              const market = marketBySymbol.get(symbol);
              const stock = guessItemType(symbol) === "Stock";
              const dayQuote = stock ? null : dayMarket?.products?.[`${symbol}-USD`];
              const dayStale = dayMarket?.stale || !dayMarket?.updated_at || Date.now() / 1000 - dayMarket.updated_at > 120;
              const quoteUpdatedAt = market?.sampleTs || requestedQuotes?.updated_at || (Number(feed?.data?.updated_at) > 1e12 ? Number(feed.data.updated_at) / 1000 : Number(feed?.data?.updated_at));
              const quoteStale = marketStatus !== "ready" || !quoteUpdatedAt || Date.now() / 1000 - quoteUpdatedAt > 90;
              const changes = { ...market?.changes, "24h": asFiniteNumber(market?.changes?.["24h"] ?? dayQuote?.pct_24h) };
              const previousPrices = { ...market?.previous, "24h": asFiniteNumber(market?.previous?.["24h"] ?? dayQuote?.previous_price) };
              // The list view has room for every window, so it shows them all as
              // aligned columns and only highlights the one the list sorts by.
              const windows = view === "list" || changeWindow === "all" ? CHANGE_WINDOWS : CHANGE_WINDOWS.filter((window) => window.key === changeWindow);
              const previousKey = changeWindow === "all" ? null : changeWindow;
              const title = formatItemTitle(symbol);
              const price = stock ? null : market?.price ?? dayQuote?.price;
              return (
                <article className="mw-watchlist-asset" key={item.id}>
                  <div className="mw-watchlist-asset__identity">
                    {picking ? <input type="checkbox" className="mw-watchlist-select" aria-label={`Select ${symbol}`} checked={selectedAssets.includes(symbol)} disabled={copying}
                      onChange={(event) => setSelectedAssets((current) => event.target.checked ? [...current, symbol] : current.filter((value) => value !== symbol))} /> : null}
                    {stock
                      ? <AssetLogo key={symbol} symbol={symbol} stock={stock} iconUrl={null} />
                      : <CoinOpen symbol={symbol} source="watchlists" mark>
                        <AssetLogo key={symbol} symbol={symbol} stock={stock} iconUrl={coinIcons.get(symbol)} />
                      </CoinOpen>}
                    <div className="mw-watchlist-asset__name">
                      <h3>{stock ? symbol : <CoinOpen symbol={symbol} source="watchlists">{symbol}</CoinOpen>}</h3>
                      {title && title.toUpperCase() !== symbol ? <p>{title}</p> : null}
                    </div>
                  </div>
                  <div className="mw-watchlist-asset__price">
                    {/* Board row pattern: current price over the selected period's
                        previous price, then the change in its own column. */}
                    <div className="mw-quote">
                      <strong className="mw-quote__current">{formatMoney(price)}</strong>
                      {previousKey && previousPrices[previousKey] != null && price != null
                        ? <span className="mw-quote__previous">{formatMoney(previousPrices[previousKey])}</span>
                        : null}
                      <small className="mw-quote__status">{stock ? "Stock feed not connected" : price == null ? "Quote unavailable" : market?.price != null ? quoteStale ? "Stale quote" : "Live · USD" : dayStale ? "Stale quote" : "Coinbase · 60s refresh"}</small>
                    </div>
                    <div className="mw-watchlist-changes">
                      {windows.map((window) => {
                        const pct = stock ? null : changes[window.key];
                        const stale = window.key === "24h" ? dayStale : quoteStale;
                        const previous = previousPrices[window.key];
                        return <span
                          key={window.key}
                          className={classNames("mw-market-move", pct > 0 ? "is-up" : pct < 0 ? "is-down" : "", sortWindow === window.key && "is-selected")}
                          title={pct == null ? `${window.label}: change unavailable` : previous == null || price == null ? `${window.label}: previous price unavailable` : `${window.label}: ${formatMoney(previous)} → ${formatMoney(price)}`}
                        >
                          <small>{window.label}</small> <em>{pct == null ? (view === "list" ? "—" : "Unavailable") : formatPercent(pct)}{pct != null && stale ? " · Stale" : ""}</em>
                        </span>;
                      })}
                    </div>
                  </div>
                  {holdings ? <ResultCell result={resultFor(item)} /> : null}
                  {showScore ? <div className="mw-watchlist-asset__meta">
                    {market?.score !== null && market?.score !== undefined ? <span>Live score {Math.round(market.score)}</span> : null}
                    {market?.label ? <span>{liveLabelWords(market.label)}</span> : null}
                  </div> : null}
                  {showNotes ? <input
                    type="text"
                    aria-label={`${symbol} notes`}
                    key={`${item.id}:${item.notes}`}
                    placeholder="Add your own note"
                    defaultValue={/^(Auto-added from portfolio|New entry\.)$/i.test((item.notes || "").trim()) ? "" : item.notes}
                    onBlur={(event) =>
                      onUpdateItemNotes(selectedWatchlist.id, item.id, event.target.value)
                    }
                  /> : null}
                  <button
                    type="button"
                    className="mw-watchlist-remove"
                    title={`Remove ${symbol}`}
                    aria-label={`Remove ${symbol}`}
                    onClick={() => onRemoveItem(selectedWatchlist.id, item.id)}
                  >
                    &times;
                  </button>
                </article>
              );
  };

  return (
    <section className="mw-watchlists-layout">
      <aside className="mw-panel mw-watchlists-sidebar">
        <div className="mw-panel__header">
          <div>
            <h3>Watchlists</h3>
            <span>Separate lists for different strategies</span>
          </div>
          <button type="button" className="mw-button mw-button--primary" onClick={onCreateWatchlist}>
            + New Watchlist
          </button>
        </div>

        <div className="mw-watchlist-list">
          {watchlists.map((watchlist) => (
            <button
              key={watchlist.id}
              type="button"
              className={classNames(
                "mw-watchlist-chip",
                watchlist.id === selectedWatchlist.id && "is-active"
              )}
              onClick={() => setSelectedWatchlistId(watchlist.id)}
            >
              <strong>{watchlist.name}</strong>
              <span>{watchlist.items.length} items</span>
            </button>
          ))}
        </div>
      </aside>

      <div className="mw-watchlists-main">
        <article className="mw-panel">
          <div className="mw-panel__header">
            <div>
              <span className="mw-eyebrow">Selected watchlist</span>
              <h2>{selectedWatchlist.name}</h2>
              <p>Last updated {formatRelativeTime(selectedWatchlist.updatedAt)}</p>
            </div>
            <div className="mw-inline-actions">
              <button
                type="button"
                className="mw-button mw-button--ghost"
                onClick={() => onRenameWatchlist(selectedWatchlist.id, nameDraft)}
              >
                Rename
              </button>
              <button
                type="button"
                className="mw-button mw-button--ghost mw-button--danger"
                onClick={() => onDeleteWatchlist(selectedWatchlist.id)}
              >
                Delete
              </button>
            </div>
          </div>

          <div className="mw-watchlist-toolbar">
            <label className="mw-field">
              <span>Watchlist Name</span>
              <input
                type="text"
                value={nameDraft}
                onChange={(event) => setNameDraft(event.target.value)}
              />
            </label>
            <label className="mw-field mw-field--grow">
              <span>Search or Add Item</span>
              <div className="mw-inline-field">
                <input
                  type="text"
                  placeholder="Type a symbol or name"
                  value={itemDraft}
                  onChange={(event) => setItemDraft(event.target.value)}
                />
                <button
                  type="button"
                  className="mw-button mw-button--primary"
                  onClick={() => {
                    onAddItem(selectedWatchlist.id, itemDraft);
                    setItemDraft("");
                  }}
                >
                  Add
                </button>
              </div>
            </label>
          </div>

          <div className="mw-watchlist-filters">
            <label className="mw-field mw-field--grow">
              <span>Filter Items</span>
              <input
                type="text"
                placeholder="Filter by name, symbol, type, or note"
                value={filterQuery}
                onChange={(event) => setFilterQuery(event.target.value)}
              />
            </label>
            <div className="mw-pill-row">
              {[
                { value: "gainers", label: "Top gainers" },
                { value: "losers", label: "Top losers" },
                { value: "movers", label: "Biggest moves" },
                { value: "price", label: "Highest price" },
                { value: "score", label: "Highest score" },
                { value: "position", label: "Saved order" },
                { value: "title", label: "A–Z" },
                { value: "updated", label: "Newest" },
              ].map((option) => (
                <button
                  key={option.value}
                  type="button"
                  className={classNames(
                    "mw-pill",
                    sortBy === option.value && "is-active"
                  )}
                  aria-pressed={sortBy === option.value}
                  onClick={() => updatePreferences({ sort: option.value })}
                >
                  {option.label}
                </button>
              ))}
            </div>
          </div>

          <div className="mw-watchlist-marketbar">
            {(() => {
              const matched = visibleItems.filter((item) => marketBySymbol.has(normalizeMarketSymbol(item.itemKey))).length;
              return <>
                <span>Coinbase ticks {marketStatus === "loading" && !matched
                  ? "loading…"
                  : <StatusChip status={feedStatus({ hasData: matched > 0, failing: marketStatus === "error" })}
                    title={marketStatus === "error" ? "The tick feed is not updating; prices may be old" : undefined} />}</span>
                <strong>{matched}/{visibleItems.length} matched</strong>
              </>;
            })()}
          </div>

          <div className="mw-watchlist-windows" role="group" aria-label="Price change period">
            <span>Price change</span>
            {[...CHANGE_WINDOWS, { key: "all", label: "All" }].map((window) => (
              <button type="button" key={window.key} aria-pressed={changeWindow === window.key} onClick={() => updatePreferences({ window: window.key })}>{window.label}</button>
            ))}
          </div>
          <div className="mw-watchlist-display">
            <div className="mw-watchlist-windows" role="group" aria-label="Watchlist view">
              {[{ key: "cards", label: "Cards" }, { key: "compact", label: "Compact" }, { key: "list", label: "List" }].map((option) => <button key={option.key} type="button" aria-pressed={view === option.key} onClick={() => updatePreferences({ view: option.key })}>{option.label}</button>)}
            </div>
            <label><input type="checkbox" checked={showScore} onChange={(event) => updatePreferences({ score: event.target.checked })} /> Score &amp; market read</label>
            <label><input type="checkbox" checked={showNotes} onChange={(event) => updatePreferences({ notes: event.target.checked })} /> My notes</label>
            <a className="mw-pill" href="/app/risk-board">Entry &amp; protection levels</a>
            {selectedWatchlist.items.length ? <button type="button" className="mw-pill" disabled={copying} onClick={() => (picking ? stopPicking() : setPicking(true))}>
              {picking ? "Cancel copying" : "Copy coins to another list"}
            </button> : null}
          </div>
          <p className="mw-watchlist-help">{changeWindow === "all" ? "Performance sorting uses 24 hours. " : ""}Missing values sort last.</p>
          {picking ? <div className="mw-watchlist-selection">
            <strong role="status">{selectedAssets.length ? `${selectedAssets.length} selected` : "Tick the coins to copy"}</strong>
            <button type="button" className="mw-pill" disabled={copying || !selectedAssets.length} onClick={() => copySelected(() => onCreateWatchlist(selectedAssets))}>Create list from selection</button>
            <select aria-label="Copy selected assets to watchlist" disabled={copying || !selectedAssets.length} value="" onChange={(event) => {
              const target = event.target.value;
              if (target) copySelected(async () => { for (const symbol of selectedAssets) await onAddItem(target, symbol); });
            }}><option value="">Copy to existing list…</option>{watchlists.filter((list) => list.id !== selectedWatchlist.id).map((list) => <option key={list.id} value={list.id}>{list.name}</option>)}</select>
          </div> : null}
            {!groups ? <div className={gridClass} data-picking={picking || undefined}>
              {view === "list" && visibleItems.length ? listHead() : null}
              {visibleItems.map(renderItem)}
            </div> : groups.map((group) => {
              const open = searching || (preferences.open?.[group.key] ?? group.open);
              const tinyOpen = searching || preferences.tiny?.[group.key] === true;
              return (
                <section className={`mw-heat mw-heat--${group.key}`} key={group.key} aria-label={group.name}>
                  <button type="button" className="mw-heat__head" aria-expanded={open}
                    onClick={() => updatePreferences({ open: { ...preferences.open, [group.key]: !open } })}>
                    <strong>{group.name}</strong>
                    <span className="mw-heat__count">{group.count}</span>
                    <small>{group.rule}</small>
                    {group.pnl === null ? null : <em className={signClass(group.pnl)}>{signedMoney(group.pnl)}</em>}
                  </button>
                  {open ? <div className={gridClass} data-picking={picking || undefined}>
                    {view === "list" && group.main.length ? listHead() : null}
                    {group.main.map((row) => renderItem(row.item))}
                    {tinyOpen ? group.tiny.map((row) => renderItem(row.item)) : null}
                  </div> : null}
                  {open && group.tiny.length && !searching ? <button type="button" className="mw-pill mw-heat__tiny" aria-expanded={tinyOpen}
                    onClick={() => updatePreferences({ tiny: { ...preferences.tiny, [group.key]: !tinyOpen } })}>
                    {tinyOpen ? "Hide" : "Show"} {group.tiny.length} worth under $1
                  </button> : null}
                </section>
              );
            })}
        </article>

        <article className="mw-panel">
          <div className="mw-panel__header">
            <div>
              <h3>Notes</h3>
              <span>Save context next to each list</span>
            </div>
            <span
              className={classNames(
                "mw-status-chip",
                !syncMessage && "mw-status-chip--accent"
              )}
            >
              {syncMessage ? "Sync issue" : "Backend synced"}
            </span>
          </div>
          {syncMessage ? <p className="mw-auth-feedback mw-auth-feedback--error">{syncMessage}</p> : null}
          <textarea
            className="mw-notes-area"
            key={`${selectedWatchlist.id}:${selectedWatchlist.notes}`}
            defaultValue={selectedWatchlist.notes}
            onBlur={(event) =>
              onUpdateWatchlistNotes(selectedWatchlist.id, event.target.value)
            }
          />
        </article>
      </div>
    </section>
  );
}

function SettingsPage({ session, settings, sessions, onUpdateSettings, onLogOutOtherSessions }) {
  return (
    <div className="mw-settings-grid">
      <article className="mw-panel">
        <div className="mw-panel__header">
          <div>
            <h3>Profile</h3>
            <span>Name, email, and account context.</span>
          </div>
        </div>
        <div className="mw-form-grid">
          <label className="mw-field">
            <span>Name</span>
            <input type="text" value={session.name} readOnly />
          </label>
          <label className="mw-field">
            <span>Email</span>
            <input type="email" value={session.email} readOnly />
          </label>
        </div>
      </article>

      <article className="mw-panel">
        <div className="mw-panel__header">
          <div>
            <h3>Security</h3>
            <span>Device visibility and session control.</span>
          </div>
          <button type="button" className="mw-button mw-button--ghost">
            Change Password
          </button>
        </div>
        <div className="mw-session-list">
          {sessions.map((device) => (
            <div key={device.id} className="mw-session-row">
              <div>
                <strong>{device.deviceName}</strong>
                <span>{device.location}</span>
              </div>
              <span>{formatDateTime(device.lastSeenAt)}</span>
            </div>
          ))}
        </div>
        <button type="button" className="mw-button mw-button--ghost mw-button--block" onClick={onLogOutOtherSessions}>
          Log Out All Devices
        </button>
      </article>

      <article className="mw-panel">
        <div className="mw-panel__header">
          <div>
            <h3>Preferences</h3>
            <span>Notifications and theme controls.</span>
          </div>
        </div>
        <div className="mw-settings-list">
          <label className="mw-switch-row">
            <div>
              <strong>Email updates</strong>
              <span>Get account activity and summary emails.</span>
            </div>
            <input
              type="checkbox"
              checked={settings.notifications}
              onChange={(event) => onUpdateSettings("notifications", event.target.checked)}
            />
          </label>
          <label className="mw-switch-row">
            <div>
              <strong>Watchlist alerts</strong>
              <span>Reserved for future notification rules.</span>
            </div>
            <input
              type="checkbox"
              checked={settings.marketAlerts}
              onChange={(event) => onUpdateSettings("marketAlerts", event.target.checked)}
            />
          </label>
          <label className="mw-switch-row">
            <div>
              <strong>Remember sessions</strong>
              <span>Keep returning devices signed in longer.</span>
            </div>
            <input
              type="checkbox"
              checked={settings.rememberSessions}
              onChange={(event) => onUpdateSettings("rememberSessions", event.target.checked)}
            />
          </label>
        </div>

        <div className="mw-toggle-group">
          {["midnight", "marine", "sand"].map((theme) => (
            <button
              key={theme}
              type="button"
              className={classNames("mw-toggle", settings.theme === theme && "is-active")}
              onClick={() => onUpdateSettings("theme", theme)}
            >
              {titleize(theme)}
            </button>
          ))}
        </div>
      </article>
    </div>
  );
}

function PublicProfilePage({ username, portfolio, watchlists }) {
  const publicProfile = {
    displayName:
      username === "janedoe" ? portfolio.displayName : titleize(username.replace(/-/g, " ")),
    bio:
      username === "janedoe"
        ? portfolio.bio
        : "Public-facing portfolio preview for a member tracking conviction watchlists.",
    website: portfolio.website,
    visibility: username === "janedoe" ? portfolio.visibility : "public",
  };

  const featuredLists =
    username === "janedoe"
      ? watchlists.filter((watchlist) => portfolio.featuredWatchlistIds.includes(watchlist.id))
      : watchlists.slice(0, 2);

  return (
    <section className="mw-public-profile">
      <article className="mw-profile-hero">
        <div className="mw-avatar mw-avatar--large">{initials(publicProfile.displayName)}</div>
        <div>
          <p className="mw-eyebrow">Public profile</p>
          <h1>{publicProfile.displayName}</h1>
          <p>{publicProfile.bio}</p>
          <a href={publicProfile.website} className="mw-inline-link">
            {publicProfile.website}
          </a>
        </div>
      </article>

      {publicProfile.visibility === "private" ? (
        <article className="mw-panel">
          <h2>This profile is private.</h2>
          <p>Switch visibility to public from the portfolio screen to share featured watchlists.</p>
        </article>
      ) : (
        <div className="mw-showcase-grid">
          {featuredLists.map((watchlist) => (
            <article key={watchlist.id} className="mw-showcase-card">
              <div className="mw-tag-row">
                <span className="mw-tag">Public</span>
                <span className="mw-tag">{watchlist.items.length} items</span>
              </div>
              <h3>{watchlist.name}</h3>
              <p>{watchlist.description}</p>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}

function NotFoundPage({ navigate }) {
  return (
    <section className="mw-panel mw-not-found">
      <p className="mw-eyebrow">Not found</p>
      <h1>The route does not exist in this MVP shell.</h1>
      <p>Use the homepage to move back into the public flow or sign in flow.</p>
      <AppLink to="/" navigate={navigate} className="mw-button mw-button--primary">
        Return Home
      </AppLink>
    </section>
  );
}

export default function MvpApp() {
  const { pathname, navigate } = useRouter();
  const route = matchRoute(pathname);

  const [session, setSession] = useState(defaultSession);
  const [watchlists, setWatchlists] = useState(initialWatchlists);
  const [selectedWatchlistId, setSelectedWatchlistId] = useState(initialWatchlists[0].id);
  const [portfolio, setPortfolio] = useState(initialPortfolio);
  const [settings, setSettings] = useState(initialSettings);
  const [sessions, setSessions] = useState(initialSessions);
  const [authBusy, setAuthBusy] = useState(false);
  const [authError, setAuthError] = useState("");
  const [watchlistSyncError, setWatchlistSyncError] = useState("");
  const [authHydrated, setAuthHydrated] = useState(false);

  const applyAuthPayload = (payload) => {
    const user = payload?.user || {};
    const nextWatchlists = Array.isArray(payload?.watchlists)
      ? payload.watchlists
      : [];

    setSession({
      isAuthenticated: true,
      id: user.id,
      name: user.name || defaultSession.name,
      email: user.email || defaultSession.email,
      username:
        user.username ||
        slugifyUsername(user.name || user.email?.split("@")[0] || defaultSession.username),
      plan: user.plan || defaultSession.plan,
    });
    setWatchlists(nextWatchlists);
    setSelectedWatchlistId(nextWatchlists[0]?.id || "");
    setPortfolio((current) => {
      const currentFeatured = current.featuredWatchlistIds.filter((id) =>
        nextWatchlists.some((watchlist) => watchlist.id === id)
      );
      const nextFeatured = currentFeatured.length
        ? currentFeatured
        : nextWatchlists.slice(0, 2).map((watchlist) => watchlist.id);
      return {
        ...current,
        displayName: user.name || current.displayName,
        featuredWatchlistIds: nextFeatured.slice(0, 3),
      };
    });
    setSessions([
      {
        id: `session-${Date.now()}`,
        deviceName: "Current Device",
        location: "Authenticated session",
        lastSeenAt: new Date().toISOString(),
      },
    ]);
  };

  useEffect(() => {
    let cancelled = false;
    const bootstrapSession = async () => {
      try {
        const payload = await apiRequest("/api/auth/session");
        if (cancelled) return;
        if (payload?.authenticated) {
          applyAuthPayload(payload);
        } else {
          setSession(defaultSession);
        }
      } catch (_error) {
        if (cancelled) return;
        setSession(defaultSession);
      } finally {
        if (!cancelled) setAuthHydrated(true);
      }
    };
    bootstrapSession();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    const nextPath = legacyMemberRouteMap[pathname];
    if (!nextPath) return;
    navigate(nextPath, { replace: true });
  }, [navigate, pathname]);

  useEffect(() => {
    if (!authHydrated) return;
    if (protectedPaths.has(route.name) && !session.isAuthenticated) {
      navigate("/login", { replace: true });
      return;
    }
    if (
      session.isAuthenticated &&
      (route.name === "/login" || route.name === "/signup")
    ) {
      navigate(APP_WATCHLISTS_PATH, { replace: true });
    }
  }, [authHydrated, navigate, route.name, session.isAuthenticated]);

  useEffect(() => {
    if (!watchlists.some((watchlist) => watchlist.id === selectedWatchlistId)) {
      setSelectedWatchlistId(watchlists[0]?.id || "");
    }
  }, [selectedWatchlistId, watchlists]);

  useEffect(() => {
    setPortfolio((current) => ({
      ...current,
      featuredWatchlistIds: current.featuredWatchlistIds
        .filter((id) => watchlists.some((watchlist) => watchlist.id === id))
        .slice(0, 3),
    }));
  }, [watchlists]);

  const replaceWatchlistInState = (nextWatchlist) => {
    if (!nextWatchlist?.id) return;
    setWatchlists((current) =>
      current.map((watchlist) =>
        watchlist.id === nextWatchlist.id ? nextWatchlist : watchlist
      )
    );
  };

  const updateWatchlist = (watchlistId, updater) => {
    setWatchlists((current) =>
      current.map((watchlist) =>
        watchlist.id === watchlistId
          ? {
              ...watchlist,
              ...updater(watchlist),
              updatedAt: new Date().toISOString(),
            }
          : watchlist
      )
    );
  };

  const handleAuth = async (formState, mode) => {
    const isSignup = mode === "signup";
    if (isSignup && !formState.acceptTerms) {
      setAuthError("Please accept the terms to create an account.");
      return;
    }
    if (isSignup && formState.password !== formState.confirmPassword) {
      setAuthError("Passwords do not match.");
      return;
    }

    setAuthBusy(true);
    setAuthError("");
    try {
      const payload = await apiRequest(
        isSignup ? "/api/auth/signup" : "/api/auth/login",
        {
          method: "POST",
          body: {
            name: formState.name?.trim(),
            email: formState.email?.trim(),
            password: formState.password,
            remember: formState.remember,
          },
        }
      );
      applyAuthPayload(payload);
      setWatchlistSyncError("");
      navigate(APP_WATCHLISTS_PATH);
    } catch (error) {
      setAuthError(error.message || "Authentication failed.");
    } finally {
      setAuthBusy(false);
    }
  };

  const handleLogout = async () => {
    try {
      await apiRequest("/api/auth/logout", { method: "POST" });
    } catch (_error) {
      // Keep local logout behavior even if network request fails.
    }
    clearRiskBoardSnapshots();
    setSession(defaultSession);
    setWatchlists(initialWatchlists);
    setSelectedWatchlistId(initialWatchlists[0]?.id || "");
    setPortfolio(initialPortfolio);
    setSettings(initialSettings);
    setSessions(initialSessions);
    setAuthError("");
    setWatchlistSyncError("");
    navigate("/");
  };

  const handleCreateWatchlist = async (initialSelection) => {
    const symbols = Array.isArray(initialSelection) ? initialSelection : [];
    if (session.isAuthenticated) {
      try {
        const payload = await apiRequest("/api/watchlists", {
          method: "POST",
          body: {
            name: `Watchlist ${watchlists.length + 1}`,
            description: "New list ready for custom symbols and notes.",
            notes: "Use this space for catalysts, theses, and risk notes.",
          },
        });
        if (payload?.watchlist) {
          setWatchlists((current) => [...current, payload.watchlist]);
          for (const symbol of symbols) await handleAddItem(payload.watchlist.id, symbol);
          setSelectedWatchlistId(payload.watchlist.id);
          setWatchlistSyncError("");
        }
      } catch (error) {
        setWatchlistSyncError(error.message || "Could not create watchlist.");
      }
      return;
    }

    const nextId = createId("watchlist");
    const nextWatchlist = {
      id: nextId,
      name: `Watchlist ${watchlists.length + 1}`,
      description: "New list ready for custom symbols and notes.",
      notes: "Use this space for catalysts, theses, and risk notes.",
      updatedAt: new Date().toISOString(),
      items: [],
    };
    setWatchlists((current) => [nextWatchlist, ...current]);
    for (const symbol of symbols) await handleAddItem(nextId, symbol);
    setSelectedWatchlistId(nextId);
  };

  const handleRenameWatchlist = async (watchlistId, nextName) => {
    const trimmed = nextName.trim();
    if (!trimmed) return;
    if (session.isAuthenticated) {
      try {
        const payload = await apiRequest(`/api/watchlists/${encodeURIComponent(watchlistId)}`, {
          method: "PATCH",
          body: { name: trimmed },
        });
        replaceWatchlistInState(payload.watchlist);
        setWatchlistSyncError("");
      } catch (error) {
        setWatchlistSyncError(error.message || "Could not rename watchlist.");
      }
      return;
    }
    updateWatchlist(watchlistId, () => ({ name: trimmed }));
  };

  const handleDeleteWatchlist = async (watchlistId) => {
    if (session.isAuthenticated) {
      try {
        const payload = await apiRequest(`/api/watchlists/${encodeURIComponent(watchlistId)}`, {
          method: "DELETE",
        });
        if (Array.isArray(payload.watchlists)) {
          setWatchlists(payload.watchlists);
          setSelectedWatchlistId(payload.watchlists[0]?.id || "");
        } else {
          setWatchlists((current) =>
            current.filter((watchlist) => watchlist.id !== watchlistId)
          );
        }
        setWatchlistSyncError("");
      } catch (error) {
        setWatchlistSyncError(error.message || "Could not delete watchlist.");
      }
      return;
    }

    setWatchlists((current) => {
      if (current.length === 1) {
        return [
          {
            ...current[0],
            id: createId("watchlist"),
            name: "Fresh Watchlist",
            notes: "Start with the symbols or assets you want everywhere.",
            items: [],
            updatedAt: new Date().toISOString(),
          },
        ];
      }
      return current.filter((watchlist) => watchlist.id !== watchlistId);
    });
  };

  const handleAddItem = async (watchlistId, rawValue) => {
    const symbol = normalizeSymbol(rawValue);
    if (!symbol) return;
    if (session.isAuthenticated) {
      try {
        const payload = await apiRequest(
          `/api/watchlists/${encodeURIComponent(watchlistId)}/items`,
          {
            method: "POST",
            body: {
              itemKey: symbol,
              itemType: guessItemType(symbol),
              title: formatItemTitle(symbol),
              notes: "",
            },
          }
        );
        replaceWatchlistInState(payload.watchlist);
        setWatchlistSyncError("");
      } catch (error) {
        setWatchlistSyncError(error.message || "Could not add item.");
      }
      return;
    }

    updateWatchlist(watchlistId, (watchlist) => {
      if (watchlist.items.some((item) => item.itemKey === symbol)) {
        return {};
      }
      return {
        items: [
          ...watchlist.items,
          {
            id: createId("item"),
            itemKey: symbol,
            itemType: guessItemType(symbol),
            title: formatItemTitle(symbol),
            notes: "",
            position: watchlist.items.length + 1,
          },
        ],
      };
    });
  };

  const handleRemoveItem = async (watchlistId, itemId) => {
    if (session.isAuthenticated) {
      try {
        const payload = await apiRequest(
          `/api/watchlists/${encodeURIComponent(watchlistId)}/items/${encodeURIComponent(itemId)}`,
          { method: "DELETE" }
        );
        replaceWatchlistInState(payload.watchlist);
        setWatchlistSyncError("");
      } catch (error) {
        setWatchlistSyncError(error.message || "Could not remove item.");
      }
      return;
    }

    updateWatchlist(watchlistId, (watchlist) => ({
      items: watchlist.items
        .filter((item) => item.id !== itemId)
        .map((item, index) => ({ ...item, position: index + 1 })),
    }));
  };

  const handleUpdateItemNotes = async (watchlistId, itemId, nextNotes) => {
    if (session.isAuthenticated) {
      try {
        const payload = await apiRequest(
          `/api/watchlists/${encodeURIComponent(watchlistId)}/items/${encodeURIComponent(itemId)}`,
          { method: "PATCH", body: { notes: nextNotes } }
        );
        replaceWatchlistInState(payload.watchlist);
        setWatchlistSyncError("");
      } catch (error) {
        setWatchlistSyncError(error.message || "Could not save item notes.");
      }
      return;
    }

    updateWatchlist(watchlistId, (watchlist) => ({
      items: watchlist.items.map((item) =>
        item.id === itemId ? { ...item, notes: nextNotes } : item
      ),
    }));
  };

  const handleUpdateWatchlistNotes = async (watchlistId, nextNotes) => {
    if (session.isAuthenticated) {
      try {
        const payload = await apiRequest(`/api/watchlists/${encodeURIComponent(watchlistId)}`, {
          method: "PATCH",
          body: { notes: nextNotes },
        });
        replaceWatchlistInState(payload.watchlist);
        setWatchlistSyncError("");
      } catch (error) {
        setWatchlistSyncError(error.message || "Could not save watchlist notes.");
      }
      return;
    }

    updateWatchlist(watchlistId, () => ({ notes: nextNotes }));
  };

  const handleUpdateSettings = (key, value) => {
    setSettings((current) => ({ ...current, [key]: value }));
  };

  const handleLogOutOtherSessions = () => {
    setSessions((current) => current.slice(0, 1));
  };

  const isPublicRoute =
    route.name === "/" ||
    publicScorecardPaths.has(route.name) ||
    route.name === PUBLIC_RISK_PATH ||
    route.name === "/login" ||
    route.name === "/signup" ||
    route.name === "/forgot-password" ||
    route.name === "/reset-password" ||
    route.name === "/u/:username" ||
    route.name === "404";

  const watchlistOwner = session?.isAuthenticated
    ? session.id || session.email || session.username || "member"
    : "guest";
  const content = useMemo(() => {
    switch (route.name) {
      case "/":
        return <HomePage navigate={navigate} />;
      case "/login":
        return (
          <AuthPage
            mode="login"
            navigate={navigate}
            onSubmit={handleAuth}
            isSubmitting={authBusy}
            errorMessage={authError}
          />
        );
      case "/signup":
        return (
          <AuthPage
            mode="signup"
            navigate={navigate}
            onSubmit={handleAuth}
            isSubmitting={authBusy}
            errorMessage={authError}
          />
        );
      case "/forgot-password":
        return <ForgotPasswordPage navigate={navigate} />;
      case "/reset-password":
        return <ResetPasswordPage navigate={navigate} />;
      case APP_AGENTS_PATH:
      case APP_DASHBOARD_PATH:
        return (
          <DashboardPage
            session={session}
            watchlists={watchlists}
            portfolio={portfolio}
            navigate={navigate}
          />
        );
      case APP_WATCHLISTS_PATH:
        return (
          <DataProvider><WatchlistsPage
            key={watchlistOwner}
            owner={watchlistOwner}
            watchlists={watchlists}
            selectedWatchlistId={selectedWatchlistId}
            setSelectedWatchlistId={setSelectedWatchlistId}
            onCreateWatchlist={handleCreateWatchlist}
            onRenameWatchlist={handleRenameWatchlist}
            onDeleteWatchlist={handleDeleteWatchlist}
            onAddItem={handleAddItem}
            onRemoveItem={handleRemoveItem}
            onUpdateWatchlistNotes={handleUpdateWatchlistNotes}
            onUpdateItemNotes={handleUpdateItemNotes}
            syncMessage={watchlistSyncError}
          /></DataProvider>
        );
      case APP_PORTFOLIO_PATH:
        return <PortfolioModePage owner={session.id || session.email || session.username} />;
      case APP_ALERTS_PATH:
        return <AlertsPage />;
      case APP_RISK_PATH:
      case PUBLIC_RISK_PATH:
        return <PortfolioRiskBoard key={session?.email || session?.id || "guest"} owner={session?.isAuthenticated ? session.email || session.username : "guest"} />;
      // Old variant paths render the same page for the instant before the
      // legacy redirect replaces the URL, so there's no not-found flash.
      case PUBLIC_SCORECARD_PATH:
      case PUBLIC_SCORECARD_REDESIGN_PATH:
      case PUBLIC_SCORECARD_COMPARE_PATH:
        return <ScorecardRedesignPage previewMode />;
      case APP_SCORECARD_PATH:
      case APP_SCORECARD_REDESIGN_PATH:
      case APP_SCORECARD_COMPARE_PATH:
        return <ScorecardPage />;
      case APP_SETTINGS_PATH:
        return (
          <SettingsPage
            session={session}
            settings={settings}
            sessions={sessions}
            onUpdateSettings={handleUpdateSettings}
            onLogOutOtherSessions={handleLogOutOtherSessions}
          />
        );
      case "/u/:username":
        return (
          <PublicProfilePage
            username={route.params.username}
            portfolio={portfolio}
            watchlists={watchlists}
          />
        );
      default:
        return <NotFoundPage navigate={navigate} />;
    }
  }, [
    authBusy,
    authError,
    handleAuth,
    navigate,
    portfolio,
    route.name,
    route.params.username,
    selectedWatchlistId,
    session,
    sessions,
    settings,
    watchlistOwner,
    watchlistSyncError,
    watchlists,
  ]);

  // Do not mount private polling surfaces while the cookie check or redirect is pending.
  if (protectedPaths.has(route.name) && (!authHydrated || !session.isAuthenticated)) {
    return <div className="mw-app" role="status">Checking session…</div>;
  }

  return (
    <CoinDetailProvider owner={session.isAuthenticated ? session.id || session.email || session.username : null}>
    <div className="mw-app">
      {isPublicRoute ? (
        <>
          <div className="bh-page-backdrop" aria-hidden="true" />
          <div
            className="bh-rabbit-stencil"
            style={{ "--bh-rabbit-stencil": `url(${bhabitRabbitStencil})` }}
            aria-hidden="true"
          />
        </>
      ) : (
        <div className="mw-background-layer" aria-hidden="true" />
      )}
      {isPublicRoute ? (
        <div className="mw-public-shell">
          <PublicHeader navigate={navigate} session={session} currentPath={pathname} />
          <main className="mw-public-main">{content}</main>
          <PublicFooter />
        </div>
      ) : (
        <MemberShell
          session={session}
          navigate={navigate}
          currentPath={pathname}
          watchlists={watchlists}
          onLogout={handleLogout}
        >
          {content}
        </MemberShell>
      )}
    </div>
    </CoinDetailProvider>
  );
}
