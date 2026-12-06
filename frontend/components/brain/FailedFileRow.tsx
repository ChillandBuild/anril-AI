"use client";

import Link from "next/link";
import { ROW_LINK_CLASS, WaitingRow } from "./WaitingRow";
import type { FailedFile } from "./types";

interface FailedFileRowProps {
  file: FailedFile;
}

/** A file Anril could not read. The fix is to upload it again from Knowledge. */
export function FailedFileRow({ file }: FailedFileRowProps) {
  return (
    <WaitingRow title={file.name} meta="Anril couldn't read this file">
      <Link href="/dashboard/knowledge?tab=documents&status=failed" className={ROW_LINK_CLASS}>
        Open Knowledge
      </Link>
    </WaitingRow>
  );
}
