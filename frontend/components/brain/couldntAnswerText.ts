/** Count line on the Knowledge tab card. Null (draw nothing) until loaded, on failure, or at 0. */
export function couldntAnswerCountText(count: number | null): string | null {
  if (count === null || count <= 0) return null;
  return `${count} ${count === 1 ? "question" : "questions"} in the last 30 days`;
}
