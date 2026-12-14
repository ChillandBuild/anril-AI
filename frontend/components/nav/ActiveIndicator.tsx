"use client";
import { useLayoutEffect, useRef } from "react";

const SIZE = 8;
// How long to keep re-placing the square while a menu animates open or shut.
const FOLLOW_MS = 520;

// Position of `el` inside `box`, from offsetLeft/offsetTop so CSS transforms
// (the slide-in on freshly opened sections) don't skew the measurement.
function offsetWithin(el: HTMLElement, box: HTMLElement) {
  let x = 0;
  let y = 0;
  let node: HTMLElement | null = el;
  while (node && node !== box) {
    x += node.offsetLeft;
    y += node.offsetTop;
    node = node.offsetParent as HTMLElement | null;
  }
  return { x, y };
}

/** Where on screen the hop starts (px from the list's top edge): the old row, or the nearest edge when it is scrolled out of view. */
export function hopStart(y: number, view: number) {
  return Math.min(Math.max(y, -SIZE), view - SIZE);
}

/**
 * The hop, as distances from the row it lands on: squash, arc out over the
 * rows while spinning, land with a squash. It ends at zero, so it lands on the
 * row even when a closing menu moved that row while the square was in the air.
 */
export function hopFrames(dx: number, dy: number) {
  const t = (px: number, py: number, rest = "") => ({ transform: `translate(${px}px, ${py}px) ${rest}`.trim() });
  return [
    t(dx, dy),
    { ...t(dx, dy, "scale(1.3, 0.7)"), offset: 0.12 },
    { ...t(dx / 2 + 18, dy / 2, "rotate(135deg) scale(0.85, 1.5)"), offset: 0.5 },
    { ...t(0, 0, "rotate(180deg) scale(1.5, 0.6)"), offset: 0.82 },
    t(0, 0, "rotate(180deg)"),
  ];
}

/** How much of the way the square has covered at `progress` of hopFrames. */
export function hopTravel(progress: number) {
  if (progress <= 0.12) return 0;
  if (progress <= 0.5) return (0.5 * (progress - 0.12)) / 0.38;
  return Math.min(1, 0.5 + (0.5 * (progress - 0.5)) / 0.32);
}

/**
 * The teal square that marks the current page and hops from the old row to the
 * new one on navigation. Render it as the LAST child of a `relative` scroll
 * container; it finds the row with aria-current="page" inside that container.
 */
export function ActiveIndicator({ pathname }: { pathname: string }) {
  const ref = useRef<HTMLSpanElement>(null);
  const last = useRef<{ x: number; y: number } | null>(null);
  const lastPath = useRef<string | null>(null);
  // The hop in the air, and where its row showed on screen when it took off.
  const hop = useRef<{ anim: Animation; rowAt: number } | null>(null);

  // Layout effect: it must disconnect the old observers before their queued
  // records fire, or a silent re-place would eat the hop.
  useLayoutEffect(() => {
    const square = ref.current;
    const box = square?.parentElement;
    if (!square || !box) return;
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const aside = box.closest("aside");

    const place = (navigated: boolean) => {
      const current = box.querySelector<HTMLElement>('[aria-current="page"]');
      const folded = aside?.matches("[data-rail]:not([data-peek])") ?? false;
      // On the folded strip only the group icons show: mark the group holding the page.
      const row = folded
        ? (current?.closest("section")?.querySelector<HTMLElement>(":scope > button") ?? current)
        : current;
      if (!row) {
        square.style.opacity = "0";
        last.current = null;
        return;
      }
      const at = offsetWithin(row, box);
      // Just inside the row's right edge, in space the row keeps free, so
      // nothing in the row moves. The folded strip's rows are only as wide as
      // their icon, so there it sits just left of the row.
      const x = folded ? at.x - 11 : at.x + row.offsetWidth - 12 - SIZE;
      let y = at.y + row.offsetHeight / 2 - SIZE / 2;
      // Inside a menu that is opening or shut, stay within its edge: past the
      // last row the square would stretch the list into empty scroll space.
      const menu = row.closest<HTMLElement>(".nav-expander");
      if (menu) y = Math.min(y, offsetWithin(menu, box).y + menu.offsetHeight - SIZE);
      // A closed menu still holds its rows; hide the square there.
      square.style.opacity = row.closest(".nav-expander:not(.open)") ? "0" : "1";
      const from = last.current;
      const rowAt = y - box.scrollTop;
      const hopping = navigated && from && !still && (from.x !== x || from.y !== y);
      if (hopping) {
        const list = box.getBoundingClientRect();
        const now = square.getBoundingClientRect();
        const startX = now.left + now.width / 2 - SIZE / 2 - list.left;
        const startY = hopStart(now.top + now.height / 2 - SIZE / 2 - list.top, box.clientHeight);
        hop.current?.anim.cancel();
        hop.current = { anim: square.animate(hopFrames(startX - x, startY - rowAt), { duration: 460, easing: "ease-in-out" }), rowAt };
      }
      // A row gliding to a new place must not drag the square along before it
      // has crossed over, so take back the part of the glide it has not covered.
      const progress = hop.current?.anim.effect?.getComputedTiming().progress;
      if (hop.current && typeof progress === "number") y += (hop.current.rowAt - rowAt) * (1 - hopTravel(progress));
      if (from && from.x === x && from.y === y) return;
      // `translate` holds its place on the row; the hop animates `transform` on top of it.
      square.style.translate = `${x}px ${y}px`;
      last.current = { x, y };
      if (hopping) {
        // The row gives a small nudge as the square lands.
        row.animate(
          [{ transform: "none" }, { transform: "none", offset: 0.75 }, { transform: "translateX(3px)", offset: 0.88 }, { transform: "none" }],
          { duration: 560 },
        );
      }
    };

    // Menus opening/closing and badges arriving move rows without a navigation.
    // A menu animates its height, so follow the row frame by frame for a moment.
    let frame = 0;
    const follow = () => {
      cancelAnimationFrame(frame);
      const t0 = performance.now();
      const step = (t: number) => {
        place(false);
        if (t - t0 < FOLLOW_MS) frame = requestAnimationFrame(step);
      };
      frame = requestAnimationFrame(step);
    };
    const navigated = lastPath.current !== null && lastPath.current !== pathname;
    lastPath.current = pathname;
    place(navigated);
    if (navigated) follow();
    const mutations = new MutationObserver(follow);
    mutations.observe(box, { childList: true, subtree: true, attributes: true, attributeFilter: ["class", "aria-expanded"] });
    // Folding or peeking the sidebar moves the square between a group and its row.
    if (aside) mutations.observe(aside, { attributes: true, attributeFilter: ["data-rail", "data-peek"] });
    // The scroll box keeps its own size while the menu inside it grows or
    // shrinks (a section's rows arriving late, a section closing), so watch
    // every row too. Otherwise the square stays where the row used to be, and
    // left below the last row it stretches the menu into empty scroll space.
    const resize = new ResizeObserver(() => place(false));
    const watchRows = () => {
      resize.disconnect();
      resize.observe(box);
      Array.from(box.children).forEach((c) => { if (c !== square) resize.observe(c); });
    };
    watchRows();
    const rows = new MutationObserver(watchRows);
    rows.observe(box, { childList: true });
    return () => {
      rows.disconnect();
      cancelAnimationFrame(frame);
      mutations.disconnect();
      resize.disconnect();
    };
  }, [pathname]);

  return <span ref={ref} aria-hidden="true" className="nav-hop-square" />;
}
