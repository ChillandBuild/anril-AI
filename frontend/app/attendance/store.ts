"use client";

import { useEffect, useState, useSyncExternalStore } from "react";

/** What a page knows and can do, apart from how it looks (so it is tested without a browser). */
export abstract class Store<S extends object> {
  private readonly listeners = new Set<() => void>();
  private visit = 0;

  constructor(protected state: S) {}

  readonly get = () => this.state;
  readonly subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };

  /** The page is on screen. */
  start(): void {
    this.visit++;
    this.begin();
  }

  /** The page is gone: answers still on their way must change nothing. */
  stop(): void {
    this.visit++;
    this.end();
  }

  protected abstract begin(): void;
  protected end(): void {}

  protected set(change: Partial<S>): void {
    this.state = { ...this.state, ...change };
    this.listeners.forEach((listener) => listener());
  }

  /** Ask before waiting for something, call after: is the same page still open? */
  protected stillHere(): () => boolean {
    const visit = this.visit;
    return () => visit === this.visit;
  }
}

export function useStore<S extends object, T extends Store<S>>(make: () => T): [S, T] {
  const [store] = useState(make);
  useEffect(() => {
    store.start();
    return () => store.stop();
  }, [store]);
  return [useSyncExternalStore(store.subscribe, store.get, store.get), store];
}
