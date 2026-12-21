import { describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { attendance } from "@/lib/staffAttendance";
import { button, click } from "./testing/dom";
import { open } from "./testing/kit";
import { useAct } from "./context";

vi.mock("@/lib/staffAttendance", () => import("./testing/mocks").then((m) => m.api));
vi.mock("next/navigation", () => import("./testing/mocks").then((m) => m.navigation));
vi.mock("next/link", () => import("./testing/mocks").then((m) => m.link));
vi.mock("@/components/ui/Select", () => import("./testing/mocks").then((m) => m.select));
vi.mock("sonner", () => import("./testing/mocks").then((m) => m.sonner));

function Approve({ reload }: { reload: () => void }) {
  const { act } = useAct(reload);
  return <button type="button" onClick={() => void act("approve-all")}>Approve all</button>;
}

describe("useAct", () => {
  it("timed out: says so, and still shows what the server has now (it may have finished)", async () => {
    vi.mocked(attendance.act).mockRejectedValue(new Error("Request timed out — server took too long to respond"));
    const reload = vi.fn();
    await open(<Approve reload={reload} />);
    await click(button("Approve all"));
    expect(toast.error).toHaveBeenCalledWith("Request timed out — server took too long to respond");
    expect(reload).toHaveBeenCalledOnce();
  });

  it("refused: says why, and nothing is loaded again", async () => {
    vi.mocked(attendance.act).mockRejectedValue(new Error("Nothing is waiting."));
    const reload = vi.fn();
    await open(<Approve reload={reload} />);
    await click(button("Approve all"));
    expect(toast.error).toHaveBeenCalledWith("Nothing is waiting.");
    expect(reload).not.toHaveBeenCalled();
  });
});
