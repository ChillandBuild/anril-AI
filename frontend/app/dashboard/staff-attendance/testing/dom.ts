/* A small DOM for the Staff Attendance screen tests: this project has no jsdom, and a test must not install one. React draws
 * into it as into a browser; a test finds things by what a person reads (a label, a button's name) and calls the handler React
 * gave that element. Import it before anything loads React DOM (testing/kit does). */
import type { ReactNode } from "react";

type Handler = (event: unknown) => unknown;

class FakeNode {
  childNodes: FakeNode[] = [];
  parentNode: FakeNode | null = null;
  constructor(readonly nodeType: number, readonly nodeName: string, readonly ownerDocument: FakeDocument | null) {}
  get firstChild(): FakeNode | null { return this.childNodes[0] ?? null; }
  get lastChild(): FakeNode | null { return this.childNodes.at(-1) ?? null; }
  get nextSibling(): FakeNode | null {
    const around = this.parentNode?.childNodes ?? [];
    return around[around.indexOf(this) + 1] ?? null;
  }
  appendChild(child: FakeNode) { return this.insertBefore(child, null); }
  insertBefore(child: FakeNode, before: FakeNode | null) {
    child.parentNode?.removeChild(child);
    const at = before ? this.childNodes.indexOf(before) : -1;
    this.childNodes.splice(at < 0 ? this.childNodes.length : at, 0, child);
    child.parentNode = this;
    return child;
  }
  removeChild(child: FakeNode) {
    this.childNodes = this.childNodes.filter((c) => c !== child);
    child.parentNode = null;
    return child;
  }
  contains(other: FakeNode | null): boolean {
    for (let at = other; at; at = at.parentNode) if (at === this) return true;
    return false;
  }
  get textContent(): string { return this.childNodes.map((c) => c.textContent).join(""); }
  set textContent(text: string) {
    this.childNodes.forEach((c) => (c.parentNode = null));
    this.childNodes = [];
    if (text) this.appendChild(new FakeText(text, this.ownerDocument));
  }
  addEventListener() {}
  removeEventListener() {}
}

class FakeText extends FakeNode {
  constructor(public nodeValue: string, doc: FakeDocument | null) { super(3, "#text", doc); }
  override get textContent() { return this.nodeValue; }
  override set textContent(text: string) { this.nodeValue = text; }
}

class FakeElement extends FakeNode {
  attributes: Record<string, string> = {};
  style: Record<string, unknown> = { setProperty() {}, removeProperty() {} };
  /** For a file input: what `type(el, "", files)` chose. */
  files?: File[];
  private typed: string | undefined;
  constructor(tag: string, doc: FakeDocument | null, readonly namespaceURI = "http://www.w3.org/1999/xhtml") {
    super(1, tag.toUpperCase(), doc);
  }
  get tagName() { return this.nodeName; }
  get value(): string { return this.typed ?? this.attributes.value ?? (this.nodeName === "OPTION" ? this.textContent : ""); }
  set value(text: string) { this.typed = String(text); }
  /** For a <select>: React picks the option to show through these. */
  get options(): FakeElement[] { return below(this).filter((e) => e.nodeName === "OPTION"); }
  /** What React gave this element: its handlers, value, disabled ... */
  get props(): Record<string, unknown> {
    const key = Object.keys(this).find((k) => k.startsWith("__reactProps$"));
    return key ? (this as unknown as Record<string, Record<string, unknown>>)[key] : {};
  }
  setAttribute(name: string, value: unknown) { this.attributes[name] = String(value); }
  setAttributeNS(_ns: string, name: string, value: unknown) { this.setAttribute(name, value); }
  getAttribute(name: string) { return this.attributes[name] ?? null; }
  hasAttribute(name: string) { return name in this.attributes; }
  removeAttribute(name: string) { delete this.attributes[name]; }
  removeAttributeNS(_ns: string, name: string) { this.removeAttribute(name); }
  focus() { if (this.ownerDocument) this.ownerDocument.activeElement = this; }
  blur() {}
}

class FakeDocument extends FakeNode {
  activeElement: FakeElement | null = null;
  visibilityState = "visible";
  defaultView = globalThis;
  title = "";
  readonly documentElement: FakeElement;
  readonly body: FakeElement;
  constructor() {
    super(9, "#document", null);
    this.documentElement = this.appendChild(new FakeElement("html", this)) as FakeElement;
    this.body = this.documentElement.appendChild(new FakeElement("body", this)) as FakeElement;
  }
  createElement(tag: string) { return new FakeElement(tag, this); }
  createElementNS(ns: string, tag: string) { return new FakeElement(tag, this, ns); }
  createTextNode(text: string) { return new FakeText(text, this); }
  getSelection() { return null; }
}

export const fakeDocument = new FakeDocument();
Object.assign(globalThis, {
  window: globalThis, document: fakeDocument, IS_REACT_ACT_ENVIRONMENT: true, HTMLIFrameElement: class {},
  location: { origin: "http://localhost", pathname: "/", search: "" }, print: () => {}, getSelection: () => null,
  addEventListener() {}, removeEventListener() {},
});

const below = (from: FakeNode): FakeElement[] => from.childNodes.flatMap((c) => (c instanceof FakeElement ? [c, ...below(c)] : []));
const words = (node: FakeNode) => node.textContent.replace(/\s+/g, " ").trim();
/** What a person would read on the button or link: its aria-label, else its text. */
const nameOf = (e: FakeElement) => e.attributes["aria-label"] ?? words(e);
const named = (name: string | RegExp) => (e: FakeElement) => (typeof name === "string" ? nameOf(e) === name : name.test(nameOf(e)));
const isBox = (e: FakeElement) => ["INPUT", "SELECT", "TEXTAREA"].includes(e.nodeName);

/** While a dialog is open only it can be used, as on screen (ConfirmModal has no role: its overlay marks it). */
const isDialog = (e: FakeElement) => e.attributes.role === "dialog" || /\bfixed inset-0\b/.test(e.attributes.class ?? "");
const scope = () => below(fakeDocument.body).filter(isDialog).pop() ?? fakeDocument.body;

/** All elements of this tag that can be used now; or all elements under `from` that pass `test`. */
export function all(tag: string): FakeElement[];
export function all(from: FakeNode, test: (e: FakeElement) => boolean): FakeElement[];
export function all(what: string | FakeNode, test?: (e: FakeElement) => boolean): FakeElement[] {
  if (typeof what === "string") return below(scope()).filter((e) => e.nodeName === what.toUpperCase());
  return below(what).filter(test ?? (() => true));
}

/** The one <tag> under `from` with this name. */
export function find(from: FakeNode, tag: string, name: string | RegExp): FakeElement {
  const ofTag = below(from).filter((e) => e.nodeName === tag.toUpperCase());
  const found = ofTag.filter(named(name));
  if (found.length !== 1) throw new Error(`${found.length} <${tag}> named ${name}; there are: ${ofTag.map(nameOf).join(" | ")}`);
  return found[0];
}

export const has = (from: FakeNode, tag: string, name: string | RegExp) =>
  below(from).some((e) => e.nodeName === tag.toUpperCase() && named(name)(e));

/** What is on screen, as one line. */
export const text = () => words(fakeDocument.body);

/** A button by its screen-reader name; null when there is none. */
export const findButton = (name: string) => all("button").find(named(name)) ?? null;

export function button(name: string): FakeElement {
  const found = findButton(name);
  if (!found) throw new Error(`No button "${name}". There are: ${all("button").map(nameOf).join(" | ")}`);
  return found;
}

export const link = (name: string) => all("a").find(named(name)) ?? null;

/** A form field by the label a person reads: its aria-label, its <label> (or the start of it), or a named group. */
export function field(label: string): FakeElement {
  const here = below(scope());
  const labels = here.filter((e) => e.nodeName === "LABEL")
    .map((l) => ({ l, says: words(l.firstChild instanceof FakeElement ? l.firstChild : l) }));
  const around = labels.find((x) => x.says === label) ?? labels.find((x) => x.says.startsWith(label));
  const found = here.find((e) => e.attributes["aria-label"] === label && isBox(e))
    ?? (around && below(around.l).find(isBox))
    ?? here.find((e) => e.attributes["aria-label"] === label && e.nodeName !== "BUTTON");
  if (!found) throw new Error(`No field "${label}"`);
  return found;
}

export const isDisabled = (el: FakeElement) => el.hasAttribute("disabled");

function handler(el: FakeElement, name: string): Handler | undefined {
  return el.props[name] as Handler | undefined;
}

async function inAct(work: () => unknown) {
  const { act } = await import("react");
  await act(async () => {
    await work();
    await new Promise((done) => setTimeout(done, 0)); // the mocked answers come back
  });
}

const event = (el: FakeElement) => ({ target: el, currentTarget: el, preventDefault() {}, stopPropagation() {} });

/** Press a button or link; a submit button also sends its form. */
export async function click(el: FakeElement) {
  if (isDisabled(el)) throw new Error(`"${nameOf(el)}" is disabled`);
  let form: FakeNode | null = el;
  while (form && form.nodeName !== "FORM") form = form.parentNode;
  const submits = el.attributes.type === "submit" && form instanceof FakeElement;
  if (!handler(el, "onClick") && !submits) throw new Error(`<${el.nodeName.toLowerCase()}> "${nameOf(el)}" has no onClick`);
  await inAct(() => {
    handler(el, "onClick")?.(event(el));
    if (submits) handler(form as FakeElement, "onSubmit")?.(event(form as FakeElement));
  });
}

/** Type into a box, pick in a <select>, or choose files. */
export async function type(el: FakeElement, value: string, files?: File[]) {
  const change = handler(el, "onChange");
  if (!change) throw new Error(`<${el.nodeName.toLowerCase()}> "${nameOf(el)}" has no onChange`);
  el.value = value;
  if (files) el.files = files;
  await inAct(() => change(event(el)));
}

export async function submit(form: FakeElement) {
  await inAct(() => handler(form, "onSubmit")?.(event(form)));
}

/** Pick one of the buttons of a SegmentedControl. */
export async function choose(group: string, option: string) {
  const found = below(field(group)).find((e) => e.attributes.role === "radio" && words(e) === option);
  if (!found) throw new Error(`No "${option}" in "${group}"`);
  await click(found);
}

/** Lets loads that are on their way finish. */
export const settle = () => inAct(() => undefined);

let mounted: (() => Promise<void>) | null = null;

/** Draw on a clean page (what was drawn before is taken away). */
export async function render(ui: ReactNode) {
  const { createRoot } = await import("react-dom/client");
  await mounted?.();
  fakeDocument.body.textContent = "";
  const container = fakeDocument.body.appendChild(fakeDocument.createElement("div")) as FakeElement;
  const root = createRoot(container as unknown as Element);
  const unmount = async () => {
    if (mounted !== unmount) return;
    mounted = null;
    await inAct(() => root.unmount());
    fakeDocument.body.removeChild(container);
  };
  mounted = unmount;
  await inAct(() => root.render(ui));
  return { container, unmount };
}
