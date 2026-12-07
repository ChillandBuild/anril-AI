// Mirrors GET /api/v1/consistency and the bulk routes
// (backend/app/routes/consistency.py; blueprint sections 7 and 9).

export type IssueKind = "price" | "required_detail" | "handover" | "phone" | "hours" | "other" | "pair";
export type IssueWhere = "description" | "knowledge" | "situation";

/** One side of a pair issue: where the line lives and the line itself. */
export interface PairSide {
  where: IssueWhere;
  document_id?: string | null;
  /** The file name, or the WHEN line of a situation; null for the Profile. */
  document_name: string | null;
  quote: string;
}

export interface Issue {
  id: string;
  kind: IssueKind;
  /** "pair" for two lines that disagree with each other (the client picks the one to keep). */
  where: IssueWhere | "pair";
  document_id?: string | null;
  document_name: string | null;
  editable: boolean;
  /** Empty for a pair issue: its two lines are in a and b. */
  quote: string;
  topic: string;
  truth: string;
  proposed: string | null;
  /** Set on a pair issue: fixing needs keep: "a" | "b". */
  pick?: boolean;
  a?: PairSide;
  b?: PairSide;
  /** Key of the Description section holding the quote; null for files, the free-text area, or not found. */
  section?: string | null;
  section_label?: string | null;
}

export interface DismissedIssue {
  id: string;
  topic: string;
  quote: string;
  where: IssueWhere | "pair";
  document_name: string | null;
  section?: string | null;
  section_label?: string | null;
  a?: PairSide;
  b?: PairSide;
}

export interface Report {
  issues: Issue[];
  checked_at: string | null;
  stale: boolean;
  suggestions_complete?: boolean;
  dismissed_issues: DismissedIssue[];
}

export interface BatchNote {
  id: string;
  reason: string;
  code?: string;
}

export interface FixBatchResult {
  applied: string[];
  skipped: BatchNote[];
  failed: BatchNote[];
}

export interface DismissBatchResult {
  dismissed: string[];
  skipped: BatchNote[];
}

export interface RestoreBatchResult {
  restored: string[];
  skipped: BatchNote[];
}

export type BulkAction = "fix" | "dismiss";

export interface Access {
  canManage: boolean;
  isOwner: boolean;
}
