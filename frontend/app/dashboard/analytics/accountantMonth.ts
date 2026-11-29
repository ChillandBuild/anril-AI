/** The month the bell link asks for (?month=YYYY-MM), or the fallback when it is missing or not a real month. */
export function accountantMonthFromParam(param: string | null, fallback: string): string {
  return param && /^\d{4}-(0[1-9]|1[0-2])$/.test(param) ? param : fallback;
}
