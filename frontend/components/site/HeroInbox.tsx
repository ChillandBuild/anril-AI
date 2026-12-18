"use client";
import { ENQUIRIES, useChatDemo } from "./useChatDemo";
import s from "./HomeHero.module.css";

const CHANNELS = [
  { name: "WhatsApp", color: "var(--primary)" },
  { name: "Instagram", color: "#E1306C" },
  { name: "Facebook", color: "#1877F2" },
  { name: "Telegram", color: "#29A9EB" },
];

/** The four channels Anril answers on, as small pills above the chat. */
export function HeroChannels() {
  return (
    <ul className={s.channels} aria-label="Channels">
      {CHANNELS.map((c) => (
        <li key={c.name}>
          <i style={{ background: c.color }} aria-hidden="true" />
          {c.name}
        </li>
      ))}
    </ul>
  );
}

/** The example customer chats on a dark glass card, played one message at a time like the login panel:
 *  the customer asks, Anril types and replies, HOT lights up, the hand-off line slides in, then the next
 *  channel. Illustrative copy, labelled as an example, no real data. */
export function HeroInbox() {
  const { k, enquiry, frame: f } = useChatDemo();

  return (
    <div className={s.inboxWrap} aria-hidden="true">
      <div className={`${s.inbox} ${f.fade ? s.fade : ""}`}>
        <div className={s.inboxTop}>
          <span className={s.wa} style={{ background: enquiry.dot }} />
          {enquiry.channel}
          <b className={`${s.hot} ${f.hot ? s.on : ""}`}>HOT</b>
        </div>
        <div className={s.msgs}>
          {enquiry.msgs.slice(0, f.shown).map(([who, text]) => (
            <p key={`${k}-${text}`} className={`${s.bubble} ${who === "us" ? s.us : s.them}`}>
              {text}
            </p>
          ))}
          {f.typing && (
            <p className={`${s.bubble} ${s.us} ${s.typing}`}>
              <i />
              <i />
              <i />
            </p>
          )}
        </div>
        <div className={`${s.assign} ${f.done ? s.on : ""}`}>
          <span>TC</span>
          {enquiry.end}
        </div>
        <div className={s.inboxFoot}>
          <small className={s.note}>Example</small>
          <span className={s.steps}>
            {ENQUIRIES.map((e, i) => (
              <i key={e.channel} className={i === k ? s.on : ""} />
            ))}
          </span>
        </div>
      </div>
    </div>
  );
}
