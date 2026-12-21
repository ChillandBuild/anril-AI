import { useState } from "react";
import { toast } from "sonner";
import { attendance } from "@/lib/staffAttendance";
import { textOf, type Changes } from "../context";
import { useAsk } from "../forms";
import { Badge, Card } from "../parts";
import type { SettingsData } from "./types";

/** The company's own Google Drive for the selfies. Google sends the owner back to /drive, which finishes the connection. */
export function DriveCard({ drive, act, busy, unsaved }: Changes & {
  drive: SettingsData["drive"];
  /** Connecting leaves this page, so what is typed must be saved first. */
  unsaved: boolean;
}) {
  const [opening, setOpening] = useState(false);
  const { ask, modal } = useAsk(busy === "drive-disconnect");

  const connect = async () => {
    setOpening(true);
    try {
      const { url } = await attendance.driveConnect();
      window.location.assign(url);
    } catch (e) {
      toast.error(textOf(e, "Google did not open. Please try again."));
      setOpening(false);
    }
  };
  const disconnect = () => ask({
    title: "Disconnect Google Drive?",
    description: "New selfies are then kept in Anril. "
      + "The selfies already in your Google Drive stay there, but Anril can no longer show them.",
    confirm: "Disconnect",
    tone: "danger",
    wait: true,
    run: async () => {
      await act("drive-disconnect", {}, { done: "Google Drive disconnected." });
    },
  });

  return (
    <Card title="Google Drive" right={drive.connected ? <Badge kind="good">Connected</Badge> : null}>
      {drive.connected ? (
        <>
          <p className="text-sm text-ink-secondary">
            New selfies go to the folder “Attendance selfies” in the Google Drive
            {drive.email ? <> of <b className="text-ink">{drive.email}</b></> : null}.
          </p>
          <button type="button" className="btn-ghost mt-3 min-h-10" disabled={busy !== null} onClick={disconnect}>
            Disconnect Google Drive
          </button>
        </>
      ) : (
        <>
          <p className="text-sm text-ink-secondary">
            Selfies are kept in Anril. Connect your company&apos;s Google account to keep new ones in your own Google Drive.
          </p>
          <button type="button" className="btn-secondary mt-3 min-h-10" disabled={opening || unsaved} onClick={() => void connect()}>
            {opening ? "Opening Google…" : "Connect Google Drive"}
          </button>
          {unsaved ? <p className="mt-2 text-xs text-ink-muted">Save your changes above first.</p> : null}
        </>
      )}
      {modal}
    </Card>
  );
}
