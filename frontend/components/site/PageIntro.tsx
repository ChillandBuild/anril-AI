import type { ReactNode } from "react";
import ui from "./site.module.css";
import s from "./PageIntro.module.css";

type Props = {
  title: string;
  lede: ReactNode;
  kicker?: string;
  /** The lede is a short, complete answer: shown in a box headed "Quick answer". */
  quickAnswer?: boolean;
  children?: ReactNode;
};

/** The opening band of an inner page: the page's only h1, cleared below the fixed header. */
export function PageIntro({ title, lede, kicker, quickAnswer, children }: Props) {
  return (
    <section className={`${ui.band} ${s.intro}`} aria-labelledby="page-h">
      {kicker && <span className={`${ui.kicker} ${ui.num}`}>{kicker}</span>}
      <h1 id="page-h" className={s.title}>{title}</h1>
      {quickAnswer ? (
        <div className={s.quick}>
          <p className={s.quickLabel}>Quick answer</p>
          <p>{lede}</p>
        </div>
      ) : (
        <p className={ui.lede}>{lede}</p>
      )}
      {children}
    </section>
  );
}
