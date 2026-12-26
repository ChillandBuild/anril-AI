"use client";
import { Note, buttonClass } from "./_ui/ui";

export default function LabError({ reset }: { error: Error; reset: () => void }) {
  return (
    <div className="mx-auto max-w-xl space-y-3 px-4 py-16">
      <Note tone="bad" title="This page could not be shown">
        A result file may have changed shape. Nothing was changed or sent. The server log has the details.
      </Note>
      <button type="button" onClick={reset} className={buttonClass}>Try again</button>
    </div>
  );
}
