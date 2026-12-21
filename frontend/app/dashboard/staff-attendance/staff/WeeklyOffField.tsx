"use client";

import { useState } from "react";
import { Choice, TextField } from "../forms";

/** Follow the rule from above, or type an own one. follow: the value that means "the rule from above". */
export function WeeklyOffField({ value, follow, followLabel, hint, now, suggestions, onChange }: {
  value: string; follow: string; followLabel: string; hint: string; now?: string; suggestions: string[]; onChange: (value: string) => void;
}) {
  const [own, setOwn] = useState(value !== follow);
  const pick = (to: "follow" | "own") => {
    setOwn(to === "own");
    onChange(follow);
  };
  return (
    <>
      <Choice label="Weekly off" hint={hint} value={own ? "own" : "follow"} onChange={pick}
        options={[{ value: "follow", label: followLabel }, { value: "own", label: "Own days" }]} />
      {own ? (
        <TextField wide required label="Own weekly off" value={value === follow ? "" : value} onChange={onChange} suggestions={suggestions}
          placeholder="Sun, 2nd and 4th Saturday"
          hint={<>
            {now ? <>Now: {now}. </> : null}
            For example: Sun · Sat, Sun · Sun, 2nd and 4th Saturday · alternate Saturday from 2026-12-05 · none
          </>} />
      ) : null}
    </>
  );
}
