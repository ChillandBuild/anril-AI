/** The one short note above the switch on Settings > Businesses on this number (null = none). */
export function switchNote(enabled: boolean, activeCount: number): string | null {
  if (activeCount < 2) {
    return enabled
      ? "Turned on, but customers only see the choice once you have 2 businesses."
      : "Add at least 2 businesses to turn this on.";
  }
  return enabled
    ? "Your Description goes to every customer. Move anything about only one business into that business's About."
    : null;
}
