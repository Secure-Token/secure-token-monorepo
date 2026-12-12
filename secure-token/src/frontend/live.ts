import { useEffect, useState } from "react";

/** Fired after every successful write (see api.ts), so open pages refresh at once instead of on the next tick. */
export const DATA_CHANGED = "st:data-changed";

/** A counter that goes up every `ms` while the page is visible, on window focus, and after any write. Put it in a
 *  data-loading effect's dependencies to keep token usage, claims and other KPIs current without a reload. */
export function useLiveTick(ms = 10000): number {
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const bump = () => { if (document.visibilityState === "visible") setTick((n) => n + 1); };
    const timer = window.setInterval(bump, ms);
    window.addEventListener("focus", bump);
    window.addEventListener(DATA_CHANGED, bump);
    document.addEventListener("visibilitychange", bump);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", bump);
      window.removeEventListener(DATA_CHANGED, bump);
      document.removeEventListener("visibilitychange", bump);
    };
  }, [ms]);
  return tick;
}
