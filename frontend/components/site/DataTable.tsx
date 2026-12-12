import s from "./Blog.module.css";

export type TableData = { head: readonly string[]; rows: readonly (readonly string[])[] };

/** A comparison or price table in an article or on a landing page; the first column names the row. */
export function DataTable({ head, rows }: TableData) {
  return (
    <div className={s.tableWrap}>
      <table className={head.length <= 3 ? `${s.table} ${s.small}` : s.table}>
        <thead>
          <tr>{head.map((h, j) => <th key={j} scope="col">{h}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r[0]}>{r.map((c, j) => (j === 0 ? <th key={j} scope="row">{c}</th> : <td key={j}>{c}</td>))}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
