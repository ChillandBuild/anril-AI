"use client";
import { Component, type RefObject } from "react";
import { planSteady, scrollFor, type SteadyPlan } from "@/components/nav/steadyPlan";

// Longer than .nav-expander's 0.26s transition (globals.css); the hold normally ends with it.
const HOLD_MAX_MS = 600;

const boxIsOpen = (box: HTMLElement) => box.classList.contains("open");
const heightOf = (el: Element) => el.getBoundingClientRect().height;
/** The menu's own rows: plain links and section headings, not the items inside a section. */
const rowsOf = (list: HTMLElement) => Array.from(list.querySelectorAll<HTMLElement>(":scope > a, :scope > section > button"));
const boxesOf = (list: HTMLElement) => Array.from(list.querySelectorAll<HTMLElement>(":scope > section > .nav-expander"));
/** How tall the rows are, without the room the hold may have added under them. */
function contentOf(list: HTMLElement) {
  const last = Array.from(list.querySelectorAll(":scope > a, :scope > section")).at(-1);
  return last ? topIn(list, last) + heightOf(last) : 0;
}

/** An element's place in the scrolled list, whatever the scroll position. */
function topIn(list: HTMLElement, el: Element) {
  return el.getBoundingClientRect().top - list.getBoundingClientRect().top + list.scrollTop;
}

interface Before {
  /** Carried along because React clears and re-sets the list's ref in between. */
  list: HTMLElement;
  /** Where the list itself starts on screen. */
  listTop: number;
  scroll: number;
  view: number;
  content: number;
  rows: Map<HTMLElement, { top: number; height: number }>;
  boxes: Map<HTMLElement, { height: number; open: boolean }>;
}

interface Props {
  /** The scrolling menu list. */
  list: RefObject<HTMLElement | null>;
  /** The page shown, with its tab. */
  page: string;
  /** The open section's key. */
  open: string | null;
  /** The sidebar is an icon strip: every section is shut whatever `open` says. */
  folded: boolean;
}

/**
 * Keeps the menu steady while a section opens or closes: the row that was
 * clicked stays where it is on screen, and the list never scrolls past its
 * end. It scrolls the list in step with the section's own animation; the
 * browser's scroll anchoring does not know which row was clicked (and Safari
 * has none), so it is turned off on the list.
 *
 * A class, because only getSnapshotBeforeUpdate can measure the menu before
 * React changes it. Renders nothing.
 */
export class SteadyScroll extends Component<Props> {
  private stop: (() => void) | null = null;

  getSnapshotBeforeUpdate(prev: Props): Before | null {
    const list = this.props.list.current;
    const { page, open, folded } = this.props;
    if (!list || (prev.page === page && prev.open === open && prev.folded === folded)) return null;
    const rows = rowsOf(list);
    return {
      list,
      listTop: list.getBoundingClientRect().top,
      scroll: list.scrollTop,
      view: list.clientHeight,
      content: contentOf(list),
      rows: new Map(rows.map((row) => [row, { top: topIn(list, row), height: heightOf(row) }])),
      boxes: new Map(boxesOf(list).map((box) => [box, { height: heightOf(box), open: boxIsOpen(box) }])),
    };
  }

  componentDidUpdate(prev: Props, _state: unknown, before: Before | null) {
    if (!before) return;
    const { list } = before;
    const { page, folded } = this.props;

    const moving = boxesOf(list)
      .map((box) => {
        const was = before.boxes.get(box) ?? { height: 0, open: false };
        const open = boxIsOpen(box);
        const target = open && !folded ? box.firstElementChild!.scrollHeight : 0;
        return { box, heading: box.previousElementSibling as HTMLElement, from: was.height, target, opened: open && !was.open, closed: !open && was.open };
      })
      .filter((m) => Math.abs(m.target - m.from) >= 1);
    if (moving.length === 0) return;
    this.stop?.();

    // The row to keep still: the new page's row or the heading that was clicked.
    // If that one is out of view (a link on the page itself was clicked), the first row in view.
    const opened = moving.find((m) => m.opened);
    const closed = moving.find((m) => m.closed);
    const current = list.querySelector<HTMLElement>('[aria-current="page"]');
    const clicked = prev.page !== page
      ? (current?.closest("section")?.querySelector<HTMLElement>(":scope > button") ?? current)
      : (opened ?? closed)?.heading;
    const inView = (row: HTMLElement) => {
      const at = before.rows.get(row);
      if (!at) return false;
      const middle = at.top + at.height / 2 - before.scroll;
      return middle > 0 && middle < before.view;
    };
    const row = clicked && inView(clicked) ? clicked : rowsOf(list).find(inView);
    if (!row) return;

    const at = before.rows.get(row)!;
    // Folding changes the height of the Sales | Agents switch above, which moves the list itself.
    const listMoved = list.getBoundingClientRect().top - before.listTop;
    const plan = planSteady({
      rowTop: at.top,
      rowHeight: at.height,
      scroll: Math.max(0, before.scroll + listMoved),
      view: list.clientHeight,
      content: before.content,
      grows: moving.map((m) => ({ above: topIn(list, m.box) < topIn(list, row), by: m.target - m.from })),
      // A menu opened in place of another comes into view, as it did before. Opening one alone never scrolls.
      reveal: closed && opened && opened.heading === row ? opened.target : undefined,
    });
    this.hold(list, row, plan, moving);
  }

  componentWillUnmount() {
    this.stop?.();
  }

  private hold(list: HTMLElement, row: HTMLElement, plan: SteadyPlan, moving: { box: HTMLElement; from: number; target: number }[]) {
    let frame = 0;
    const way = moving.reduce((sum, m) => sum + Math.abs(m.target - m.from), 0);
    const started = performance.now();
    const end = () => {
      cancelAnimationFrame(frame);
      list.style.paddingTop = "";
      list.style.paddingBottom = "";
      list.removeEventListener("wheel", end);
      list.removeEventListener("touchmove", end);
      this.stop = null;
    };
    const step = () => {
      const left = moving.reduce((sum, m) => sum + Math.abs(m.target - heightOf(m.box)), 0);
      const done = left < 0.5 || performance.now() - started > HOLD_MAX_MS;
      const nudged = parseFloat(list.style.paddingTop) || 0;
      const scroll = scrollFor(plan, done ? 1 : 1 - left / way, topIn(list, row) - nudged);
      // Browsers scroll by whole pixels; the fraction left over would make the row shimmer.
      const whole = Math.ceil(scroll);
      list.style.paddingTop = done ? "" : `${whole - scroll}px`;
      // When the closed list is shorter than the window its rows glide up to
      // their new place. Until they arrive, the list needs room to scroll.
      list.style.paddingBottom = done ? "" : `${Math.max(0, whole + list.clientHeight - contentOf(list))}px`;
      list.scrollTop = done ? scroll : whole;
      if (done) end();
      else frame = requestAnimationFrame(step);
    };
    // Scrolling by hand takes over at once.
    list.addEventListener("wheel", end, { passive: true });
    list.addEventListener("touchmove", end, { passive: true });
    this.stop = end;
    step();
  }

  render() {
    return null;
  }
}
