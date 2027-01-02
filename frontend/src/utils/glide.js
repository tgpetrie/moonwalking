import { flushSync } from "react-dom";

// Someone who asked their system for less motion.
export const wantsLessMotion = () => Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);

/**
 * Make a change to the page so that what it moves glides to its new place
 * instead of jumping. Elements take part by having a `view-transition-name`.
 *
 * Where the browser has no view transitions, or the person asked for less
 * motion, the change simply happens at once. `settle` runs when the change is
 * on the page and before the new places are measured. The promise resolves when
 * everything has arrived.
 */
export function glide(change, settle) {
  const apply = () => { flushSync(change); settle?.(); };
  if (typeof document.startViewTransition !== "function" || wantsLessMotion()) {
    apply();
    return Promise.resolve();
  }
  const transition = document.startViewTransition(apply);
  // Rejects when the glide is skipped, by a second click for example. The change itself still happened.
  transition.ready.catch(() => {});
  return transition.finished;
}
