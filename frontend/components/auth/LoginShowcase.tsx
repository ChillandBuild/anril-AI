"use client";
import { useEffect, useState } from "react";
import { AnrilLogo } from "@/components/logo";
import { ENQUIRIES, useChatDemo } from "@/components/site/useChatDemo";
import { LoginShaders } from "./LoginShaders";
import s from "./login.module.css";

/** The chat on the navy panel: the shared example enquiries, played one message at a time. Decorative, so
 *  hidden from assistive tech. */
function LiveChat() {
  const { k, enquiry, frame: f } = useChatDemo();

  return (
    <div className={`${s.chat} ${f.fade ? s.fade : ""}`} aria-hidden="true">
      <div className={s.chatTop}>
        <i className={s.chDot} style={{ background: enquiry.dot }} />
        {enquiry.channel}
        <span className={`${s.hot} ${f.hot ? s.on : ""}`}>HOT</span>
      </div>
      <div className={s.msgs}>
        {enquiry.msgs.slice(0, f.shown).map(([who, text]) => (
          <p key={`${k}-${text}`} className={`${s.bub} ${who === "us" ? s.us : s.them}`}>
            {text}
          </p>
        ))}
        {f.typing && (
          <p className={`${s.bub} ${s.us} ${s.typing}`}>
            <i />
            <i />
            <i />
          </p>
        )}
      </div>
      <div className={`${s.handoff} ${f.done ? s.on : ""}`}>
        <span>TC</span>
        {enquiry.end}
      </div>
      <div className={s.chatFoot}>
        <span>Example</span>
        <span className={s.steps}>
          {ENQUIRIES.map((e, i) => (
            <i key={e.channel} className={i === k ? s.on : ""} />
          ))}
        </span>
      </div>
    </div>
  );
}

/** The login page's navy side: logo, headline, what Anril does, and the live chat. On narrow screens it
 *  shrinks to a band with the logo and headline (CSS hides the rest, and the chat isn't mounted). */
export default function LoginShowcase() {
  const [wide, setWide] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia("(min-width: 1024px)");
    const sync = () => setWide(mq.matches);
    sync();
    mq.addEventListener("change", sync);
    return () => mq.removeEventListener("change", sync);
  }, []);

  return (
    <aside className={s.panel}>
      <LoginShaders variant="navy" />
      <AnrilLogo height={30} className="text-white" />
      <h2 className={s.title}>
        Every enquiry answered.
        <br />
        <em>Every hot lead called.</em>
      </h2>
      <div className={s.facts}>
        <span>Replies in ~4 s</span>
        <span>Tamil · Tanglish · English</span>
        <span>WhatsApp · Instagram · Facebook</span>
      </div>
      {wide && <LiveChat />}
      <div className={s.by}>
        A product from <b>Bloom Matrix</b>
      </div>
    </aside>
  );
}
