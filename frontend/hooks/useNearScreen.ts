"use client";
import { useEffect, useRef, useState, type RefObject } from "react";

/** True once the element comes within `margin` of the screen, so a long list doesn't load everything at once. */
export function useNearScreen<T extends Element>(margin = "200px"): [RefObject<T>, boolean] {
  const ref = useRef<T>(null);
  const [near, setNear] = useState(false);
  useEffect(() => {
    if (near || !ref.current) return;
    if (typeof IntersectionObserver === "undefined") { setNear(true); return; }
    const io = new IntersectionObserver(([e]) => { if (e.isIntersecting) setNear(true); }, { rootMargin: margin });
    io.observe(ref.current);
    return () => io.disconnect();
  }, [near, margin]);
  return [ref, near];
}
