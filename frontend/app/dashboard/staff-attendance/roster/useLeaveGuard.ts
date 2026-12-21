"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

/** While there are unsaved changes: closing or reloading the tab warns, and a link to another page asks first (ask(go)).
 * The browser's own Back button can't be stopped in the app router. */
export function useLeaveGuard(dirty: boolean, ask: (go: () => void) => void) {
  const router = useRouter();
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    const click = (e: MouseEvent) => {
      const link = e.target instanceof Element ? e.target.closest("a[href]") : null;
      if (!(link instanceof HTMLAnchorElement) || link.target || link.download || e.button !== 0) return;
      if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return; // a new tab keeps this one
      if (link.origin !== window.location.origin || link.pathname === window.location.pathname) return;
      e.preventDefault(); // next/link skips a click that is already handled
      ask(() => router.push(link.pathname + link.search + link.hash));
    };
    window.addEventListener("beforeunload", warn);
    document.addEventListener("click", click, true);
    return () => {
      window.removeEventListener("beforeunload", warn);
      document.removeEventListener("click", click, true);
    };
  }, [dirty, ask, router]);
}
